"""USB-UART bridge for ESP32-S3 + MFRC522 + LEDs and pre-hardware virtual controller."""
import queue
import time
from PyQt6.QtCore import QObject, QThread, pyqtSignal

from storage import normalize_uid

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None

# Espressif native USB-CDC, Silicon Labs CP210x, WCH CH340/CH343, FTDI
PREFERRED_VIDS = (0x303A, 0x10C4, 0x1A86, 0x0403)
HANDSHAKE_TOKEN = 'LABGATE_ESP32S3'


def parse_serial_line(raw):
    if isinstance(raw, (bytes, bytearray)):
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            return None
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    line = text.strip()
    if not line or ':' not in line:
        return None
    prefix, payload = line.split(':', 1)
    prefix = prefix.strip().upper()
    payload = payload.strip()
    if prefix == 'UID':
        try:
            return {'type': 'uid', 'uid': normalize_uid(payload)}
        except ValueError:
            return None
    if prefix == 'READY' and payload:
        return {'type': 'ready', 'info': payload}
    if prefix == 'PONG' and payload:
        return {'type': 'pong', 'info': payload}
    if prefix == 'ACK' and payload:
        return {'type': 'ack', 'info': payload}
    if prefix == 'ERR' and payload:
        return {'type': 'err', 'code': payload}
    return None


def format_led_command(kind, duration_ms=3000):
    cmd = str(kind).strip().upper()
    if cmd in ('ALLOW', 'DENY'):
        ms = max(500, min(10000, int(duration_ms)))
        return f'{cmd}:{ms}\n'.encode('ascii')
    if cmd in ('BUSY', 'PING', 'RESET'):
        return f'{cmd}\n'.encode('ascii')
    raise ValueError(f'Geçersiz donanım komutu: {kind}')


def list_serial_ports():
    if list_ports is None:
        return []
    items = []
    for port in list_ports.comports():
        vid = getattr(port, 'vid', None)
        priority = 0 if vid in PREFERRED_VIDS else 1
        items.append({
            'device': port.device,
            'description': port.description or port.device,
            'vid': vid,
            'pid': getattr(port, 'pid', None),
            'priority': priority,
        })
    items.sort(key=lambda x: (x['priority'], x['device']))
    return items


class SerialLineFramer:
    """Bounded line framer ensuring only complete newline-terminated lines are parsed."""

    def __init__(self, max_len=256):
        self.max_len = max(32, int(max_len))
        self._buf = bytearray()
        self._overflow = False

    def reset(self):
        self._buf.clear()
        self._overflow = False

    def feed(self, chunk):
        if not chunk:
            return []
        lines = []
        for b in chunk:
            if b == 10:  # '\n'
                if not self._overflow and self._buf:
                    lines.append(bytes(self._buf) + b'\n')
                self._buf.clear()
                self._overflow = False
            elif not self._overflow:
                if len(self._buf) < self.max_len:
                    self._buf.append(b)
                else:
                    self._buf.clear()
                    self._overflow = True
        return lines


def probe_serial_port(serial_factory, device, baud=115200, timeout=2.2, keep_open=False):
    """Open port, assert DTR (for native USB-CDC), wait for complete newline READY or PING/PONG."""
    conn = None
    framer = SerialLineFramer(max_len=256)
    matched = False
    try:
        conn = serial_factory(device, baudrate=baud, timeout=0.25, write_timeout=0.5)
        try:
            conn.dtr = True
        except Exception:
            pass
        deadline = time.monotonic() + max(0.2, float(timeout))
        ping_sent = 0
        next_ping = 0.0
        while time.monotonic() < deadline:
            raw = conn.readline()
            for complete_line in framer.feed(raw):
                parsed = parse_serial_line(complete_line)
                if parsed and parsed['type'] in ('ready', 'pong') and HANDSHAKE_TOKEN in parsed['info']:
                    matched = True
                    if keep_open:
                        return True, parsed['info'], conn
                    return True, parsed['info']
            now = time.monotonic()
            if ping_sent == 0 or (ping_sent < 2 and now >= next_ping):
                try:
                    conn.write(b'PING\n')
                    conn.flush()
                except Exception:
                    return (False, '', None) if keep_open else (False, '')
                ping_sent += 1
                next_ping = now + 0.9
        return (False, '', None) if keep_open else (False, '')
    except Exception:
        return (False, '', None) if keep_open else (False, '')
    finally:
        if conn is not None and not (keep_open and matched):
            try:
                conn.close()
            except Exception:
                pass


class SerialHardwareWorker(QThread):
    PROBE_TIMEOUT_SEC = 2.2
    card_scanned = pyqtSignal(str, str)
    status_changed = pyqtSignal(str, str)  # (state: connected|disconnected|unavailable, detail)
    device_error = pyqtSignal(str)
    pong_received = pyqtSignal(str)
    ack_received = pyqtSignal(str)

    def __init__(self, port='AUTO', baud=115200, parent=None):
        super().__init__(parent)
        self._port = port or 'AUTO'
        self._baud = int(baud)
        self._running = False
        self._reconnect_requested = False
        self._tx = queue.Queue()
        self._connected_port = None

    @property
    def connected_port(self):
        return self._connected_port

    def set_port(self, port, baud=115200):
        self._port = (port or 'AUTO').strip()
        self._baud = int(baud)
        self._reconnect_requested = True

    def send_command(self, kind, duration_ms=3000):
        payload = format_led_command(kind, duration_ms)
        if not self._connected_port:
            return False
        self._tx.put(payload)
        return True

    def request_ping(self):
        return self.send_command('PING')

    def stop(self):
        self._running = False
        self.wait(3000)

    def _find_target_port(self):
        if serial is None:
            return None, '', None
        if self._port.upper() != 'AUTO':
            return self._port, 'Manuel port', None
        for item in list_serial_ports():
            if not self._running:
                return None, '', None
            ok, info, conn = probe_serial_port(
                serial.Serial, item['device'], self._baud, timeout=self.PROBE_TIMEOUT_SEC, keep_open=True
            )
            if ok:
                return item['device'], info, conn
        return None, '', None

    def run(self):
        self._running = True
        if serial is None:
            self.status_changed.emit('unavailable', 'pyserial kurulu değil · Sanal Mod aktif')
            return
        self.status_changed.emit('disconnected', 'ESP32 bekleniyor (USB seri port)')
        while self._running:
            self._reconnect_requested = False
            port_name, info, conn = self._find_target_port()
            if not port_name:
                self._connected_port = None
                self.status_changed.emit('disconnected', 'ESP32 bulunamadı · USB bekleniyor')
                for _ in range(30):
                    if not self._running or self._reconnect_requested:
                        break
                    self.msleep(100)
                continue

            try:
                if conn is None:
                    conn = serial.Serial(port_name, baudrate=self._baud, timeout=0.15, write_timeout=0.5)
                    try:
                        conn.dtr = True
                    except Exception:
                        pass
                else:
                    try:
                        conn.timeout = 0.15
                    except Exception:
                        pass
                self._connected_port = port_name
                # Drain stale tx queue on fresh connect
                while not self._tx.empty():
                    try:
                        self._tx.get_nowait()
                    except queue.Empty:
                        break
                self.status_changed.emit('connected', f'ESP32 Bağlı ({port_name})')
                # Initial boot settle for CP2102/CH340
                self.msleep(200)
                framer = SerialLineFramer(max_len=256)
                last_rx_at = time.monotonic()
                while self._running and not self._reconnect_requested:
                    while not self._tx.empty():
                        try:
                            data = self._tx.get_nowait()
                        except queue.Empty:
                            break
                        conn.write(data)
                        conn.flush()
                    raw = conn.readline()
                    if not raw:
                        if time.monotonic() - last_rx_at > 2.0:
                            framer.reset()
                        continue
                    last_rx_at = time.monotonic()
                    for complete_line in framer.feed(raw):
                        parsed = parse_serial_line(complete_line)
                        if not parsed:
                            continue
                        kind = parsed['type']
                        if kind == 'uid':
                            self.card_scanned.emit(parsed['uid'], 'uart')
                        elif kind == 'pong':
                            self.pong_received.emit(parsed['info'])
                        elif kind == 'ack':
                            self.ack_received.emit(parsed['info'])
                        elif kind == 'err':
                            self.device_error.emit(parsed['code'])
            except Exception as exc:
                self._connected_port = None
                self.status_changed.emit('disconnected', f'Seri bağlantı kesildi ({port_name}): {exc}')
            finally:
                self._connected_port = None
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            if self._running and not self._reconnect_requested:
                for _ in range(30):
                    if not self._running or self._reconnect_requested:
                        break
                    self.msleep(100)


class VirtualHardwareController(QObject):
    """Pre-hardware virtual UART trigger + visual LED tracker."""
    card_scanned = pyqtSignal(str, str)
    led_changed = pyqtSignal(str, int)  # ('ALLOW' | 'DENY' | 'BUSY' | 'IDLE', duration_ms)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.last_led = 'IDLE'

    def tap_card(self, uid):
        normalized = normalize_uid(uid)
        self.card_scanned.emit(normalized, 'virtual_uart')
        return normalized

    def set_led(self, kind, duration_ms=3000):
        state = str(kind).strip().upper()
        self.last_led = state
        self.led_changed.emit(state, int(duration_ms))

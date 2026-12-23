import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt6.QtCore import QCoreApplication

from attempt_limiter import AttemptTracker
from hardware_bridge import (
    VirtualHardwareController,
    format_led_command,
    parse_serial_line,
    probe_serial_port,
)


class FakeSerialPort:
    def __init__(self, responses):
        self._responses = list(responses)
        self.written = []
        self.dtr = False
        self.rts = False
        self.closed = False

    def readline(self):
        if self._responses:
            return self._responses.pop(0)
        return b''

    def write(self, data):
        self.written.append(data)
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class HardwareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def test_parse_valid_and_corrupted_lines(self):
        self.assertEqual(parse_serial_line(b'UID:a1:b2:c3:d4\r\n'), {'type': 'uid', 'uid': 'A1B2C3D4'})
        self.assertEqual(parse_serial_line('UID: 04-11-22-33-44-55-66'), {'type': 'uid', 'uid': '04112233445566'})
        self.assertEqual(parse_serial_line('READY:LABGATE_ESP32S3:v1\n'), {'type': 'ready', 'info': 'LABGATE_ESP32S3:v1'})
        self.assertEqual(parse_serial_line('PONG:LABGATE_ESP32S3:v1\n'), {'type': 'pong', 'info': 'LABGATE_ESP32S3:v1'})
        self.assertEqual(parse_serial_line('ACK:ALLOW:3000\n'), {'type': 'ack', 'info': 'ALLOW:3000'})
        self.assertEqual(parse_serial_line('ERR:RC522_FAIL\n'), {'type': 'err', 'code': 'RC522_FAIL'})

        # Malformed/corrupted lines during cable unplug must return None safely
        for bad in (b'\xff\xfeUID:A1B2C3D4\n', b'UID:ZZZZ\n', b'UID:1234\n', b'', b'   \r\n', b'NOISE:123\n', b'PARTIAL'):
            self.assertIsNone(parse_serial_line(bad))

    def test_format_led_command_clamping(self):
        self.assertEqual(format_led_command('ALLOW', 3000), b'ALLOW:3000\n')
        self.assertEqual(format_led_command('DENY', 100), b'DENY:500\n')
        self.assertEqual(format_led_command('ALLOW', 99999), b'ALLOW:10000\n')
        self.assertEqual(format_led_command('BUSY'), b'BUSY\n')
        self.assertEqual(format_led_command('PING'), b'PING\n')
        self.assertEqual(format_led_command('RESET'), b'RESET\n')
        with self.assertRaises(ValueError):
            format_led_command('OPEN_DOOR')

    def test_attempt_tracker_lockout_and_reset(self):
        now = [100.0]
        tracker = AttemptTracker(max_failures=3, lockout_seconds=60, clock=lambda: now[0])
        self.assertEqual(tracker.remaining_lockout('A1B2C3D4'), 0.0)

        locked, rem = tracker.record_failure('A1B2C3D4')
        self.assertFalse(locked)
        self.assertEqual(rem, 0.0)

        locked, rem = tracker.record_failure('A1B2C3D4')
        self.assertFalse(locked)

        locked, rem = tracker.record_failure('A1B2C3D4')
        self.assertTrue(locked)
        self.assertAlmostEqual(rem, 60.0, delta=0.5)
        self.assertGreater(tracker.remaining_lockout('a1:b2:c3:d4'), 59.0)

        # After 61 seconds lockout expires
        now[0] += 61.0
        self.assertEqual(tracker.remaining_lockout('A1B2C3D4'), 0.0)

        # Success resets consecutive failures
        tracker.record_failure('A1B2C3D4')
        tracker.record_failure('A1B2C3D4')
        tracker.record_success('A1B2C3D4')
        locked, _ = tracker.record_failure('A1B2C3D4')
        self.assertFalse(locked)

    def test_virtual_hardware_controller(self):
        ctrl = VirtualHardwareController()
        scanned = []
        leds = []
        ctrl.card_scanned.connect(lambda uid, src: scanned.append((uid, src)))
        ctrl.led_changed.connect(lambda kind, ms: leds.append((kind, ms)))

        uid = ctrl.tap_card('a1:b2:c3:d4')
        self.assertEqual(uid, 'A1B2C3D4')
        self.assertEqual(scanned, [('A1B2C3D4', 'virtual_uart')])

        ctrl.set_led('ALLOW', 3000)
        self.assertEqual(leds, [('ALLOW', 3000)])

    def test_serial_handshake_ready_and_pong(self):
        # Case 1: Board emits READY after CP2102/CH340 reset
        fake1 = FakeSerialPort([b'READY:LABGATE_ESP32S3:v1\n'])
        ok, info = probe_serial_port(lambda *a, **kw: fake1, 'COM9', 115200, timeout=0.5)
        self.assertTrue(ok)
        self.assertIn('LABGATE_ESP32S3', info)
        self.assertTrue(fake1.dtr)
        self.assertTrue(fake1.closed)

        # Case 2: Native USB-CDC already booted -> responds PONG to PING
        fake2 = FakeSerialPort([b'', b'PONG:LABGATE_ESP32S3:v1\n'])
        ok, info = probe_serial_port(lambda *a, **kw: fake2, 'COM10', 115200, timeout=0.5)
        self.assertTrue(ok)
        self.assertIn(b'PING\n', fake2.written)
        self.assertTrue(fake2.closed)

        # Case 3: Unrelated device returns garbage
        fake3 = FakeSerialPort([b'HELLO\n', b''])
        ok, _ = probe_serial_port(lambda *a, **kw: fake3, 'COM11', 115200, timeout=0.2)
        self.assertFalse(ok)
        self.assertTrue(fake3.closed)

        # Case 4: Unterminated PONG without newline must NOT match
        fake4 = FakeSerialPort([b'PONG:LABGATE_ESP32S3:v1', b''])
        ok, _ = probe_serial_port(lambda *a, **kw: fake4, 'COM12', 115200, timeout=0.2)
        self.assertFalse(ok)

    def test_serial_line_framer_rejects_unterminated_and_reassembles_split_uid(self):
        from hardware_bridge import SerialLineFramer, SerialHardwareWorker

        framer = SerialLineFramer(max_len=64)
        # Unterminated partial 14-char UID truncated at 8 chars must NOT emit truncated UID!
        self.assertEqual(framer.feed(b'UID:04112233'), [])
        # Remaining bytes + newline complete the real 14-char UID
        self.assertEqual(framer.feed(b'445566\n'), [b'UID:04112233445566\n'])
        self.assertEqual(parse_serial_line(b'UID:04112233445566\n'), {'type': 'uid', 'uid': '04112233445566'})

        # Overflow (> max_len) discards garbage until next newline
        self.assertEqual(framer.feed(b'X' * 100 + b'UID:A1B2C3D4\n'), [])
        self.assertEqual(framer.feed(b'UID:A1B2C3D4\n'), [b'UID:A1B2C3D4\n'])

        # Auto-discovery probe timeout must allow >= 2.0s ESP32-S3 boot window
        self.assertGreaterEqual(SerialHardwareWorker.PROBE_TIMEOUT_SEC, 2.0)

    def test_firmware_rx_overflow_and_strict_command_guards(self):
        from pathlib import Path
        ino = (Path(__file__).resolve().parent / 'firmware' / 'labgate_esp32s3' / 'labgate_esp32s3.ino').read_text(encoding='utf-8')
        self.assertIn('rxOverflow', ino)
        self.assertIn("line[5] == '\\0' || line[5] == ':'", ino)
        self.assertIn("line[4] == '\\0' || line[4] == ':'", ino)


if __name__ == '__main__':
    unittest.main()

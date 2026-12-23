"""LabGate Two-Mode Kiosk Application (Student Kiosk + Key-Protected Admin Panel)."""
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import threading

try:
    import winsound
except ImportError:
    winsound = None

from PyQt6.QtCore import QEvent, QLockFile, QObject, QProcess, QProcessEnvironment, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from attempt_limiter import AttemptTracker
import error_codes as ec
from hardware_bridge import SerialHardwareWorker, VirtualHardwareController, list_serial_ports
from storage import Store, normalize_uid
from ui_styles import (
    KVKK_NOTICE_TEXT,
    KVKK_VERSION,
    apply_theme,
    button,
    field,
    fill,
    render_camera_pixmap,
    table,
    theme_colors,
    tinted_svg_icon,
)

ROOT = Path(__file__).resolve().parent


def _reject_nonfinite(constant):
    raise ValueError(f'Geçersiz JSON sabiti: {constant}')


class FaceWorkerClient(QObject):
    """Manages persistent isolated face_worker.py daemon with watchdog & fail-closed restart."""

    ready_changed = pyqtSignal(bool)
    progress_received = pyqtSignal(dict)
    command_finished = pyqtSignal(str, dict)  # (cmd, response_dict)
    command_failed = pyqtSignal(str, str, str)  # (cmd, error_code, message)

    def __init__(self, parent=None, enabled=True):
        super().__init__(parent)
        self._enabled = enabled
        self._proc = None
        self._buf = bytearray()
        self._next_id = 1
        self._pending = None  # {'id': int, 'cmd': str}
        self._queued = None   # Single high-priority slot (verify/enroll) waiting behind in-flight preview
        self._stopping = False
        self._permanent_fatal = False
        self.ready = False

        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._on_timeout)

    def is_busy(self):
        return self._pending is not None or self._queued is not None

    def start(self):
        if not self._enabled or self._stopping or self._permanent_fatal or self._proc is not None:
            return
        proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONIOENCODING', 'utf-8')
        env.insert('DLL_SEARCH_MODIFICATION_ENABLE', '1')
        py_dir = Path(sys.executable).resolve().parent
        extra_paths = [str(py_dir), str(py_dir / 'Library' / 'bin'), str(py_dir / 'Scripts')]
        current_path = env.value('PATH', '')
        env.insert('PATH', os.pathsep.join(extra_paths + ([current_path] if current_path else [])))
        proc.setProcessEnvironment(env)
        # Discard dependency stderr so biometric diagnostics are never written to logs.
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.readyReadStandardOutput.connect(self._on_stdout)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)
        self._proc = proc
        self._buf.clear()
        self.ready = False
        proc.start(sys.executable, [str(ROOT / 'face_worker.py'), 'daemon'])

    def _dispatch_now(self, cmd, payload, timeout_ms):
        req_id = self._next_id
        self._next_id += 1
        body = {'id': req_id, 'cmd': cmd, **payload}
        self._pending = {'id': req_id, 'cmd': cmd}
        self._watchdog.start(timeout_ms)
        self._proc.write((json.dumps(body, allow_nan=False) + '\n').encode('utf-8'))
        return True

    def _send(self, cmd, payload, timeout_ms, priority=False):
        if not self._enabled or self._permanent_fatal:
            return False
        if self._proc is None or not self.ready:
            self.start()
            return False
        if self._pending is not None:
            # Queue high-priority verify/enroll behind an in-flight preview so live preview never starves MFA.
            if priority and self._pending['cmd'] == 'preview' and self._queued is None:
                self._queued = (cmd, payload, timeout_ms)
                return True
            return False
        return self._dispatch_now(cmd, payload, timeout_ms)

    def _drain_queue(self):
        if self._pending is None and self._queued is not None and self._proc is not None and self.ready:
            cmd, payload, timeout_ms = self._queued
            self._queued = None
            self._dispatch_now(cmd, payload, timeout_ms)

    def request_preview(self, camera_index):
        return self._send('preview', {'cameraIndex': int(camera_index)}, timeout_ms=4000, priority=False)

    def request_enroll(self, camera_index, timeout_sec=6):
        return self._send(
            'enroll',
            {'cameraIndex': int(camera_index), 'timeoutSec': int(timeout_sec)},
            timeout_ms=(int(timeout_sec) + 8) * 1000,
            priority=True,
        )

    def request_verify(self, camera_index, encoding, tolerance, timeout_sec, liveness, blink_ear):
        return self._send(
            'verify',
            {
                'cameraIndex': int(camera_index),
                'encoding': encoding,
                'tolerance': float(tolerance),
                'timeoutSec': int(timeout_sec),
                'liveness': bool(liveness),
                'blinkEar': float(blink_ear),
            },
            timeout_ms=(int(timeout_sec) + 6) * 1000,
            priority=True,
        )

    def _on_stdout(self):
        if not self._proc:
            return
        self._buf.extend(bytes(self._proc.readAllStandardOutput()))
        if len(self._buf) > 5_000_000:
            self._abort_pending(ec.CODE_KAMERA_HATASI, 'Kamera servisi geçersiz boyutta yanıt döndürdü.')
            self._restart_worker()
            return
        while b'\n' in self._buf:
            idx = self._buf.index(b'\n')
            raw = bytes(self._buf[:idx])
            del self._buf[:idx + 1]
            line = raw.strip()
            if not line:
                continue
            try:
                data = json.loads(line, parse_constant=_reject_nonfinite)
                if not isinstance(data, dict):
                    raise ValueError('dict expected')
            except Exception:
                self._abort_pending(ec.CODE_KAMERA_HATASI, 'Kamera servisi bozuk yanıt döndürdü.')
                self._restart_worker()
                return
            event = data.get('event')
            if event == 'ready':
                self.ready = True
                self.ready_changed.emit(True)
                self._drain_queue()
                continue
            if event == 'fatal':
                self.ready = False
                self._permanent_fatal = True
                self.ready_changed.emit(False)
                self._abort_pending(ec.CODE_SISTEM_HATASI, 'Kamera kütüphaneleri yüklenemedi.')
                continue
            if event == 'progress':
                self.progress_received.emit(data)
                continue
            if self._pending and data.get('id') == self._pending['id']:
                cmd = self._pending['cmd']
                self._pending = None
                self._watchdog.stop()
                self.command_finished.emit(cmd, data)
                self._drain_queue()

    def _on_timeout(self):
        self._abort_pending(ec.CODE_ZAMAN_ASIMI, ec.describe_code(ec.CODE_ZAMAN_ASIMI))
        self._restart_worker()

    def _on_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._abort_pending(ec.CODE_KAMERA_HATASI, 'Kamera alt süreci başlatılamadı.')
            self._cleanup_proc()

    def _on_finished(self, _code, _status):
        self.ready = False
        self.ready_changed.emit(False)
        if self._pending is not None or self._queued is not None:
            self._abort_pending(ec.CODE_KAMERA_HATASI, 'Kamera servisi beklenmedik biçimde kapandı.')
        self._cleanup_proc()
        if not self._stopping and self._enabled and not self._permanent_fatal:
            QTimer.singleShot(1000, self.start)

    def _abort_pending(self, code, message):
        self._watchdog.stop()
        pending = self._pending
        queued = self._queued
        self._pending = None
        self._queued = None
        if queued is not None:
            self.command_failed.emit(queued[0], code, message)
        elif pending is not None:
            self.command_failed.emit(pending['cmd'], code, message)

    def _cleanup_proc(self):
        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None

    def _restart_worker(self):
        if self._proc is not None:
            self._proc.kill()

    def shutdown(self):
        self._stopping = True
        self._watchdog.stop()
        if self._proc is not None:
            try:
                self._proc.write(b'{"id":0,"cmd":"shutdown"}\n')
                self._proc.waitForFinished(1000)
            except Exception:
                pass
            if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
                self._proc.kill()
                self._proc.waitForFinished(1000)
            self._cleanup_proc()


class Window(QMainWindow):
    def __init__(self, store, *, auto_start_worker=True, auto_start_serial=True):
        super().__init__()
        self.store = store
        self.config = self.store.get_config()
        self.mode = 'kiosk'
        self._admin_key = None
        self._allow_close = False
        self._verifying = False
        self._active_job = None
        self._virtual_bar_enabled = False
        self._kiosk_last_image = None
        self._kiosk_last_box = None
        self._hw_state = 'disconnected'
        self._hw_detail = 'ESP32-S3 bekleniyor'
        self._last_hw_commands = []
        self._log_page = 0
        self._log_page_size = 50
        self._editing_user_id = None
        self._editing_course_id = None

        self.attempts = AttemptTracker(
            max_failures=self.config['max_failed_attempts'],
            lockout_seconds=self.config['lockout_seconds'],
        )
        self.virtual_hw = VirtualHardwareController(self)
        self.virtual_hw.card_scanned.connect(self.handle_card_scan)
        self.virtual_hw.led_changed.connect(self._on_virtual_led)

        self.serial_hw = SerialHardwareWorker(
            port=self.config['uart_port'],
            baud=self.config['uart_baud'],
            parent=self,
        )
        self.serial_hw.card_scanned.connect(self.handle_card_scan)
        self.serial_hw.status_changed.connect(self._on_hw_status)
        self.serial_hw.device_error.connect(self._on_hw_error)
        self.serial_hw.pong_received.connect(self._on_hw_pong)

        self.worker = FaceWorkerClient(self, enabled=auto_start_worker)
        self.worker.progress_received.connect(self.on_worker_progress)
        self.worker.command_finished.connect(self.on_worker_command_finished)
        self.worker.command_failed.connect(self.on_worker_command_failed)

        self.setWindowTitle('LabGate | Akıllı Laboratuvar Güvenlik Kiosku')
        self.resize(1320, 800)
        self.setMinimumSize(1020, 680)

        self.root_stack = QStackedWidget()
        self.setCentralWidget(self.root_stack)

        self._build_kiosk_screen()
        self._build_admin_shell()
        self.root_stack.setCurrentIndex(0)
        self._apply_current_theme()

        # Live camera preview timer (~7 FPS when idle)
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(150)
        self.preview_timer.timeout.connect(self._poll_preview)

        # Auto-clear student info/photo after verification
        self.kiosk_reset_timer = QTimer(self)
        self.kiosk_reset_timer.setSingleShot(True)
        self.kiosk_reset_timer.timeout.connect(self.clear_kiosk_result)

        # Admin inactivity auto-lock timer
        self.admin_idle_timer = QTimer(self)
        self.admin_idle_timer.setSingleShot(True)
        self.admin_idle_timer.timeout.connect(self._on_admin_idle_timeout)

        QApplication.instance().installEventFilter(self)

        self.refresh_kiosk_banner()
        if auto_start_worker:
            self.worker.start()
            self.preview_timer.start()
        if auto_start_serial:
            self.serial_hw.start()

    def eventFilter(self, obj, event):
        try:
            if self.mode == 'admin' and event.type() in (
                QEvent.Type.MouseButtonPress,
                QEvent.Type.KeyPress,
                QEvent.Type.MouseMove,
            ):
                self._reset_admin_idle_timer()
            return super().eventFilter(obj, event)
        except RuntimeError:
            return False

    def _reset_admin_idle_timer(self):
        if self.mode == 'admin':
            mins = max(1, int(self.config.get('admin_idle_minutes', 10)))
            self.admin_idle_timer.start(mins * 60 * 1000)

    def _on_admin_idle_timeout(self):
        if self.mode == 'admin' and not self._verifying:
            self.enter_kiosk_mode()

    def _palette(self):
        return theme_colors(self.config.get('theme', 'light'))

    def _apply_current_theme(self):
        theme = self.config.get('theme', 'light')
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, ROOT, theme=theme)
        icon_color = self._palette()['icon']
        if hasattr(self, 'admin_nav'):
            for idx, icon_name in enumerate(('attendance', 'users', 'history', 'panel')):
                item = self.admin_nav.item(idx)
                if item is not None:
                    item.setIcon(tinted_svg_icon(ROOT / 'assets' / f'{icon_name}.svg', icon_color))

    def _build_kiosk_screen(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        top = QFrame()
        top.setObjectName('kioskTop')
        tl = QHBoxLayout(top)
        tl.setContentsMargins(24, 10, 24, 10)
        tl.setSpacing(12)
        brand = QLabel('LabGate')
        brand.setObjectName('brand')
        tl.addWidget(brand)
        self.kiosk_session_pill = QLabel('Serbest Giriş')
        self.kiosk_session_pill.setObjectName('kioskPill')
        tl.addWidget(self.kiosk_session_pill)
        tl.addStretch()
        self.kiosk_hw_badge = QLabel('ESP32 Bekleniyor')
        self.kiosk_hw_badge.setObjectName('hwDisconnected')
        tl.addWidget(self.kiosk_hw_badge)
        self.btn_admin_login = button('Yönetici', self._prompt_admin_login, 'secondary')
        tl.addWidget(self.btn_admin_login)
        outer.addWidget(top)

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(28, 22, 28, 22)
        bl.setSpacing(22)

        cam_card = QFrame()
        cam_card.setObjectName('card')
        cl = QVBoxLayout(cam_card)
        cl.setContentsMargins(18, 16, 18, 14)
        cl.setSpacing(10)
        self.kiosk_preview = QLabel('◎\n\nKamera bekleniyor…')
        self.kiosk_preview.setObjectName('camera')
        self.kiosk_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.kiosk_preview.setMinimumSize(480, 360)
        self.kiosk_preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        cl.addWidget(self.kiosk_preview, 1)
        privacy = QLabel('Ham fotoğraf kaydedilmez · 6698 KVKK Madde 6 uyumlu yerel doğrulama')
        privacy.setObjectName('subtitle')
        privacy.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cl.addWidget(privacy)
        bl.addWidget(cam_card, 3)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(16)

        status_card = QFrame()
        status_card.setObjectName('card')
        sl = QVBoxLayout(status_card)
        sl.setContentsMargins(26, 26, 26, 22)
        sl.setSpacing(14)
        sl.addStretch(1)
        self.kiosk_icon = QLabel('◎')
        self.kiosk_icon.setObjectName('kioskIcon')
        self.kiosk_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sl.addWidget(self.kiosk_icon)
        self.kiosk_decision = QLabel('Kart Bekleniyor')
        self.kiosk_decision.setObjectName('decision')
        self.kiosk_decision.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.kiosk_decision.setWordWrap(True)
        sl.addWidget(self.kiosk_decision)
        self.kiosk_student_label = QLabel('—')
        self.kiosk_student_label.setObjectName('studentName')
        self.kiosk_student_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.kiosk_student_label.setWordWrap(True)
        sl.addWidget(self.kiosk_student_label)
        self.kiosk_note = QLabel('RFID öğrenci kartınızı okuyucuya yaklaştırın.')
        self.kiosk_note.setObjectName('subtitle')
        self.kiosk_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.kiosk_note.setWordWrap(True)
        sl.addWidget(self.kiosk_note)
        sl.addStretch(2)
        self.kiosk_led_badge = QLabel('●  LED: BEKLEMEDE')
        self.kiosk_led_badge.setObjectName('ledIdle')
        self.kiosk_led_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sl.addWidget(self.kiosk_led_badge)
        rl.addWidget(status_card, 1)

        # Optional virtual UART test bar (hidden by default; admin toggles for pre-hardware demo)
        self.kiosk_virtual_bar = QFrame()
        self.kiosk_virtual_bar.setObjectName('card')
        vbl = QVBoxLayout(self.kiosk_virtual_bar)
        vbl.setContentsMargins(16, 12, 16, 12)
        vbl.addWidget(QLabel('Sanal Donanım Testi (ESP32 gelene kadar)'))
        vrow = QHBoxLayout()
        self.kiosk_virtual_uid = field('Kart UID (örn. A1B2C3D4)')
        self.kiosk_virtual_uid.returnPressed.connect(self._tap_kiosk_virtual_uid)
        vrow.addWidget(self.kiosk_virtual_uid, 1)
        vrow.addWidget(button('Kart Okut', self._tap_kiosk_virtual_uid))
        vbl.addLayout(vrow)
        self.kiosk_virtual_bar.setVisible(False)
        rl.addWidget(self.kiosk_virtual_bar)

        bl.addWidget(right, 2)
        outer.addWidget(body, 1)
        self.root_stack.addWidget(page)

    def _build_admin_shell(self):
        self.admin_container = QWidget()
        row = QHBoxLayout(self.admin_container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        side = QFrame()
        side.setObjectName('sidebar')
        side.setFixedWidth(225)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 12, 12, 12)
        sl.setSpacing(6)
        brand = QLabel('LabGate')
        brand.setObjectName('brand')
        sl.addWidget(brand)
        sub = QLabel('  Yönetici Paneli')
        sub.setObjectName('subtitle')
        sl.addWidget(sub)
        self.admin_nav = QListWidget()
        self.admin_nav.addItems([
            'Yoklama',
            'Öğrenciler ve Yüz',
            'Geçmiş',
            'Donanım ve Ayarlar',
        ])
        sl.addWidget(self.admin_nav, 1)
        self.admin_session_status = QLabel('Aktif yoklama yok')
        self.admin_session_status.setObjectName('kioskPillWarn')
        self.admin_session_status.setWordWrap(True)
        self.admin_session_status.setStyleSheet('font-size:11px; padding:6px 8px;')
        sl.addWidget(self.admin_session_status)
        sl.addWidget(button('← Kiosk Ekranına Dön', self.enter_kiosk_mode, 'success'))
        row.addWidget(side)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(24, 18, 24, 16)
        rl.setSpacing(12)

        self.admin_banner = QLabel()
        self.admin_banner.setObjectName('warnBanner')
        self.admin_banner.setWordWrap(True)
        self.admin_banner.setVisible(False)
        rl.addWidget(self.admin_banner)

        self.admin_pages = QStackedWidget()
        rl.addWidget(self.admin_pages, 1)

        self._make_tab_attendance()
        self._make_tab_users()
        self._make_tab_history()
        self._make_tab_system()

        self.admin_nav.currentRowChanged.connect(self.admin_pages.setCurrentIndex)
        self.admin_nav.setCurrentRow(0)

        self.admin_result = QLabel('Hazır.')
        self.admin_result.setObjectName('result')
        self.admin_result.setWordWrap(True)
        self.admin_result.setTextFormat(Qt.TextFormat.PlainText)
        rl.addWidget(self.admin_result)
        row.addWidget(right, 1)
        self.root_stack.addWidget(self.admin_container)

    def _admin_page(self, title, subtitle):
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(4, 2, 10, 8)
        box.setSpacing(14)
        h = QLabel(title)
        h.setObjectName('title')
        box.addWidget(h)
        s = QLabel(subtitle)
        s.setObjectName('subtitle')
        s.setWordWrap(True)
        box.addWidget(s)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        self.admin_pages.addWidget(scroll)
        return box

    def _guard_admin(self, fn):
        try:
            if not self._admin_key or not self.store.check_key(self._admin_key):
                raise ValueError('Yönetici oturumu geçersiz; yeniden giriş yapın.')
            fn()
        except Exception as exc:
            self._report_admin(str(exc), True)

    def _make_tab_attendance(self):
        box = self._admin_page(
            'Ders Yoklaması',
            'Dersi seçip oturum açın; öğrenciler Kiosk ekranında kart + yüz doğrulaması yaptıkça otomatik işaretlenir.',
        )

        # Primary daily session card
        session_card = QFrame()
        session_card.setObjectName('card')
        sl = QVBoxLayout(session_card)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.setSpacing(10)

        top_row = QHBoxLayout()
        self.att_summary = QLabel('Henüz oturum yok')
        self.att_summary.setObjectName('cardTitle')
        top_row.addWidget(self.att_summary, 1)
        top_row.addWidget(button('+ Yeni Ders', self._open_new_course_form))
        self.btn_toggle_course_mgmt = button('Dersi / Listeyi Düzenle ▴', self._toggle_course_mgmt, 'secondary')
        top_row.addWidget(self.btn_toggle_course_mgmt)
        sl.addLayout(top_row)

        crow = QHBoxLayout()
        crow.addWidget(QLabel('Ders'))
        self.course_combo = QComboBox()
        self.course_combo.currentIndexChanged.connect(self._on_course_changed)
        crow.addWidget(self.course_combo, 1)
        self.session_title = field('Oturum başlığı')
        self.session_title.setText(datetime.now().strftime('%d.%m.%Y') + ' · Ders yoklaması')
        crow.addWidget(self.session_title, 1)
        crow.addWidget(button('Yoklamayı Başlat', lambda: self._guard_admin(self.open_attendance)))
        self.btn_toggle_exit_phase = button('Çıkış Moduna Geç', lambda: self._guard_admin(self.toggle_exit_phase), 'secondary')
        crow.addWidget(self.btn_toggle_exit_phase)
        crow.addWidget(button('Aktif Yoklamayı Kapat', lambda: self._guard_admin(self.close_attendance), 'secondary'))
        sl.addLayout(crow)

        vrow = QHBoxLayout()
        vrow.addWidget(QLabel('Görüntülenen oturum'))
        self.att_sessions = QComboBox()
        self.att_sessions.currentIndexChanged.connect(self._refresh_attendance_table)
        vrow.addWidget(self.att_sessions, 1)
        vrow.addWidget(button('Manuel İşaretle', lambda: self._guard_admin(self.manual_mark_selected_attendance), 'secondary'))
        vrow.addWidget(button('CSV Dışa Aktar', lambda: self._guard_admin(self.export_attendance_dialog), 'secondary'))
        vrow.addWidget(button('Dönem Özeti CSV', lambda: self._guard_admin(self.export_course_summary_dialog), 'secondary'))
        vrow.addWidget(button('Oturumu Sil', lambda: self._guard_admin(self.delete_selected_session), 'danger'))
        sl.addLayout(vrow)
        box.addWidget(session_card)

        # Always-accessible course & roster management card
        self.course_mgmt_card = QFrame()
        self.course_mgmt_card.setObjectName('card')
        cl = QVBoxLayout(self.course_mgmt_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)
        cm_head = QLabel('Ders Ekle / Düzenle ve Sınıf Listesi')
        cm_head.setObjectName('cardTitle')
        cl.addWidget(cm_head)

        edit_row = QHBoxLayout()
        self.course_code = field('Ders kodu (örn. BM301)')
        self.course_name = field('Ders adı')
        self.course_teacher = field('Öğretim elemanı')
        edit_row.addWidget(self.course_code, 1)
        edit_row.addWidget(self.course_name, 2)
        edit_row.addWidget(self.course_teacher, 2)
        cl.addLayout(edit_row)

        course_btn_row = QHBoxLayout()
        course_btn_row.addWidget(button('+ Yeni Ders Ekle', lambda: self._guard_admin(self.add_course)))
        course_btn_row.addWidget(button('Seçili Dersi Güncelle', lambda: self._guard_admin(self.update_selected_course), 'secondary'))
        course_btn_row.addWidget(button('Formu Temizle', self._clear_course_form, 'secondary'))
        course_btn_row.addWidget(button('Dersi Sil', lambda: self._guard_admin(self.delete_selected_course), 'danger'))
        course_btn_row.addStretch()
        cl.addLayout(course_btn_row)

        roster_hdr = QHBoxLayout()
        roster_hdr.addWidget(QLabel('Derse kayıtlı öğrenciler:'))
        roster_hdr.addStretch()
        roster_hdr.addWidget(button('Tümünü Seç', lambda: self._set_all_members_checked(True), 'secondary'))
        roster_hdr.addWidget(button('Seçimi Kaldır', lambda: self._set_all_members_checked(False), 'secondary'))
        cl.addLayout(roster_hdr)

        self.member_list = QListWidget()
        self.member_list.setObjectName('members')
        self.member_list.setMinimumHeight(96)
        self.member_list.setMaximumHeight(165)
        cl.addWidget(self.member_list)
        self.chk_sync_active_roster = QCheckBox('Kaydederken açık yoklama oturumuna yeni öğrencileri de ekle')
        self.chk_sync_active_roster.setChecked(True)
        cl.addWidget(self.chk_sync_active_roster)
        cl.addWidget(button('Seçili Öğrencileri Derse Kaydet', lambda: self._guard_admin(self.save_course_members), 'secondary'))
        self.course_mgmt_card.setVisible(True)
        box.addWidget(self.course_mgmt_card)

        self.att_table = table(['Öğrenci no', 'Ad soyad', 'Durum', 'Giriş saati', 'Çıkış saati', 'Süre'])
        self.att_table.setMinimumHeight(180)
        box.addWidget(self.att_table, 1)

    def _toggle_course_mgmt(self):
        vis = not self.course_mgmt_card.isVisible()
        self.course_mgmt_card.setVisible(vis)
        self.btn_toggle_course_mgmt.setText('Dersi / Listeyi Düzenle ▴' if vis else 'Dersi / Listeyi Düzenle ▾')

    def _clear_course_form(self):
        self.course_code.clear()
        self.course_name.clear()
        self.course_teacher.clear()
        self.course_code.setFocus()

    def _open_new_course_form(self):
        self.course_mgmt_card.setVisible(True)
        self.btn_toggle_course_mgmt.setText('Dersi / Listeyi Düzenle ▴')
        self._clear_course_form()

    def _set_all_members_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.member_list.count()):
            self.member_list.item(i).setCheckState(state)

    def _make_tab_users(self):
        box = self._admin_page(
            'Öğrenciler ve Yüz Kaydı',
            'Öğrenci kayıtlarını yönetin, kayıp RFID kart UID bilgisini güncelleyin ve KVKK onayıyla yüz referansı tanımlayın.',
        )

        # Clean top toolbar
        trow = QHBoxLayout()
        self.btn_toggle_user_form = button('+ Öğrenci Ekle / Düzenle', self._toggle_user_form)
        trow.addWidget(self.btn_toggle_user_form)
        trow.addWidget(button('CSV İçe Aktar', lambda: self._guard_admin(self.import_users_csv_dialog), 'secondary'))
        trow.addWidget(button('Yetkiyi Değiştir', lambda: self._guard_admin(self.toggle_selected_authority), 'secondary'))
        trow.addWidget(button('Öğrenciyi Sil (KVKK)', lambda: self._guard_admin(self.delete_selected_user), 'danger'))
        trow.addStretch()
        self.user_search = field('Ara: ad, no veya kart UID')
        self.user_search.setMinimumWidth(220)
        self.user_search.textChanged.connect(self._refresh_users_table)
        trow.addWidget(self.user_search)
        box.addLayout(trow)

        # Collapsible student add/edit card
        self.user_form_card = QFrame()
        self.user_form_card.setObjectName('card')
        fl = QVBoxLayout(self.user_form_card)
        fl.setContentsMargins(16, 14, 16, 14)
        fl.setSpacing(10)
        frow = QHBoxLayout()
        self.user_number = field('Öğrenci no (11 rakam)')
        self.user_number.setMaxLength(11)
        self.user_name = field('Ad soyad')
        self.user_name.setMaxLength(120)
        self.user_uid = field('Kart UID (kartı okutun veya yazın)')
        self.user_uid.setMaxLength(60)
        self.user_auth = QCheckBox('Giriş yetkisi var')
        self.user_auth.setChecked(True)
        frow.addWidget(self.user_number, 1)
        frow.addWidget(self.user_name, 2)
        frow.addWidget(self.user_uid, 1)
        frow.addWidget(self.user_auth)
        fl.addLayout(frow)
        brow = QHBoxLayout()
        brow.addWidget(button('Yeni Öğrenci Kaydet', lambda: self._guard_admin(self.save_new_user)))
        brow.addWidget(button('Seçiliyi Güncelle', lambda: self._guard_admin(self.update_selected_user), 'secondary'))
        brow.addWidget(button('Formu Temizle', self._clear_user_form, 'secondary'))
        brow.addStretch()
        fl.addLayout(brow)
        self.user_form_card.setVisible(len(self.store.users()) == 0)
        box.addWidget(self.user_form_card)

        self.users_table = table(['ID', 'Öğrenci no', 'Ad soyad', 'Kart UID', 'Yetki', 'Referans yüz', 'Saklama sonu'])
        self.users_table.setMinimumHeight(180)
        self.users_table.itemSelectionChanged.connect(self._on_user_selected)
        box.addWidget(self.users_table, 1)

        # Compact bottom Face Enrollment & KVKK card
        face_card = QFrame()
        face_card.setObjectName('card')
        fc_row = QHBoxLayout(face_card)
        fc_row.setContentsMargins(16, 14, 16, 14)
        fc_row.setSpacing(16)

        self.admin_cam_preview = QLabel('Canlı kamera\nönizlemesi')
        self.admin_cam_preview.setObjectName('camera')
        self.admin_cam_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.admin_cam_preview.setFixedSize(240, 165)
        fc_row.addWidget(self.admin_cam_preview)

        fc_right = QVBoxLayout()
        fc_right.setSpacing(8)
        fc_title = QLabel('Seçili Öğrenci İçin Referans Yüz Kaydı (KVKK Madde 6)')
        fc_title.setObjectName('cardTitle')
        fc_right.addWidget(fc_title)
        self.admin_cam_quality = QLabel('Tablodan bir öğrenci seçin; kamera kalitesi burada görünür.')
        self.admin_cam_quality.setObjectName('subtitle')
        fc_right.addWidget(self.admin_cam_quality)
        self.consent = QCheckBox('KVKK aydınlatma metnini okudum, yüz vektörümün yerel şifreli saklanmasını onaylıyorum')
        self.replace = QCheckBox('Mevcut referans yüz kaydını değiştir')
        fc_right.addWidget(self.consent)
        fc_right.addWidget(self.replace)
        act_row = QHBoxLayout()
        act_row.addWidget(button('KVKK Metnini Oku', self._show_kvkk_dialog, 'secondary'))
        act_row.addWidget(button('Referans Yüz Kaydet', lambda: self._guard_admin(self.enroll_selected_face)))
        act_row.addWidget(button('Referansı Sil', lambda: self._guard_admin(self.delete_selected_face), 'danger'))
        act_row.addStretch()
        fc_right.addLayout(act_row)
        fc_row.addLayout(fc_right, 1)
        box.addWidget(face_card)

    def _toggle_user_form(self):
        self.user_form_card.setVisible(not self.user_form_card.isVisible())

    def _make_tab_history(self):
        box = self._admin_page(
            'İşlem Geçmişi',
            'Doğrulama kayıtlarını arayın, hata koduna veya tarihe göre süzün ve denetim raporu dışa aktarın.',
        )
        frow = QHBoxLayout()
        self.log_search = field('Ara: ad, no, UID, açıklama')
        self.log_code = QComboBox()
        self.log_code.addItem('Tüm kodlar', 'ALL')
        for code in ec.ALL_CODES:
            self.log_code.addItem(code, code)
        self.log_from = field('Başlangıç (YYYY-AA-GG)')
        self.log_to = field('Bitiş (YYYY-AA-GG)')
        self.log_include_sim = QCheckBox('Simülasyon')
        self.log_include_sim.setChecked(True)
        frow.addWidget(self.log_search, 2)
        frow.addWidget(self.log_code, 1)
        frow.addWidget(self.log_from, 1)
        frow.addWidget(self.log_to, 1)
        frow.addWidget(self.log_include_sim)
        frow.addWidget(button('Filtrele', self._apply_log_filter))
        frow.addWidget(button('CSV Rapor', lambda: self._guard_admin(self.export_logs_dialog), 'secondary'))
        box.addLayout(frow)

        self.history_table = table(['Zaman', 'Öğrenci', 'UID', 'Kod', 'Mesafe', 'Canlılık', 'Fiziksel', 'Kaynak', 'Açıklama'])
        box.addWidget(self.history_table, 1)

        prow = QHBoxLayout()
        prow.addWidget(button('← Önceki', self._prev_log_page, 'secondary'))
        self.log_page_label = QLabel('Sayfa 1')
        self.log_page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        prow.addWidget(self.log_page_label, 1)
        prow.addWidget(button('Sonraki →', self._next_log_page, 'secondary'))
        box.addLayout(prow)

    def _make_tab_system(self):
        box = self._admin_page(
            'Donanım ve Ayarlar',
            'ESP32-S3 bağlantısını, tema/doğrulama ayarlarını ve KVKK güvenliğini tek yerden yönetin.',
        )
        self.admin_stats = QLabel()
        self.admin_stats.setObjectName('subtitle')
        box.addWidget(self.admin_stats)

        tabs = QTabWidget()
        box.addWidget(tabs, 1)

        # Sub-tab 1: ESP32 & Virtual Test
        hw_tab = QWidget()
        hw_tab.setObjectName('tabBody')
        hw_layout = QVBoxLayout(hw_tab)
        hw_layout.setContentsMargins(14, 14, 14, 14)
        hw_layout.setSpacing(14)

        hw_card = QFrame()
        hw_card.setObjectName('card')
        hl = QVBoxLayout(hw_card)
        hl.setContentsMargins(16, 14, 16, 14)
        hl.addWidget(QLabel('ESP32 USB Seri Port (115200 baud)'))
        self.admin_hw_status = QLabel(self._hw_detail)
        self.admin_hw_status.setObjectName('subtitle')
        hl.addWidget(self.admin_hw_status)
        prow = QHBoxLayout()
        self.port_combo = QComboBox()
        prow.addWidget(QLabel('Port'))
        prow.addWidget(self.port_combo, 1)
        prow.addWidget(button('Tara', self._refresh_ports, 'secondary'))
        prow.addWidget(button('Bağlan / Kaydet', lambda: self._guard_admin(self._apply_uart_port)))
        prow.addWidget(button('PING', lambda: self._guard_admin(self._ping_esp32), 'secondary'))
        hl.addLayout(prow)
        lrow = QHBoxLayout()
        lrow.addWidget(button('Yeşil LED Test', lambda: self._guard_admin(lambda: self._test_esp32_led('ALLOW')), 'success'))
        lrow.addWidget(button('Kırmızı LED Test', lambda: self._guard_admin(lambda: self._test_esp32_led('DENY')), 'danger'))
        lrow.addWidget(button('LED Söndür', lambda: self._guard_admin(lambda: self._test_esp32_led('RESET')), 'secondary'))
        lrow.addStretch()
        hl.addLayout(lrow)
        hw_layout.addWidget(hw_card)

        virt_card = QFrame()
        virt_card.setObjectName('card')
        vl = QVBoxLayout(virt_card)
        vl.setContentsMargins(16, 14, 16, 14)
        vl.addWidget(QLabel('Donanım Öncesi Sanal UART Testi (Gerçek Kamera + Yoklama)'))
        vrow = QHBoxLayout()
        self.virt_test_uid = field('Örnek Kart UID: A1B2C3D4')
        vrow.addWidget(self.virt_test_uid, 1)
        vrow.addWidget(button('Kioskta Sanal Kart Okut', lambda: self._guard_admin(self._trigger_virtual_from_admin)))
        vl.addLayout(vrow)
        self.chk_kiosk_vbar = QCheckBox('Öğrenci Kiosk ekranında Sanal Test Çubuğunu göster (donanım gelene kadar)')
        self.chk_kiosk_vbar.toggled.connect(self.set_virtual_bar_visible)
        vl.addWidget(self.chk_kiosk_vbar)
        hw_layout.addWidget(virt_card)

        sim_card = QFrame()
        sim_card.setObjectName('card')
        sl = QVBoxLayout(sim_card)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.addWidget(QLabel('Geliştirici Simülasyonu (Kamera olmadan log testi — yoklama yazmaz)'))
        srow = QHBoxLayout()
        self.sim_uid = field('Kart UID')
        self.sim_uid.setText('A1B2C3D4')
        self.sim_mock = QCheckBox('Yüz eşleşmesini taklit et')
        self.sim_mock.setChecked(True)
        srow.addWidget(self.sim_uid, 1)
        srow.addWidget(self.sim_mock)
        srow.addWidget(button('Simülasyon Kaydı At', lambda: self._guard_admin(self.run_simulation), 'secondary'))
        sl.addLayout(srow)
        hw_layout.addWidget(sim_card)
        hw_layout.addStretch()
        tabs.addTab(hw_tab, 'ESP32 ve Sanal Test')

        # Sub-tab 2: Verification & Theme Settings
        cfg_tab = QWidget()
        cfg_tab.setObjectName('tabBody')
        cfg_layout = QVBoxLayout(cfg_tab)
        cfg_layout.setContentsMargins(14, 14, 14, 14)
        fl = QFormLayout()
        fl.setSpacing(10)

        self.cfg_theme = QComboBox()
        self.cfg_theme.addItem('Açık Tema (Önerilen)', 'light')
        self.cfg_theme.addItem('Koyu Tema', 'dark')

        self.cfg_threshold = QDoubleSpinBox()
        self.cfg_threshold.setRange(0.25, 0.60)
        self.cfg_threshold.setSingleStep(0.01)
        self.cfg_threshold.setDecimals(2)

        self.cfg_timeout = QSpinBox()
        self.cfg_timeout.setRange(5, 30)

        self.cfg_liveness = QCheckBox('Göz kırpma (EAR) canlılık kontrolü aktif')

        self.cfg_blink_ear = QDoubleSpinBox()
        self.cfg_blink_ear.setRange(0.15, 0.30)
        self.cfg_blink_ear.setSingleStep(0.01)
        self.cfg_blink_ear.setDecimals(2)

        self.cfg_max_attempts = QSpinBox()
        self.cfg_max_attempts.setRange(1, 10)

        self.cfg_lockout = QSpinBox()
        self.cfg_lockout.setRange(10, 600)

        self.cfg_camera_idx = QSpinBox()
        self.cfg_camera_idx.setRange(0, 10)

        self.cfg_hw_access = QCheckBox('Fiziksel erişim çıkışı aktif (ESP32 ALLOW + AccessGranted=1)')
        self.cfg_fullscreen = QCheckBox('Kiosk ekranı tam ekran açılsın')

        self.cfg_reset_sec = QSpinBox()
        self.cfg_reset_sec.setRange(2, 30)

        self.cfg_min_stay = QSpinBox()
        self.cfg_min_stay.setRange(0, 180)

        self.cfg_idle_min = QSpinBox()
        self.cfg_idle_min.setRange(1, 60)

        self.cfg_retention_days = QSpinBox()
        self.cfg_retention_days.setRange(1, 730)

        fl.addRow('Görünüm teması', self.cfg_theme)
        fl.addRow('Yüz eşik değeri (Öklid)', self.cfg_threshold)
        fl.addRow('Doğrulama zaman aşımı (sn)', self.cfg_timeout)
        fl.addRow('Canlılık testi', self.cfg_liveness)
        fl.addRow('Göz kırpma EAR eşiği', self.cfg_blink_ear)
        fl.addRow('Başarısız deneme limiti', self.cfg_max_attempts)
        fl.addRow('Kilit bekleme süresi (sn)', self.cfg_lockout)
        fl.addRow('Kamera indeksi', self.cfg_camera_idx)
        fl.addRow('Fiziksel erişim', self.cfg_hw_access)
        fl.addRow('Tam ekran kiosk', self.cfg_fullscreen)
        fl.addRow('Sonuç temizleme süresi (sn)', self.cfg_reset_sec)
        fl.addRow('Minimum derste kalma (dk)', self.cfg_min_stay)
        fl.addRow('Yönetici kilit süresi (dk)', self.cfg_idle_min)
        fl.addRow('KVKK saklama süresi (gün)', self.cfg_retention_days)
        fl.addRow('', button('Ayarları Kaydet', lambda: self._guard_admin(self.save_settings)))
        cfg_layout.addLayout(fl)
        cfg_layout.addStretch()
        tabs.addTab(cfg_tab, 'Doğrulama ve Tema')

        # Sub-tab 3: KVKK & Admin Key
        sec_tab = QWidget()
        sec_tab.setObjectName('tabBody')
        sec_layout = QVBoxLayout(sec_tab)
        sec_layout.setContentsMargins(14, 14, 14, 14)
        sec_layout.setSpacing(14)

        kvkk_card = QFrame()
        kvkk_card.setObjectName('card')
        kl = QVBoxLayout(kvkk_card)
        kl.setContentsMargins(16, 14, 16, 14)
        kl.addWidget(QLabel('KVKK Biyometrik Veri Saklama Denetimi'))
        self.kvkk_expired_label = QLabel('Süresi dolan biyometrik kayıt: 0')
        kl.addWidget(self.kvkk_expired_label)
        kl.addWidget(button('Süresi Dolan Biyometrik Verileri Güvenle İmha Et', lambda: self._guard_admin(self.purge_expired_biometrics_now), 'danger'))
        sec_layout.addWidget(kvkk_card)

        key_card = QFrame()
        key_card.setObjectName('card')
        kfl = QFormLayout(key_card)
        kfl.setContentsMargins(16, 14, 16, 14)
        self.key_current = field('Mevcut yönetim anahtarı', True)
        self.key_new = field('Yeni anahtar (en az 11 karakter)', True)
        self.key_confirm = field('Yeni anahtar (tekrar)', True)
        kfl.addRow('Mevcut anahtar', self.key_current)
        kfl.addRow('Yeni anahtar', self.key_new)
        kfl.addRow('Yeni anahtar tekrar', self.key_confirm)
        kfl.addRow('', button('Yönetim Anahtarını Değiştir', lambda: self._guard_admin(self.change_admin_key), 'secondary'))
        sec_layout.addWidget(key_card)
        sec_layout.addStretch()
        tabs.addTab(sec_tab, 'KVKK ve Anahtar')

        self._refresh_ports()
        self._load_settings_widgets()

    def _refresh_ports(self):
        if not hasattr(self, 'port_combo'):
            return
        cur = self.config.get('uart_port', 'AUTO')
        self.port_combo.clear()
        self.port_combo.addItem('AUTO (Otomatik ESP32 Keşfi)', 'AUTO')
        for p in list_serial_ports():
            self.port_combo.addItem(f"{p['device']} — {p['description']}", p['device'])
        idx = self.port_combo.findData(cur)
        if idx >= 0:
            self.port_combo.setCurrentIndex(idx)

    def _apply_uart_port(self):
        port = self.port_combo.currentData() or 'AUTO'
        self.config = self.store.update_config({'uart_port': port}, self._admin_key)
        self.serial_hw.set_port(port, self.config['uart_baud'])
        self._report_admin(f'Seri port ayarı güncellendi: {port}')

    def _ping_esp32(self):
        if not self.serial_hw.request_ping():
            self._report_admin('Bağlı ESP32-S3 portu yok.', True)
        else:
            self._report_admin('PING gönderildi; yanıt bekleniyor…')

    def _test_esp32_led(self, kind):
        if self.serial_hw.connected_port:
            self.serial_hw.send_command(kind, 2000)
            self._report_admin(f'ESP32 komut gönderildi: {kind}')
        else:
            self.virtual_hw.set_led(kind if kind != 'RESET' else 'IDLE', 2000)
            self._report_admin(f'Fiziksel ESP32 bağlı değil; sanal LED güncellendi: {kind}')

    def _trigger_virtual_from_admin(self):
        uid = normalize_uid(self.virt_test_uid.text())
        self.enter_kiosk_mode()
        self.virtual_hw.tap_card(uid)

    def run_simulation(self):
        uid = normalize_uid(self.sim_uid.text())
        user = self.store.find(uid)
        status = (
            'Kart kayıtlı değil'
            if not user
            else 'Giriş yetkisi yok'
            if not user['Yetki_Durumu']
            else 'SİMÜLASYON: başarılı'
            if self.sim_mock.isChecked()
            else 'SİMÜLASYON: yüz uyuşmazlığı'
        )
        self.store.log(uid, status)
        self.refresh_all()
        self._report_admin(status + ' · Fiziksel erişim: RED · Yoklama yazılmaz')

    def _show_kvkk_dialog(self):
        QMessageBox.information(self, 'KVKK Aydınlatma Metni', KVKK_NOTICE_TEXT)

    def _clear_user_form(self):
        self._editing_user_id = None
        self.user_number.clear()
        self.user_name.clear()
        self.user_uid.clear()
        self.user_auth.setChecked(True)

    def _selected_user_id(self):
        row = self.users_table.currentRow()
        if row < 0:
            raise ValueError('Önce tablodan bir öğrenci seçin.')
        item = self.users_table.item(row, 0)
        if item is None:
            raise ValueError('Önce tablodan bir öğrenci seçin.')
        return int(item.text())

    def _on_user_selected(self):
        row = self.users_table.currentRow()
        if row < 0:
            return
        item = self.users_table.item(row, 0)
        if item is None:
            return
        user_id = int(item.text())
        user = self.store.find_by_id(user_id)
        if not user:
            return
        self._editing_user_id = user['Id']
        self.user_number.setText(user['OgrenciNo'])
        self.user_name.setText(user['AdSoyad'])
        self.user_uid.setText(user['Kart_UID'])
        self.user_auth.setChecked(bool(user['Yetki_Durumu']))

    def save_new_user(self):
        self.store.save_user(
            self.user_number.text(),
            self.user_name.text(),
            self.user_uid.text(),
            self.user_auth.isChecked(),
            self._admin_key,
        )
        self._clear_user_form()
        self.refresh_all()
        self._report_admin('Öğrenci kaydedildi.')

    def update_selected_user(self):
        user_id = self._editing_user_id or self._selected_user_id()
        self.store.update_user(
            user_id,
            self.user_number.text(),
            self.user_name.text(),
            self.user_uid.text(),
            self.user_auth.isChecked(),
            self._admin_key,
        )
        self.refresh_all()
        self._report_admin('Öğrenci bilgileri güncellendi.')

    def toggle_selected_authority(self):
        user = self.store.find_by_id(self._selected_user_id())
        if not user:
            raise ValueError('Öğrenci bulunamadı.')
        self.store.set_authorized(user['Kart_UID'], not user['Yetki_Durumu'], self._admin_key)
        self.refresh_all()
        self._report_admin('Giriş yetkisi güncellendi.')

    def delete_selected_user(self):
        user = self.store.find_by_id(self._selected_user_id())
        if not user:
            raise ValueError('Öğrenci bulunamadı.')
        if (
            QMessageBox.question(
                self,
                'Öğrenciyi Sil',
                f"{user['AdSoyad']} ({user['OgrenciNo']}) kaydı ve biyometrik verisi kalıcı olarak silinsin mi?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.store.delete_user(user['Id'], self._admin_key)
        self._clear_user_form()
        self.refresh_all()
        self._report_admin('Öğrenci ve yüz verisi güvenle silindi.')

    def enroll_selected_face(self):
        if self._verifying or self._active_job is not None:
            raise ValueError('Aktif kamera işlemi sürüyor; lütfen bekleyin.')
        user = self.store.find_by_id(self._selected_user_id())
        if not user:
            raise ValueError('Öğrenci bulunamadı.')
        if not self.consent.isChecked():
            raise ValueError('Yüz kaydı için KVKK açık rıza onay kutusunu işaretleyin.')
        if user['Face_Encoding'] and not self.replace.isChecked():
            raise ValueError('Referans mevcut; güncellemek için değiştirme kutusunu işaretleyin.')
        self._active_job = {
            'operation': 'enroll',
            'uid': user['Kart_UID'],
            'replace': self.replace.isChecked(),
        }
        self.preview_timer.stop()
        started = self.worker.request_enroll(self.config['camera_index'], timeout_sec=6)
        if not started and self.worker._enabled:
            self._active_job = None
            self.preview_timer.start()
            raise ValueError('Kamera servisi hazır değil; birkaç saniye bekleyip tekrar deneyin.')
        self._report_admin('Yüz kaydı alınıyor… Kameraya düz ve iyi ışıkta bakın.')

    def _on_admin_preview_frame(self, data):
        if self.mode != 'admin' or not hasattr(self, 'admin_cam_preview'):
            return
        cnt = data.get('faceCount', 0)
        q = data.get('quality')
        col = '#16a34a' if (cnt == 1 and q and q.get('ok')) else '#dc2626' if cnt > 1 else '#1d63dc'
        pix = render_camera_pixmap(data.get('image'), self.admin_cam_preview.size(), box=data.get('box'), box_color=col)
        if pix:
            self.admin_cam_preview.setPixmap(pix)
        if cnt == 0:
            self.admin_cam_quality.setText('Kalite: Kamerada yüz bekleniyor')
        elif cnt > 1:
            self.admin_cam_quality.setText('Kalite: Birden fazla yüz var (yalnız 1 kişi olmalı)')
        elif q and q.get('ok'):
            self.admin_cam_quality.setText(f"Kalite: Uygun ✓ (ışık={q['brightness']}, keskinlik={q['sharpness']})")
        elif q:
            self.admin_cam_quality.setText(f"Kalite uyarısı: {q.get('reason')}")

    def _on_admin_enroll_finished(self, data):
        job = self._active_job
        self._active_job = None
        if self.worker._enabled:
            self.preview_timer.start()
        if not job or job.get('operation') != 'enroll':
            return
        if data.get('ok') is not True:
            msg = data.get('message') or ec.describe_code(ec.map_error_code(data.get('errorCode') or data.get('error')))
            self._report_admin(f'Yüz kaydı başarısız: {msg}', True)
            return
        try:
            self.store.enroll(
                job['uid'],
                data.get('encoding'),
                self._admin_key,
                replace=job['replace'],
                consent_version=KVKK_VERSION,
            )
            self.consent.setChecked(False)
            self.replace.setChecked(False)
            self.refresh_all()
            self._report_admin('Referans yüz kaydı KVKK açık rıza damgasıyla şifrelenerek kaydedildi.')
        except Exception as exc:
            self._report_admin(str(exc), True)

    def _on_admin_enroll_failed(self, code, message):
        self._active_job = None
        if self.worker._enabled:
            self.preview_timer.start()
        self._report_admin(f'Yüz kaydı hatası [{code}]: {message}', True)

    def delete_selected_face(self):
        user = self.store.find_by_id(self._selected_user_id())
        if not user:
            raise ValueError('Öğrenci bulunamadı.')
        if QMessageBox.question(self, 'Referansı Sil', 'Referans yüz verisi silinsin mi? Öğrenci ve kart korunur.') != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_face(user['Kart_UID'], self._admin_key)
        self.refresh_all()
        self._report_admin('Referans yüz kaydı güvenle silindi.')

    def _on_course_changed(self):
        cid = self.course_combo.currentData()
        self._editing_course_id = cid
        if cid is not None and hasattr(self, 'course_code'):
            for c in self.store.courses():
                if c['Id'] == cid:
                    self.course_code.setText(c['Code'])
                    self.course_name.setText(c['Name'])
                    self.course_teacher.setText(c['Teacher'])
                    break
        self._load_members()

    def _load_courses(self, selected=None):
        if not hasattr(self, 'course_combo'):
            return
        prev = selected if selected is not None else self.course_combo.currentData()
        self.course_combo.blockSignals(True)
        self.course_combo.clear()
        for c in self.store.courses():
            self.course_combo.addItem(f"{c['Code']} · {c['Name']} / {c['Teacher']}", c['Id'])
        idx = self.course_combo.findData(prev)
        if idx >= 0:
            self.course_combo.setCurrentIndex(idx)
        self.course_combo.blockSignals(False)
        self._on_course_changed()

    def _load_members(self):
        if not hasattr(self, 'member_list'):
            return
        self.member_list.clear()
        cid = self.course_combo.currentData()
        members = self.store.members(cid) if cid is not None else set()
        for u in self.store.users():
            item = QListWidgetItem(f"{u['OgrenciNo']} · {u['AdSoyad']}")
            item.setData(Qt.ItemDataRole.UserRole, u['Id'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if u['Id'] in members else Qt.CheckState.Unchecked)
            self.member_list.addItem(item)

    def add_course(self):
        cid = self.store.create_course(
            self.course_code.text(),
            self.course_name.text(),
            self.course_teacher.text(),
            self._admin_key,
        )
        self._load_courses(cid)
        self._report_admin('Ders oluşturuldu.')

    def update_selected_course(self):
        cid = self.course_combo.currentData()
        if cid is None:
            raise ValueError('Önce bir ders seçin.')
        self.store.update_course(
            cid,
            self.course_code.text(),
            self.course_name.text(),
            self.course_teacher.text(),
            self._admin_key,
        )
        self._load_courses(cid)
        self._report_admin('Ders bilgileri güncellendi.')

    def delete_selected_course(self):
        cid = self.course_combo.currentData()
        if cid is None:
            raise ValueError('Önce bir ders seçin.')
        if QMessageBox.question(self, 'Dersi Sil', 'Seçili ders kalıcı olarak silinsin mi?') != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_course(cid, self._admin_key)
        self._load_courses()
        self._report_admin('Ders silindi.')

    def save_course_members(self):
        cid = self.course_combo.currentData()
        if cid is None:
            raise ValueError('Önce bir ders oluşturun.')
        selected = [
            self.member_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.member_list.count())
            if self.member_list.item(i).checkState() == Qt.CheckState.Checked
        ]
        self.store.save_members(
            cid,
            selected,
            self._admin_key,
            sync_active_session=bool(hasattr(self, 'chk_sync_active_roster') and self.chk_sync_active_roster.isChecked()),
        )
        self.refresh_all()
        self._report_admin('Ders öğrenci listesi kaydedildi.')

    def import_users_csv_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Öğrenci Listesi İçe Aktar (CSV)', '', 'CSV dosyası (*.csv);;Tüm dosyalar (*.*)')
        if not path:
            return
        added, skipped, errors = self.store.import_users_csv(path, self._admin_key)
        self.refresh_all()
        summary = f'CSV içe aktarma tamamlandı: {added} eklendi, {skipped} zaten kayıtlıydı.'
        if errors:
            summary += f' ({len(errors)} satırda hata: {errors[0]})'
        self._report_admin(summary, error=(added == 0 and bool(errors)))

    def manual_mark_selected_attendance(self):
        sid = self.att_sessions.currentData()
        if sid is None:
            raise ValueError('Önce bir yoklama oturumu seçin.')
        row = self.att_table.currentRow()
        if row < 0:
            raise ValueError('Önce yoklama tablosundan bir öğrenci seçin.')
        no_item = self.att_table.item(row, 0)
        if no_item is None:
            raise ValueError('Önce yoklama tablosundan bir öğrenci seçin.')
        student_no = no_item.text()
        target_user_id = None
        target_name = student_no
        for r in self.store.attendance(sid):
            if r['OgrenciNo'] == student_no:
                target_user_id = r['UserId']
                target_name = r['AdSoyad']
                break
        if target_user_id is None:
            raise ValueError('Seçili öğrenci oturum listesinde bulunamadı.')
        reason, ok = QInputDialog.getText(
            self,
            'Manuel Yoklama İşaretle',
            f'{target_name} için gerekçe girin (ör. kart unutuldu / kamera sorunu):',
        )
        if not ok:
            return
        marked = self.store.mark_manual_attendance(sid, target_user_id, reason, self._admin_key)
        self.refresh_all()
        self._report_admin(
            f'{target_name} manuel olarak Katıldı ✓ işaretlendi.' if marked else f'{target_name} zaten işaretli.'
        )

    def export_course_summary_to_path(self, course_id, path):
        if not self._admin_key or not self.store.check_key(self._admin_key):
            raise ValueError('CSV dışa aktarma için yönetici oturumu gereklidir.')
        self.store.export_course_summary(course_id, path, self._admin_key)

    def export_course_summary_dialog(self):
        cid = self.course_combo.currentData()
        if cid is None:
            raise ValueError('Önce bir ders seçin.')
        path, _ = QFileDialog.getSaveFileName(self, 'Dönem Devam Özetini Dışa Aktar', f'donem-ozeti-{cid}.csv', 'CSV dosyası (*.csv)')
        if not path:
            return
        if not path.lower().endswith('.csv'):
            path += '.csv'
        self.export_course_summary_to_path(cid, path)
        self._report_admin('Dönem devam özeti CSV olarak dışa aktarıldı.')

    def open_attendance(self):
        cid = self.course_combo.currentData()
        if cid is None:
            raise ValueError('Önce bir ders seçin.')
        sid = self.store.open_session(cid, self.session_title.text(), self._admin_key)
        self.refresh_all()
        self.att_sessions.setCurrentIndex(self.att_sessions.findData(sid))
        self._report_admin('Yoklama oturumu açıldı.')

    def close_attendance(self):
        active = self.store.active_session()
        if not active:
            raise ValueError('Açık yoklama oturumu yok.')
        self.store.close_session(active['Id'], self._admin_key)
        self.refresh_all()
        self._report_admin('Yoklama oturumu kapatıldı.')

    def toggle_exit_phase(self):
        active = self.store.active_session()
        if not active:
            raise ValueError('Önce bir yoklama oturumu başlatın.')
        next_phase = 'entry' if active['Phase'] == 'exit' else 'exit'
        self.store.set_session_phase(active['Id'], next_phase, self._admin_key)
        self.refresh_all()
        self._report_admin(
            'Çıkış yoklaması açıldı; öğrenciler çıkarken kart + yüz okutmalıdır.'
            if next_phase == 'exit'
            else 'Oturum tekrar Giriş moduna alındı.'
        )

    def delete_selected_session(self):
        sid = self.att_sessions.currentData()
        if sid is None:
            raise ValueError('Önce bir oturum seçin.')
        if QMessageBox.question(self, 'Oturumu Sil', 'Seçili kapalı yoklama oturumu silinsin mi?') != QMessageBox.StandardButton.Yes:
            return
        self.store.delete_session(sid, self._admin_key)
        self.refresh_all()
        self._report_admin('Kapalı oturum silindi.')

    def export_attendance_to_path(self, session_id, path):
        if not self._admin_key or not self.store.check_key(self._admin_key):
            raise ValueError('CSV dışa aktarma için yönetici oturumu gereklidir.')
        self.store.export_attendance(session_id, path, self._admin_key)

    def export_attendance_dialog(self):
        sid = self.att_sessions.currentData()
        if sid is None:
            raise ValueError('Önce bir yoklama oturumu seçin.')
        path, _ = QFileDialog.getSaveFileName(self, 'Yoklamayı Dışa Aktar', f'yoklama-{sid}.csv', 'CSV dosyası (*.csv)')
        if not path:
            return
        if not path.lower().endswith('.csv'):
            path += '.csv'
        self.export_attendance_to_path(sid, path)
        self._report_admin('Yoklama listesi CSV olarak dışa aktarıldı.')

    def _refresh_sessions(self):
        if not hasattr(self, 'att_sessions'):
            return
        prev = self.att_sessions.currentData()
        self.att_sessions.blockSignals(True)
        self.att_sessions.clear()
        for entry in self.store.sessions():
            tag = ' [Açık]' if not entry['ClosedAt'] else ' [Kapalı]'
            self.att_sessions.addItem(f"{entry['Code']} · {entry['Title']}{tag}", entry['Id'])
        idx = self.att_sessions.findData(prev)
        if idx >= 0:
            self.att_sessions.setCurrentIndex(idx)
        self.att_sessions.blockSignals(False)
        self._refresh_attendance_table()

    def _refresh_attendance_table(self):
        if not hasattr(self, 'att_table'):
            return
        sid = self.att_sessions.currentData()
        sess = next((s for s in self.store.sessions() if s['Id'] == sid), None)
        exit_req = bool(sess['ExitRequired']) if (sess and 'ExitRequired' in sess.keys()) else False
        rows = self.store.attendance(sid) if sid is not None else []
        data = []
        colors = []
        pal = self._palette()
        for r in rows:
            in_str = datetime.fromisoformat(r['CheckedAt']).astimezone().strftime('%H:%M:%S') if r['CheckedAt'] else '—'
            out_str = datetime.fromisoformat(r['CheckedOutAt']).astimezone().strftime('%H:%M:%S') if r['CheckedOutAt'] else '—'
            dur_str = '—'
            if r['CheckedAt'] and r['CheckedOutAt']:
                mins = int(max(0.0, (
                    datetime.fromisoformat(r['CheckedOutAt']) - datetime.fromisoformat(r['CheckedAt'])
                ).total_seconds() / 60.0))
                dur_str = f'{mins} dk'
            if exit_req:
                if r['CheckedAt'] and r['CheckedOutAt']:
                    status_text, col = '✓ Katıldı (Tam)', pal['ok']
                elif r['CheckedAt']:
                    status_text, col = '⚠ Çıkış Yok', '#b45309'
                else:
                    status_text, col = 'Henüz doğrulanmadı', pal['muted']
            else:
                if r['CheckedAt']:
                    status_text, col = '✓ Katıldı', pal['ok']
                else:
                    status_text, col = 'Henüz doğrulanmadı', pal['muted']
            data.append((r['OgrenciNo'], r['AdSoyad'], status_text, in_str, out_str, dur_str))
            colors.append(col)
        fill(self.att_table, data)
        for i, col in enumerate(colors):
            self.att_table.item(i, 2).setForeground(QColor(col))
        if exit_req:
            full_cnt = sum(bool(r['CheckedAt'] and r['CheckedOutAt']) for r in rows)
            missing_out = sum(bool(r['CheckedAt'] and not r['CheckedOutAt']) for r in rows)
            self.att_summary.setText(
                f'Tam (Giriş+Çıkış): {full_cnt} / {len(rows)}  ·  Çıkış Yok: {missing_out}'
                if sid is not None
                else 'Henüz yoklama oturumu yok'
            )
        else:
            count = sum(bool(r['CheckedAt']) for r in rows)
            self.att_summary.setText(
                f'Katılan: {count} / {len(rows)}  ·  Beklenen: {len(rows) - count}'
                if sid is not None
                else 'Henüz yoklama oturumu yok'
            )
        if hasattr(self, 'btn_toggle_exit_phase'):
            active = self.store.active_session()
            if active and active['Phase'] == 'exit':
                self.btn_toggle_exit_phase.setText('Giriş Moduna Dön')
                self.btn_toggle_exit_phase.setEnabled(True)
            elif active:
                self.btn_toggle_exit_phase.setText('Çıkış Moduna Geç')
                self.btn_toggle_exit_phase.setEnabled(True)
            else:
                self.btn_toggle_exit_phase.setText('Çıkış Moduna Geç')
                self.btn_toggle_exit_phase.setEnabled(False)

    def _current_log_filters(self):
        return {
            'search': self.log_search.text() if hasattr(self, 'log_search') else '',
            'error_code': self.log_code.currentData() if hasattr(self, 'log_code') else 'ALL',
            'date_from': self.log_from.text() if hasattr(self, 'log_from') else '',
            'date_to': self.log_to.text() if hasattr(self, 'log_to') else '',
            'include_simulation': self.log_include_sim.isChecked() if hasattr(self, 'log_include_sim') else True,
        }

    def _apply_log_filter(self):
        self._log_page = 0
        self._refresh_history_table()

    def _prev_log_page(self):
        if self._log_page > 0:
            self._log_page -= 1
            self._refresh_history_table()

    def _next_log_page(self):
        total = self.store.logs_count(**self._current_log_filters())
        if (self._log_page + 1) * self._log_page_size < total:
            self._log_page += 1
            self._refresh_history_table()

    def _refresh_history_table(self):
        if not hasattr(self, 'history_table'):
            return
        filters = self._current_log_filters()
        total = self.store.logs_count(**filters)
        pages = max(1, math.ceil(total / self._log_page_size))
        self._log_page = min(self._log_page, pages - 1)
        rows = self.store.logs(limit=self._log_page_size, offset=self._log_page * self._log_page_size, **filters)
        values = []
        for r in rows:
            ts = datetime.fromisoformat(r['Giris_Zamani']).astimezone().strftime('%d.%m.%Y %H:%M:%S')
            dist = f"{r['Distance']:.3f}" if r['Distance'] is not None else '—'
            live = '—' if r['LivenessPassed'] is None else ('Geçti' if r['LivenessPassed'] else 'Başarısız')
            phys = 'Evet' if r['AccessGranted'] else 'Hayır'
            values.append((ts, r['AdSoyad'] or 'Bilinmeyen', r['Kart_UID'], r['ErrorCode'], dist, live, phys, r['Source'], r['Durum']))
        fill(self.history_table, values)
        self.log_page_label.setText(f'Sayfa {self._log_page + 1} / {pages} (Toplam {total} kayıt)')

    def export_logs_to_path(self, path):
        if not self._admin_key or not self.store.check_key(self._admin_key):
            raise ValueError('Denetim raporu dışa aktarma için yönetici oturumu gereklidir.')
        self.store.export_logs(path, self._admin_key, **self._current_log_filters())

    def export_logs_dialog(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Denetim Raporu Dışa Aktar', 'labgate-denetim.csv', 'CSV dosyası (*.csv)')
        if not path:
            return
        if not path.lower().endswith('.csv'):
            path += '.csv'
        self.export_logs_to_path(path)
        self._report_admin('Denetim raporu CSV olarak kaydedildi.')

    def _load_settings_widgets(self):
        if not hasattr(self, 'cfg_threshold'):
            return
        c = self.store.get_config()
        idx = self.cfg_theme.findData(c.get('theme', 'light'))
        if idx >= 0:
            self.cfg_theme.setCurrentIndex(idx)
        self.cfg_threshold.setValue(float(c['threshold']))
        self.cfg_timeout.setValue(int(c['timeout_sec']))
        self.cfg_liveness.setChecked(bool(c['liveness_enabled']))
        self.cfg_blink_ear.setValue(float(c['blink_ear_threshold']))
        self.cfg_max_attempts.setValue(int(c['max_failed_attempts']))
        self.cfg_lockout.setValue(int(c['lockout_seconds']))
        self.cfg_camera_idx.setValue(int(c['camera_index']))
        self.cfg_hw_access.setChecked(bool(c['hardware_access_enabled']))
        self.cfg_fullscreen.setChecked(bool(c['kiosk_fullscreen']))
        self.cfg_reset_sec.setValue(int(c['kiosk_reset_seconds']))
        self.cfg_min_stay.setValue(int(c.get('min_stay_minutes', 15)))
        self.cfg_idle_min.setValue(int(c['admin_idle_minutes']))
        self.cfg_retention_days.setValue(int(c['retention_days']))

    def save_settings(self):
        updates = {
            'theme': self.cfg_theme.currentData() or 'light',
            'threshold': round(self.cfg_threshold.value(), 2),
            'timeout_sec': int(self.cfg_timeout.value()),
            'liveness_enabled': bool(self.cfg_liveness.isChecked()),
            'blink_ear_threshold': round(self.cfg_blink_ear.value(), 2),
            'max_failed_attempts': int(self.cfg_max_attempts.value()),
            'lockout_seconds': int(self.cfg_lockout.value()),
            'camera_index': int(self.cfg_camera_idx.value()),
            'hardware_access_enabled': bool(self.cfg_hw_access.isChecked()),
            'kiosk_fullscreen': bool(self.cfg_fullscreen.isChecked()),
            'kiosk_reset_seconds': int(self.cfg_reset_sec.value()),
            'min_stay_minutes': int(self.cfg_min_stay.value()),
            'admin_idle_minutes': int(self.cfg_idle_min.value()),
            'retention_days': int(self.cfg_retention_days.value()),
        }
        self.config = self.store.update_config(updates, self._admin_key)
        self.attempts.configure(self.config['max_failed_attempts'], self.config['lockout_seconds'])
        self._apply_current_theme()
        self.refresh_all()
        self._report_admin('Sistem ayarları ve görünüm teması kaydedildi.')

    def purge_expired_biometrics_now(self):
        if not self._admin_key or not self.store.check_key(self._admin_key):
            raise ValueError('Yönetici oturumu gereklidir.')
        count = self.store.purge_expired_biometrics(self._admin_key)
        self.refresh_all()
        self._report_admin(f'{count} adet süresi dolmuş biyometrik kayıt güvenle imha edildi.')
        return count

    def change_admin_key(self):
        if self.key_new.text() != self.key_confirm.text():
            raise ValueError('Yeni anahtarlar birbiriyle eşleşmiyor.')
        self.store.change_key(self.key_current.text(), self.key_new.text())
        self._admin_key = self.key_new.text()
        self.key_current.clear()
        self.key_new.clear()
        self.key_confirm.clear()
        self._report_admin('Yönetim anahtarı güncellendi.')

    def _set_led_badge(self, state, detail=''):
        mapping = {
            'IDLE': ('ledIdle', '●  LED: BEKLEMEDE'),
            'BUSY': ('ledBusy', '◉  DOĞRULANIYOR…'),
            'ALLOW': ('ledGreen', detail or '✓  YEŞİL LED · GİRİŞ ONAYLANDI'),
            'DENY': ('ledRed', detail or '✕  KIRMIZI LED · ERİŞİM REDDEDİLDİ'),
        }
        obj_name, text = mapping.get(state, mapping['IDLE'])
        self.kiosk_led_badge.setObjectName(obj_name)
        self.kiosk_led_badge.setText(text)
        self.kiosk_led_badge.style().unpolish(self.kiosk_led_badge)
        self.kiosk_led_badge.style().polish(self.kiosk_led_badge)

    def _on_virtual_led(self, kind, _duration_ms):
        if kind == 'ALLOW':
            self._set_led_badge('ALLOW', '✓  SANAL YEŞİL LED · DOĞRULANDI (FİZİKSEL KAPI KAPALI)')
        elif kind == 'DENY':
            self._set_led_badge('DENY', '✕  SANAL KIRMIZI LED · ERİŞİM REDDEDİLDİ')
        elif kind == 'BUSY':
            self._set_led_badge('BUSY')
        else:
            self._set_led_badge('IDLE')

    def _on_hw_status(self, state, detail):
        self._hw_state = state
        self._hw_detail = detail
        obj = 'hwConnected' if state == 'connected' else 'hwVirtual' if state == 'unavailable' else 'hwDisconnected'
        self.kiosk_hw_badge.setObjectName(obj)
        self.kiosk_hw_badge.setText(detail)
        self.kiosk_hw_badge.style().unpolish(self.kiosk_hw_badge)
        self.kiosk_hw_badge.style().polish(self.kiosk_hw_badge)
        if hasattr(self, 'admin_hw_status'):
            self.admin_hw_status.setText(detail)

    def _on_hw_error(self, code):
        self._hw_detail = f'Donanım uyarısı: {code}'
        self.kiosk_hw_badge.setText(self._hw_detail)

    def _on_hw_pong(self, info):
        self._report_admin(f'ESP32 bağlantı yanıtı alındı: {info}')

    def _report_admin(self, text, error=False):
        if hasattr(self, 'admin_result'):
            pal = self._palette()
            self.admin_result.setText(text)
            self.admin_result.setStyleSheet('color:' + (pal['error'] if error else pal['info']) + ';')

    def _prompt_admin_login(self):
        value, ok = QInputDialog.getText(
            self,
            'Yönetici Girişi',
            'Yönetim anahtarını girin:',
            QLineEdit.EchoMode.Password,
        )
        if not ok:
            return
        if not self.enter_admin_mode(value):
            QMessageBox.warning(self, 'Yetkisiz Giriş', 'Yönetim anahtarı yanlış.')

    def enter_admin_mode(self, key=None):
        if not key or not self.store.check_key(key):
            return False
        self._admin_key = key
        self.mode = 'admin'
        self.root_stack.setCurrentIndex(1)
        self._reset_admin_idle_timer()
        if self.isFullScreen():
            self.showNormal()
        self.refresh_all()
        return True

    def enter_kiosk_mode(self):
        self._admin_key = None
        for attr in ('key_current', 'key_new', 'key_confirm'):
            if hasattr(self, attr):
                getattr(self, attr).clear()
        self.admin_idle_timer.stop()
        self.mode = 'kiosk'
        self.root_stack.setCurrentIndex(0)
        self.refresh_kiosk_banner()
        if self.config.get('kiosk_fullscreen') and self.isVisible() and os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
            self.showFullScreen()

    def set_virtual_bar_visible(self, visible):
        self._virtual_bar_enabled = bool(visible)
        self.kiosk_virtual_bar.setVisible(self._virtual_bar_enabled)

    def _tap_kiosk_virtual_uid(self):
        try:
            uid = self.virtual_hw.tap_card(self.kiosk_virtual_uid.text())
            self.kiosk_virtual_uid.clear()
            return uid
        except Exception as exc:
            self.kiosk_note.setText(str(exc))

    def refresh_kiosk_banner(self):
        self.config = self.store.get_config()
        self.attempts.configure(self.config['max_failed_attempts'], self.config['lockout_seconds'])
        active = self.store.active_session()
        if active:
            rows = self.store.attendance(active['Id'])
            if active['Phase'] == 'exit':
                out_cnt = sum(bool(r['CheckedOutAt']) for r in rows)
                text = f"Çıkış Yoklaması Açık: {active['Code']} · {out_cnt} / {len(rows)} Çıkış Yaptı"
                obj = 'kioskPillWarn'
            else:
                checked = sum(bool(r['CheckedAt']) for r in rows)
                text = f"Yoklama Açık: {active['Code']} · {checked} / {len(rows)} Katıldı"
                obj = 'kioskPill'
        else:
            text = '⚠ Aktif Yoklama Yok · Sadece Doğrulama Yapılır'
            obj = 'kioskPillWarn'
        self.kiosk_session_pill.setObjectName(obj)
        self.kiosk_session_pill.setText(text)
        self.kiosk_session_pill.style().unpolish(self.kiosk_session_pill)
        self.kiosk_session_pill.style().polish(self.kiosk_session_pill)
        if hasattr(self, 'admin_session_status'):
            self.admin_session_status.setObjectName(obj)
            self.admin_session_status.setText(text)
            self.admin_session_status.style().unpolish(self.admin_session_status)
            self.admin_session_status.style().polish(self.admin_session_status)

    def _refresh_users_table(self):
        if not hasattr(self, 'users_table'):
            return
        query = (self.user_search.text().strip().lower() if hasattr(self, 'user_search') else '')
        rows = []
        for u in self.store.users():
            if query and query not in f"{u['OgrenciNo']} {u['AdSoyad']} {u['Kart_UID']}".lower():
                continue
            until = '—'
            if u['RetentionUntil']:
                until = datetime.fromisoformat(u['RetentionUntil']).astimezone().strftime('%d.%m.%Y')
                if self.store.is_biometric_expired(u):
                    until += ' (Doldu)'
            rows.append((
                u['Id'],
                u['OgrenciNo'],
                u['AdSoyad'],
                u['Kart_UID'],
                'Var' if u['Yetki_Durumu'] else 'Yok',
                'Kayıtlı' if u['Face_Encoding'] else 'Yok',
                until,
            ))
        fill(self.users_table, rows)

    def refresh_all(self):
        self.refresh_kiosk_banner()
        users = self.store.users()
        expired = self.store.expired_biometrics()
        recent = self.store.logs(limit=10)
        if hasattr(self, 'admin_stats'):
            faces = sum(bool(x['Face_Encoding']) for x in users)
            self.admin_stats.setText(
                f'Kayıtlı öğrenci: {len(users)}   |   Referans yüz: {faces}   |   '
                f'Süresi dolan: {len(expired)}   |   Toplam log: {self.store.logs_count()}'
            )
        if hasattr(self, 'admin_banner'):
            if expired:
                self.admin_banner.setText(
                    f'⚠ KVKK Uyarısı: {len(expired)} öğrencinin biyometrik veri saklama süresi doldu. '
                    'Donanım ve Ayarlar → KVKK ve Anahtar sekmesinden imha edebilirsiniz.'
                )
                self.admin_banner.setVisible(True)
            else:
                self.admin_banner.setVisible(False)
        if hasattr(self, 'recent_table'):
            fill(
                self.recent_table,
                [
                    (
                        datetime.fromisoformat(x['Giris_Zamani']).astimezone().strftime('%d.%m.%Y %H:%M:%S'),
                        x['AdSoyad'] or 'Bilinmeyen',
                        x['Kart_UID'],
                        x['ErrorCode'],
                        x['Durum'],
                    )
                    for x in recent
                ],
            )
        self._refresh_users_table()
        if hasattr(self, 'kvkk_expired_label'):
            self.kvkk_expired_label.setText(f'Süresi dolan biyometrik kayıt: {len(expired)}')
        self._load_courses()
        self._refresh_sessions()
        self._refresh_history_table()
        self._load_settings_widgets()

    def _poll_preview(self):
        if self._verifying or self._active_job is not None or self.worker.is_busy():
            return
        self.worker.request_preview(self.config.get('camera_index', 0))

    def _send_hw_feedback(self, source, kind, duration_ms=3000):
        self._last_hw_commands.append((source, kind, duration_ms))
        if source == 'uart':
            self.serial_hw.send_command(kind, duration_ms)
            self._set_led_badge(kind)
        else:
            self.virtual_hw.set_led(kind, duration_ms)

    def handle_card_scan(self, raw_uid, source='uart'):
        if self._verifying or self._active_job is not None:
            # Ignore concurrent card taps while verify or enroll is already running.
            return
        if self.mode == 'admin' and source == 'uart':
            # On "Öğrenciler ve Yüz" with the form open, fill the Kart UID field directly.
            if (
                hasattr(self, 'admin_nav')
                and self.admin_nav.currentRow() == 1
                and hasattr(self, 'user_form_card')
                and not self.user_form_card.isHidden()
            ):
                try:
                    uid = normalize_uid(raw_uid)
                except ValueError:
                    return
                self.user_uid.setText(uid)
                self._report_admin(f'RFID kart okundu: {uid} — "Yeni Öğrenci Kaydet" veya "Seçiliyi Güncelle" butonuna basın.')
            # Never run verification or alter attendance behind Admin Panel screens.
            return
        try:
            uid = normalize_uid(raw_uid)
        except ValueError:
            return

        self.kiosk_reset_timer.stop()
        self.config = self.store.get_config()
        self.attempts.configure(self.config['max_failed_attempts'], self.config['lockout_seconds'])

        rem = self.attempts.remaining_lockout(uid)
        if rem > 0:
            msg = f'Kart geçici kilitli ({int(math.ceil(rem))} sn bekleyin).'
            self.store.log_event(uid, msg, ec.CODE_DENEME_LIMITI, is_simulation=False, source=source)
            self._show_kiosk_outcome(False, 'Erişim Reddedildi', '—', msg, source, ec.CODE_DENEME_LIMITI)
            return

        user = self.store.find(uid)
        if not user:
            msg = ec.describe_code(ec.CODE_KART_KAYITLI_DEGIL)
            self.store.log_event(uid, msg, ec.CODE_KART_KAYITLI_DEGIL, is_simulation=False, source=source)
            self._show_kiosk_outcome(False, 'Kart Kayıtlı Değil', 'Bilinmeyen Kart', msg, source, ec.CODE_KART_KAYITLI_DEGIL)
            return

        student_text = f"{user['AdSoyad']} ({user['OgrenciNo']})"
        if not user['Yetki_Durumu']:
            msg = ec.describe_code(ec.CODE_YETKI_YOK)
            self.store.log_event(uid, msg, ec.CODE_YETKI_YOK, is_simulation=False, source=source)
            self._show_kiosk_outcome(False, 'Giriş Yetkisi Yok', student_text, msg, source, ec.CODE_YETKI_YOK)
            return

        if not user['Face_Encoding']:
            msg = ec.describe_code(ec.CODE_KAYITLI_VERI_YOK)
            self.store.log_event(uid, msg, ec.CODE_KAYITLI_VERI_YOK, is_simulation=False, source=source)
            self._show_kiosk_outcome(False, 'Yüz Kaydı Yok', student_text, msg, source, ec.CODE_KAYITLI_VERI_YOK)
            return

        if self.store.is_biometric_expired(user):
            msg = 'Biyometrik veri saklama süresi doldu; yöneticiye başvurun.'
            self.store.log_event(uid, msg, ec.CODE_KAYITLI_VERI_YOK, is_simulation=False, source=source)
            self._show_kiosk_outcome(False, 'Kayıt Süresi Doldu', student_text, msg, source, ec.CODE_KAYITLI_VERI_YOK)
            return

        try:
            reference = self.store.reference(uid)
        except Exception:
            msg = 'Referans yüz verisi çözülemedi; erişim reddedildi.'
            self.store.log_event(uid, msg, ec.CODE_SISTEM_HATASI, is_simulation=False, source=source)
            self._show_kiosk_outcome(False, 'Sistem Hatası', student_text, msg, source, ec.CODE_SISTEM_HATASI)
            return

        active = self.store.active_session()
        self._verifying = True
        self._active_job = {
            'operation': 'verify',
            'uid': uid,
            'source': source,
            'student_text': student_text,
            'session_id': active['Id'] if active else None,
            'tolerance': float(self.config['threshold']),
            'liveness': bool(self.config['liveness_enabled']),
            'reference_digest': hashlib.sha256(user['Face_Encoding']).hexdigest(),
        }
        self._send_hw_feedback(source, 'BUSY')
        pal = self._palette()
        self.kiosk_icon.setText('◉')
        self.kiosk_icon.setStyleSheet(f"color:{pal['info']};")
        self.kiosk_decision.setText('Doğrulanıyor…')
        self.kiosk_decision.setStyleSheet(f"color:{pal['info']};")
        self.kiosk_student_label.setText(student_text)
        prompt = 'Lütfen kameraya bakıp bir kez göz kırpın…' if self.config['liveness_enabled'] else 'Lütfen kameraya düz bakın…'
        self.kiosk_note.setText(prompt)

        self.preview_timer.stop()
        started = self.worker.request_verify(
            camera_index=self.config['camera_index'],
            encoding=reference,
            tolerance=self.config['threshold'],
            timeout_sec=self.config['timeout_sec'],
            liveness=self.config['liveness_enabled'],
            blink_ear=self.config['blink_ear_threshold'],
        )
        if not started and self.worker._enabled:
            self._fail_active_verify(ec.CODE_KAMERA_HATASI, 'Kamera servisi hazır değil; lütfen tekrar deneyin.')

    def on_worker_progress(self, data):
        img = data.get('image')
        box = data.get('box')
        if img:
            self._update_camera_display(img, box, '#1d63dc')
        msg = data.get('message')
        if msg and self._verifying:
            self.kiosk_note.setText(msg)

    def _update_camera_display(self, b64_image, box=None, color='#4aa3ff'):
        self._kiosk_last_image = b64_image
        self._kiosk_last_box = box
        pix = render_camera_pixmap(b64_image, self.kiosk_preview.size(), box=box, box_color=color)
        if pix:
            self.kiosk_preview.setPixmap(pix)

    def on_worker_command_finished(self, cmd, data):
        if cmd == 'preview':
            if data.get('ok') and data.get('image') and not self._verifying:
                cnt = data.get('faceCount', 0)
                box_col = '#2fb873' if cnt == 1 else '#e85a71' if cnt > 1 else '#4aa3ff'
                self._update_camera_display(data['image'], data.get('box'), box_col)
                if hasattr(self, '_on_admin_preview_frame'):
                    self._on_admin_preview_frame(data)
            return

        if cmd == 'enroll':
            if hasattr(self, '_on_admin_enroll_finished'):
                self._on_admin_enroll_finished(data)
            return

        if cmd == 'verify':
            self._complete_verify(data)

    def on_worker_command_failed(self, cmd, error_code, message):
        if cmd == 'preview':
            return
        if cmd == 'enroll':
            if hasattr(self, '_on_admin_enroll_failed'):
                self._on_admin_enroll_failed(error_code, message)
            return
        if cmd == 'verify':
            self._fail_active_verify(error_code, message)

    def _complete_verify(self, data):
        job = self._active_job
        self._verifying = False
        self._active_job = None
        if self.worker._enabled:
            self.preview_timer.start()
        if not job:
            return
        if data.get('image'):
            self._update_camera_display(data['image'], data.get('box'), '#2fb873' if data.get('match') else '#e85a71')

        if data.get('ok') is not True:
            code = ec.map_error_code(data.get('errorCode') or data.get('error'))
            msg = data.get('message') or ec.describe_code(code)
            self._record_verify_rejection(job, code, msg, liveness_passed=data.get('livenessPassed'))
            return

        distance = data.get('distance')
        match = data.get('match')
        tol = job['tolerance']
        if (
            type(distance) not in (int, float)
            or not math.isfinite(distance)
            or distance < 0
            or type(match) is not bool
            or match != (distance <= tol)
        ):
            self._record_verify_rejection(job, ec.CODE_SISTEM_HATASI, 'Geçersiz eşleşme sonucu (fail-closed).')
            return

        verified, note, code, granted = self.store.finalize_verification(
            job['uid'],
            match,
            job['session_id'],
            job['reference_digest'],
            distance=float(distance),
            threshold=tol,
            liveness_passed=data.get('livenessPassed'),
            source=job['source'],
            grant_physical_access=bool(self.config.get('hardware_access_enabled', True)),
        )
        if verified:
            self.attempts.record_success(job['uid'])
            title = '✓ Giriş Onaylandı' if granted else '✓ Yüz Doğrulandı'
            self._show_kiosk_outcome(
                True, title, job['student_text'], note, job['source'], code,
                send_allow=(granted or job['source'] == 'virtual_uart'),
            )
        else:
            locked, rem = self.attempts.record_failure(job['uid'])
            extra = f' (Kart {int(math.ceil(rem))} sn kilitlendi)' if locked else ''
            self._show_kiosk_outcome(False, '✕ Doğrulama Reddedildi', job['student_text'], note + extra, job['source'], code)
        self.refresh_all()

    def _fail_active_verify(self, error_code, message):
        job = self._active_job
        self._verifying = False
        self._active_job = None
        if self.worker._enabled:
            self.preview_timer.start()
        if not job:
            return
        self._record_verify_rejection(job, ec.map_error_code(error_code), message)

    def _record_verify_rejection(self, job, code, message, liveness_passed=None):
        # Only actual mismatch / multi-face attempts trigger card lockout; blink glare must not block the queue.
        if code in (ec.CODE_ESLESMEDI, ec.CODE_COKLU_YUZ):
            locked, rem = self.attempts.record_failure(job['uid'])
            if locked:
                message = f'{message} (Kart {int(math.ceil(rem))} sn kilitlendi)'
        self.store.log_event(
            job['uid'],
            message,
            code,
            threshold=job['tolerance'],
            liveness_passed=liveness_passed,
            is_simulation=False,
            access_granted=False,
            source=job['source'],
        )
        self._show_kiosk_outcome(False, '✕ Erişim Reddedildi', job['student_text'], message, job['source'], code)
        self.refresh_all()

    def _play_feedback_tone(self, ok):
        if os.environ.get('QT_QPA_PLATFORM') == 'offscreen' or winsound is None:
            return
        freq, dur = (1320, 140) if ok else (420, 260)
        threading.Thread(target=lambda: self._safe_beep(freq, dur), daemon=True).start()

    @staticmethod
    def _safe_beep(freq, dur):
        try:
            winsound.Beep(freq, dur)
        except Exception:
            pass

    def _show_kiosk_outcome(self, ok, title, student_text, note, source, code, send_allow=False):
        pal = self._palette()
        col = pal['ok'] if ok else pal['error']
        self.kiosk_icon.setText('✓' if ok else '✕')
        self.kiosk_icon.setStyleSheet(f'color:{col};')
        self.kiosk_decision.setText(title)
        self.kiosk_decision.setStyleSheet(f'color:{col};')
        self.kiosk_student_label.setText(student_text)
        self.kiosk_note.setText(f'{note} [{code}]')
        self._play_feedback_tone(ok)
        if ok and send_allow:
            self._send_hw_feedback(source, 'ALLOW', 3000)
        elif ok:
            self._set_led_badge('IDLE')
        else:
            self._send_hw_feedback(source, 'DENY', 3000)

        reset_sec = max(2, int(self.config.get('kiosk_reset_seconds', 2)))
        self.kiosk_reset_timer.start(reset_sec * 1000)

    def clear_kiosk_result(self):
        if self._verifying:
            return
        pal = self._palette()
        self._kiosk_last_image = None
        self._kiosk_last_box = None
        self.kiosk_preview.clear()
        self.kiosk_preview.setText('◎\n\nKart bekleniyor…')
        self.kiosk_icon.setText('◎')
        self.kiosk_icon.setStyleSheet(f"color:{pal['info']};")
        self.kiosk_decision.setText('Kart Bekleniyor')
        self.kiosk_decision.setStyleSheet(f"color:{pal['idle']};")
        self.kiosk_student_label.setText('—')
        self.kiosk_note.setText('RFID öğrenci kartınızı okuyucuya yaklaştırın.')
        self._set_led_badge('IDLE')

    def closeEvent(self, event):
        if self._verifying:
            QMessageBox.information(self, 'İşlem Sürüyor', 'Aktif kamera doğrulaması bitmeden pencere kapatılamaz.')
            event.ignore()
            return
        if self.mode == 'kiosk' and not self._allow_close:
            value, ok = QInputDialog.getText(
                self,
                'Kiosk Çıkış Koruması',
                'Kiosk uygulamasını kapatmak için yönetim anahtarını girin:',
                QLineEdit.EchoMode.Password,
            )
            if not ok or not self.store.check_key(value):
                event.ignore()
                return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.preview_timer.stop()
        self.kiosk_reset_timer.stop()
        self.admin_idle_timer.stop()
        self.worker.shutdown()
        if self.serial_hw.isRunning():
            self.serial_hw.stop()
        self.store.close()
        event.accept()


def main():
    app = QApplication(sys.argv)
    apply_theme(app, ROOT, theme='light')
    folder = ROOT / 'app_data'
    folder.mkdir(exist_ok=True)
    lock = QLockFile(str(folder / 'desktop.lock'))
    if not lock.tryLock(0):
        QMessageBox.information(None, 'LabGate', 'Uygulama zaten açık.')
        return 0
    store = Store(folder / 'desktop.db')
    apply_theme(app, ROOT, theme=store.get_config().get('theme', 'light'))
    if not store.has_key():
        while True:
            key, ok = QInputDialog.getText(
                None,
                'İlk Kurulum',
                'Yönetim anahtarı belirleyin (en az 11 karakter):',
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                store.close()
                return 0
            confirm, ok = QInputDialog.getText(
                None,
                'Anahtarı Doğrula',
                'Aynı anahtarı tekrar girin:',
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                store.close()
                return 0
            try:
                if key != confirm:
                    raise ValueError('Anahtarlar aynı değil.')
                store.set_initial_key(key)
                break
            except ValueError as exc:
                QMessageBox.warning(None, 'Anahtar', str(exc))
    window = Window(store)
    if store.get_config().get('kiosk_fullscreen'):
        window.showFullScreen()
    else:
        window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())

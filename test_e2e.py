import csv
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import tempfile
import unittest

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from PyQt6.QtWidgets import QApplication

from app import Window
import error_codes as ec
from storage import Store


class KioskE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / 'desktop.db'
        self.store = Store(self.db_path)
        self.key = '16000000001'
        self.store.set_initial_key(self.key)
        self.store.save_user('16000000001', 'Ali Yılmaz', 'A1B2C3D4', True, self.key)
        self.store.save_user('16000000002', 'Ayşe Kaya', '11223344', True, self.key)
        self.store.enroll('A1B2C3D4', [0.0] * 128, self.key)
        self.store.enroll('11223344', [0.2] * 128, self.key)
        self.u1 = self.store.find('A1B2C3D4')
        self.u2 = self.store.find('11223344')
        self.cid = self.store.create_course('BM301', 'Tasarım Uygulama', 'Dr. Coşar', self.key)
        self.store.save_members(self.cid, [self.u1['Id'], self.u2['Id']], self.key)
        self.win = Window(self.store, auto_start_worker=False, auto_start_serial=False)

    def tearDown(self):
        self.win._allow_close = True
        self.win.close()
        self.win.deleteLater()
        QApplication.processEvents()
        self.tmp.cleanup()

    def test_kiosk_default_lock_and_admin_auth(self):
        self.assertEqual(self.win.mode, 'kiosk')
        self.assertEqual(self.win.root_stack.currentIndex(), 0)
        self.assertFalse(self.win.enter_admin_mode('yanlis-anahtar'))
        self.assertEqual(self.win.mode, 'kiosk')

        self.assertTrue(self.win.enter_admin_mode(self.key))
        self.assertEqual(self.win.mode, 'admin')
        self.assertEqual(self.win.root_stack.currentIndex(), 1)
        self.assertEqual(self.win.admin_nav.count(), 4)
        self.assertEqual(self.win.admin_nav.currentRow(), 0)
        self.assertEqual(self.win.admin_nav.item(0).text(), 'Yoklama')

        sid = self.store.open_session(self.cid, 'Hafta 1', self.key)
        self.win.enter_kiosk_mode()
        self.assertEqual(self.win.mode, 'kiosk')
        self.assertIsNone(self.win._admin_key)

        csv_path = Path(self.tmp.name) / 'blocked.csv'
        with self.assertRaises(ValueError):
            self.win.export_attendance_to_path(sid, csv_path)
        self.assertFalse(csv_path.exists())

    def test_virtual_uart_verify_marks_attendance_and_auto_clears(self):
        sid = self.store.open_session(self.cid, 'Hafta 2', self.key)
        self.win.refresh_all()
        self.win.virtual_hw.tap_card('A1B2C3D4')
        self.assertTrue(self.win._verifying)

        self.win.on_worker_command_finished('verify', {
            'ok': True, 'match': True, 'distance': 0.32,
            'errorCode': ec.CODE_ESLESTI, 'livenessPassed': True,
        })
        self.assertFalse(self.win._verifying)
        marked = [r for r in self.store.attendance(sid) if r['CheckedAt']]
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]['OgrenciNo'], '16000000001')

        last = self.store.logs()[0]
        self.assertEqual(last['IsSimulation'], 0)
        self.assertEqual(last['AccessGranted'], 0)
        self.assertEqual(last['ErrorCode'], ec.CODE_ESLESTI)
        self.assertEqual(self.win.virtual_hw.last_led, 'ALLOW')
        self.assertIn('Ali Yılmaz', self.win.kiosk_student_label.text())

        self.win.clear_kiosk_result()
        self.assertEqual(self.win.kiosk_student_label.text(), '—')
        self.assertEqual(self.win.kiosk_decision.text(), 'Kart Bekleniyor')

    def test_physical_uart_grants_access_and_sends_allow(self):
        self.win.handle_card_scan('A1B2C3D4', source='uart')
        self.win.on_worker_command_finished('verify', {
            'ok': True, 'match': True, 'distance': 0.28,
            'errorCode': ec.CODE_ESLESTI, 'livenessPassed': True,
        })
        last = self.store.logs()[0]
        self.assertEqual(last['IsSimulation'], 0)
        self.assertEqual(last['AccessGranted'], 1)
        self.assertIn(('uart', 'ALLOW', 3000), self.win._last_hw_commands)

    def test_concurrent_card_scan_ignored_while_verifying(self):
        sid = self.store.open_session(self.cid, 'Hafta 3', self.key)
        self.win.handle_card_scan('A1B2C3D4', source='uart')
        self.assertEqual(self.win._active_job['uid'], 'A1B2C3D4')

        # Second student taps while first verification is still running
        self.win.handle_card_scan('11223344', source='uart')
        self.assertEqual(self.win._active_job['uid'], 'A1B2C3D4')

        self.win.on_worker_command_finished('verify', {
            'ok': True, 'match': True, 'distance': 0.25,
            'errorCode': ec.CODE_ESLESTI, 'livenessPassed': True,
        })
        marked_nos = [r['OgrenciNo'] for r in self.store.attendance(sid) if r['CheckedAt']]
        self.assertEqual(marked_nos, ['16000000001'])

    def test_repeated_failures_trigger_deneme_limiti(self):
        for _ in range(3):
            self.win.handle_card_scan('A1B2C3D4', source='uart')
            self.win.on_worker_command_finished('verify', {
                'ok': True, 'match': False, 'distance': 0.72,
                'errorCode': ec.CODE_ESLESMEDI, 'livenessPassed': True,
            })
        # 4th attempt should immediately lock out without invoking camera worker
        self.win.handle_card_scan('A1B2C3D4', source='uart')
        self.assertFalse(self.win._verifying)
        self.assertEqual(self.store.logs()[0]['ErrorCode'], ec.CODE_DENEME_LIMITI)
        self.assertEqual(self.win._last_hw_commands[-1][:2], ('uart', 'DENY'))

    def test_worker_crash_and_corrupt_result_fail_closed(self):
        sid = self.store.open_session(self.cid, 'Hafta 4', self.key)
        # Corrupt NaN distance
        self.win.handle_card_scan('A1B2C3D4', source='uart')
        self.win.on_worker_command_finished('verify', {
            'ok': True, 'match': True, 'distance': math.nan,
            'errorCode': ec.CODE_ESLESTI,
        })
        self.assertEqual(self.store.logs()[0]['ErrorCode'], ec.CODE_SISTEM_HATASI)
        self.assertEqual(sum(bool(r['CheckedAt']) for r in self.store.attendance(sid)), 0)

        # Worker crash mid-verify
        self.win.handle_card_scan('11223344', source='uart')
        self.win.on_worker_command_failed('verify', ec.CODE_KAMERA_HATASI, 'Kamera koptu')
        self.assertFalse(self.win._verifying)
        self.assertEqual(self.store.logs()[0]['ErrorCode'], ec.CODE_KAMERA_HATASI)
        self.assertEqual(sum(bool(r['CheckedAt']) for r in self.store.attendance(sid)), 0)

    def test_simulation_never_marks_attendance_and_keyed_csv_exports(self):
        self.assertTrue(self.win.enter_admin_mode(self.key))
        sid = self.store.open_session(self.cid, 'Hafta 5', self.key)
        self.win.refresh_all()

        # Run simulator from Hardware & Test admin tab
        self.win.sim_uid.setText('A1B2C3D4')
        self.win.sim_mock.setChecked(True)
        self.win.run_simulation()
        self.assertEqual(sum(bool(r['CheckedAt']) for r in self.store.attendance(sid)), 0)
        self.assertEqual(self.store.logs()[0]['IsSimulation'], 1)

        # Export attendance & audit logs while authenticated as admin
        att_csv = Path(self.tmp.name) / 'yoklama.csv'
        log_csv = Path(self.tmp.name) / 'denetim.csv'
        self.win.export_attendance_to_path(sid, att_csv)
        self.win.export_logs_to_path(log_csv)
        self.assertTrue(att_csv.read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assertTrue(log_csv.read_bytes().startswith(b'\xef\xbb\xbf'))
        with log_csv.open(encoding='utf-8-sig', newline='') as fh:
            rows = list(csv.reader(fh, delimiter=';'))
        self.assertGreaterEqual(len(rows), 2)

    def test_admin_crud_settings_and_kvkk_purge_ui(self):
        self.assertTrue(self.win.enter_admin_mode(self.key))

        # Update config via Settings tab controls including theme switch light -> dark
        self.assertEqual(self.store.get_config()['theme'], 'light')
        self.win.cfg_threshold.setValue(0.45)
        self.win.cfg_liveness.setChecked(False)
        self.win.cfg_theme.setCurrentIndex(self.win.cfg_theme.findData('dark'))
        self.win.save_settings()
        self.assertAlmostEqual(self.store.get_config()['threshold'], 0.45)
        self.assertFalse(self.store.get_config()['liveness_enabled'])
        self.assertEqual(self.store.get_config()['theme'], 'dark')

        # Expire student 1 face and purge via UI helper
        past = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        with self.store.db:
            self.store.db.execute("UPDATE Users SET RetentionUntil=? WHERE Kart_UID='A1B2C3D4'", (past,))
        self.win.refresh_all()
        self.assertIn('1', self.win.kvkk_expired_label.text())
        purged = self.win.purge_expired_biometrics_now()
        self.assertEqual(purged, 1)
        self.assertIsNone(self.store.find('A1B2C3D4')['Face_Encoding'])

    def test_worker_client_queues_verify_behind_inflight_preview(self):
        from unittest.mock import Mock
        from app import FaceWorkerClient

        client = FaceWorkerClient(enabled=True)
        fake_proc = Mock()
        client._proc = fake_proc
        client.ready = True

        # Start an in-flight preview request
        self.assertTrue(client.request_preview(0))
        self.assertTrue(client.is_busy())

        # High-priority verify arrives while preview is in flight -> MUST queue instead of returning False!
        self.assertTrue(client.request_verify(0, [0.0] * 128, 0.5, 15, True, 0.22))
        self.assertEqual(fake_proc.write.call_count, 1)

        # Complete preview -> queued verify must dispatch immediately!
        fake_proc.readAllStandardOutput.return_value = b'{"id":1,"ok":true,"image":""}\n'
        client._on_stdout()
        self.assertEqual(fake_proc.write.call_count, 2)
        sent_verify = fake_proc.write.call_args_list[1][0][0].decode('utf-8')
        self.assertIn('"cmd": "verify"', sent_verify)

    def test_worker_client_rejects_nan_restarts_and_stops_on_fatal(self):
        from unittest.mock import Mock
        from app import FaceWorkerClient
        from PyQt6.QtCore import QSize
        from ui_styles import render_camera_pixmap

        # Corrupt base64 must return None safely (never raise binascii.Error)
        self.assertIsNone(render_camera_pixmap('!!!not-valid-base64!!!', QSize(200, 200)))

        # NaN in worker JSON must trigger command_failed AND kill/restart worker
        client = FaceWorkerClient(enabled=True)
        fake_proc = Mock()
        client._proc = fake_proc
        client.ready = True
        failures = []
        client.command_failed.connect(lambda cmd, code, msg: failures.append((cmd, code, msg)))
        self.assertTrue(client.request_verify(0, [0.0] * 128, 0.5, 15, False, 0.22))
        fake_proc.readAllStandardOutput.return_value = b'{"id":1,"ok":true,"match":true,"distance":NaN}\n'
        client._on_stdout()
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0][1], ec.CODE_KAMERA_HATASI)
        fake_proc.kill.assert_called_once()

        # Fatal dependency error must permanently disable respawn loop
        client2 = FaceWorkerClient(enabled=True)
        fake_proc2 = Mock()
        client2._proc = fake_proc2
        fake_proc2.readAllStandardOutput.return_value = b'{"event":"fatal","error":"dependencies_missing"}\n'
        client2._on_stdout()
        self.assertTrue(client2._permanent_fatal)

    def test_card_scan_blocked_during_admin_mode_and_enrollment(self):
        self.assertTrue(self.win.enter_admin_mode(self.key))
        # Unsaved setting edit in Admin Panel
        self.win.cfg_threshold.setValue(0.41)
        before_logs = self.store.logs_count()

        # Physical UART tap while in Admin mode must be ignored (no verify, no unsaved form wipe!)
        self.win.handle_card_scan('A1B2C3D4', source='uart')
        self.assertFalse(self.win._verifying)
        self.assertAlmostEqual(self.win.cfg_threshold.value(), 0.41, places=2)
        self.assertEqual(self.store.logs_count(), before_logs)

        # Active enrollment job must NOT be overwritten by any card tap
        self.win._active_job = {'operation': 'enroll', 'uid': 'A1B2C3D4', 'replace': True}
        self.win.handle_card_scan('11223344', source='virtual_uart')
        self.assertEqual(self.win._active_job['operation'], 'enroll')
        self.assertEqual(self.win._active_job['uid'], 'A1B2C3D4')
        self.win._active_job = None

        # On "Öğrenciler ve Yüz" tab with the form open, physical UART tap fills Kart UID without logging
        self.win.admin_nav.setCurrentRow(1)
        self.win.user_form_card.setVisible(True)
        self.win.user_uid.clear()
        self.win.handle_card_scan('30:46:cc:53', source='uart')
        self.assertEqual(self.win.user_uid.text(), '3046CC53')
        self.assertFalse(self.win._verifying)
        self.assertEqual(self.store.logs_count(), before_logs)

    def test_liveness_failure_does_not_lock_card(self):
        for _ in range(4):
            self.win.handle_card_scan('A1B2C3D4', source='uart')
            self.win.on_worker_command_failed('verify', ec.CODE_CANLILIK_BASARISIZ, 'Göz kırpma algılanamadı.')
        # 5th attempt must still start verification instead of DENEME_LIMITI lockout
        self.win.handle_card_scan('A1B2C3D4', source='uart')
        self.assertTrue(self.win._verifying)
        # Complete/reset so tearDown closes cleanly without modal QMessageBox
        self.win.on_worker_command_failed('verify', ec.CODE_ZAMAN_ASIMI, 'Zaman aşımı')
        self.assertFalse(self.win._verifying)

    def test_sync_roster_manual_attendance_csv_import_and_summary(self):
        # Add 3rd student via CSV import
        csv_in = Path(self.tmp.name) / 'students.csv'
        csv_in.write_text('OgrenciNo;AdSoyad;Kart_UID;Yetki\n16000000003;Mehmet Demir;55667788;1\n16000000001;Duplicate;A1B2C3D4;1\n', encoding='utf-8-sig')
        added, skipped, errors = self.store.import_users_csv(csv_in, self.key)
        self.assertEqual((added, skipped, errors), (1, 1, []))
        u3 = self.store.find('55667788')

        # Open session with u1 & u2, then add u3 with sync_active_session=True
        sid = self.store.open_session(self.cid, 'Hafta 6', self.key)
        self.store.save_members(self.cid, [self.u1['Id'], self.u2['Id'], u3['Id']], self.key, sync_active_session=True)
        roster_nos = {r['OgrenciNo'] for r in self.store.attendance(sid)}
        self.assertIn('16000000003', roster_nos)

        # Manual justified attendance mark for u3
        self.assertTrue(self.store.mark_manual_attendance(sid, u3['Id'], 'Kartını unuttu', self.key))
        self.assertFalse(self.store.mark_manual_attendance(sid, u3['Id'], 'Tekrar', self.key))
        self.assertEqual(self.store.logs()[0]['Source'], 'manual')

        # Semester attendance summary CSV
        summary_csv = Path(self.tmp.name) / 'summary.csv'
        self.store.export_course_summary(self.cid, summary_csv, self.key)
        total, rows = self.store.course_attendance_summary(self.cid)
        self.assertEqual(total, 1)
        by_no = {r['OgrenciNo']: r for r in rows}
        self.assertEqual(by_no['16000000003']['Percent'], 100.0)
        self.assertEqual(by_no['16000000001']['Percent'], 0.0)
        self.assertTrue(summary_csv.read_bytes().startswith(b'\xef\xbb\xbf'))

        # Verify kiosk banner reflects open session counter and warning when closed
        self.win.refresh_kiosk_banner()
        self.assertIn('1 / 3 Katıldı', self.win.kiosk_session_pill.text())
        self.store.close_session(sid, self.key)
        self.win.refresh_kiosk_banner()
        self.assertIn('Aktif Yoklama Yok', self.win.kiosk_session_pill.text())
        self.assertEqual(self.win.kiosk_session_pill.objectName(), 'kioskPillWarn')


if __name__ == '__main__':
    unittest.main()

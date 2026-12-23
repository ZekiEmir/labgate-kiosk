import csv
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

import error_codes as ec
from storage import Store


class AttendanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'desktop.db'
        self.s = Store(self.path)
        self.key = '16000000001'
        self.s.set_initial_key(self.key)
        self.s.save_user('16000000001', 'Demo Öğrenci', 'A1B2C3D4', True, self.key)
        self.s.save_user('16000000002', 'Diğer Öğrenci', '11223344', True, self.key)
        self.user = self.s.find('A1B2C3D4')
        self.other = self.s.find('11223344')
        with self.s.db:
            self.s.db.execute('UPDATE Users SET Face_Encoding=?', (b'test-reference-only',))
        self.digest = hashlib.sha256(b'test-reference-only').hexdigest()
        self.cid = self.s.create_course('BM301', 'Tasarım Uygulama', 'Demo Hoca', self.key)
        self.s.save_members(self.cid, [self.user['Id']], self.key)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def open(self):
        return self.s.open_session(self.cid, '25.10.2026 / Ders', self.key)

    def marked(self, sid):
        return sum(bool(r['CheckedAt']) for r in self.s.attendance(sid))

    def verify(self, sid, matched=True, uid='A1B2C3D4', digest=None, source='virtual_uart', grant=False):
        return self.s.finalize_verification(
            uid, matched, sid, digest or self.digest,
            distance=0.30 if matched else 0.72, threshold=0.50,
            liveness_passed=True, source=source, grant_physical_access=grant,
        )

    def test_only_authenticated_teacher_opens(self):
        with self.assertRaises(ValueError):
            self.s.open_session(self.cid, 'Ders', 'wrong')
        self.assertIsNone(self.s.active_session())

    def test_no_empty_roster(self):
        self.s.save_members(self.cid, [], self.key)
        with self.assertRaises(ValueError):
            self.open()

    def test_duplicate_course_and_single_active(self):
        with self.assertRaises(ValueError):
            self.s.create_course('BM301', 'Duplicate', 'Teacher', self.key)
        self.open()
        with self.assertRaises(ValueError):
            self.open()

    def test_match_marks_once_and_not_simulation(self):
        sid = self.open()
        ok, note, code, granted = self.verify(sid)
        self.assertTrue(ok)
        self.assertEqual(code, ec.CODE_ESLESTI)
        self.assertFalse(granted)
        self.assertIn('Katıldı', note)
        self.assertEqual(self.marked(sid), 1)
        self.assertEqual(self.s.logs()[0]['IsSimulation'], 0)

        first = self.s.attendance(sid)[0]['CheckedAt']
        ok, note, code, _ = self.verify(sid)
        self.assertTrue(ok)
        self.assertIn('zaten', note)
        self.assertEqual(self.marked(sid), 1)
        self.assertEqual(self.s.attendance(sid)[0]['CheckedAt'], first)

    def test_simulation_never_marks(self):
        sid = self.open()
        self.s.log('A1B2C3D4', 'SİMÜLASYON: başarılı')
        self.assertEqual(self.marked(sid), 0)

    def test_mismatch_never_marks(self):
        sid = self.open()
        ok, _, code, granted = self.verify(sid, False)
        self.assertFalse(ok)
        self.assertEqual(code, ec.CODE_ESLESMEDI)
        self.assertFalse(granted)
        self.assertEqual(self.marked(sid), 0)

    def test_no_session(self):
        ok, note, code, _ = self.verify(None)
        self.assertTrue(ok)
        self.assertEqual(code, ec.CODE_ESLESTI)
        self.assertIn('Aktif yoklama yok', note)
        self.assertEqual(self.s.db.execute('SELECT COUNT(*) FROM Attendance').fetchone()[0], 0)

    def test_student_not_on_course(self):
        sid = self.open()
        ok, note, code, _ = self.verify(sid, uid='11223344')
        self.assertTrue(ok)
        self.assertEqual(code, ec.CODE_ESLESTI)
        self.assertIn('listesinde yok', note)
        self.assertEqual(self.marked(sid), 0)

    def test_closed_session_during_capture(self):
        sid = self.open()
        self.s.close_session(sid, self.key)
        ok, note, _, _ = self.verify(sid)
        self.assertTrue(ok)
        self.assertIn('kapandı', note)
        self.assertEqual(self.marked(sid), 0)

    def test_session_switch_during_capture(self):
        old = self.open()
        self.s.close_session(old, self.key)
        new = self.open()
        self.verify(old)
        self.assertEqual(self.marked(old), 0)
        self.assertEqual(self.marked(new), 0)

    def test_roster_snapshot(self):
        sid = self.open()
        self.s.save_members(self.cid, [self.other['Id']], self.key)
        self.assertEqual(self.s.attendance(sid)[0]['UserId'], self.user['Id'])

    def test_revoked_authority(self):
        sid = self.open()
        self.s.set_authorized('A1B2C3D4', False, self.key)
        ok, _, code, granted = self.verify(sid)
        self.assertFalse(ok)
        self.assertEqual(code, ec.CODE_YETKI_YOK)
        self.assertFalse(granted)
        self.assertEqual(self.marked(sid), 0)

    def test_reference_changed_during_capture(self):
        sid = self.open()
        with self.s.db:
            self.s.db.execute('UPDATE Users SET Face_Encoding=?', (b'new-test-reference',))
        ok, _, code, _ = self.verify(sid)
        self.assertFalse(ok)
        self.assertEqual(code, ec.CODE_SISTEM_HATASI)
        self.assertEqual(self.marked(sid), 0)

    def test_unknown_user(self):
        sid = self.open()
        ok, _, code, _ = self.verify(sid, uid='DEADBEEF')
        self.assertFalse(ok)
        self.assertEqual(code, ec.CODE_KART_KAYITLI_DEGIL)
        self.assertEqual(self.marked(sid), 0)

    def test_log_and_attendance_atomic(self):
        sid = self.open()
        self.s.db.executescript(
            "CREATE TRIGGER FailAttendance BEFORE INSERT ON Attendance BEGIN SELECT RAISE(ABORT,'test disk failure'); END;"
        )
        before = len(self.s.logs())
        with self.assertRaises(sqlite3.IntegrityError):
            self.verify(sid)
        self.assertEqual(len(self.s.logs()), before)
        self.assertEqual(self.marked(sid), 0)

    def test_csv_status_key_required_and_injection(self):
        cid = self.s.create_course('=FORMULA', '@Unsafe course', '+Teacher', self.key)
        self.s.save_members(cid, [self.user['Id'], self.other['Id']], self.key)
        sid = self.s.open_session(cid, '-Unsafe title', self.key)
        self.verify(sid)
        path = Path(self.tmp.name) / 'attendance.csv'
        with self.assertRaises(ValueError):
            self.s.export_attendance(sid, path, 'wrong')
        self.s.export_attendance(sid, path, self.key)
        self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))
        with path.open(encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f, delimiter=';'))
        self.assertEqual(len(rows), 3)
        self.assertEqual({r[6] for r in rows[1:]}, {'Katıldı', 'Henüz doğrulanmadı'})
        self.assertTrue(all(r[0].startswith("'=") and r[1].startswith("'@") and r[2].startswith("'+") for r in rows[1:]))

    def test_reopen_preserves_attendance(self):
        sid = self.open()
        self.verify(sid)
        self.s.close()
        self.s = Store(self.path)
        self.assertEqual(self.marked(sid), 1)
        self.assertTrue(self.s.check_key(self.key))

    def test_existing_desktop_database_migrates_with_backup(self):
        old_path = Path(self.tmp.name) / 'old-desktop.db'
        with sqlite3.connect(old_path) as legacy:
            legacy.executescript(
                'CREATE TABLE Users(Id INTEGER PRIMARY KEY,OgrenciNo TEXT NOT NULL UNIQUE,AdSoyad TEXT NOT NULL,Kart_UID TEXT NOT NULL UNIQUE,Face_Encoding BLOB,Yetki_Durumu INTEGER NOT NULL);'
                'CREATE TABLE Settings(Key TEXT PRIMARY KEY,Value TEXT NOT NULL);'
            )
            legacy.execute(
                'INSERT INTO Users VALUES(1,?,?,?,?,?)',
                ('16000000001', 'Eski Öğrenci', 'A1B2C3D4', b'preserved-encrypted-data', 1),
            )
            legacy.execute(
                'INSERT INTO Settings VALUES(?,?)',
                ('admin', self.s.db.execute("SELECT Value FROM Settings WHERE Key='admin'").fetchone()[0]),
            )
        legacy.close()
        upgraded = Store(old_path)
        try:
            self.assertTrue(upgraded.check_key(self.key))
            self.assertEqual(upgraded.find('A1B2C3D4')['Face_Encoding'], b'preserved-encrypted-data')
            self.assertEqual(upgraded.courses(), [])
            self.assertEqual(len(list(Path(self.tmp.name).glob('before-v2-*.db'))), 1)
        finally:
            upgraded.close()

    def test_physical_access_zero_for_virtual_and_one_for_uart(self):
        sid = self.open()
        self.verify(sid, source='virtual_uart', grant=True)
        self.assertEqual(self.s.logs()[0]['AccessGranted'], 0)
        ok, _, _, granted = self.verify(sid, source='uart', grant=True)
        self.assertTrue(ok)
        self.assertTrue(granted)
        self.assertEqual(self.s.logs()[0]['AccessGranted'], 1)

    def test_entry_exit_phase_min_stay_and_summary(self):
        sid = self.open()
        # Add existing second student (self.other) to the active session
        self.s.save_members(self.cid, [self.user['Id'], self.other['Id']], self.key, sync_active_session=True)

        # Student 1 checks in during 'entry' phase
        self.verify(sid, matched=True, uid='A1B2C3D4')
        self.s.set_session_phase(sid, 'exit', self.key)

        # Student 2 tries to exit without entering -> rejected note, no exit timestamp
        _, note_no_in, _, _ = self.verify(sid, matched=True, uid='11223344')
        self.assertIn('Giriş kaydı yok', note_no_in)

        # Student 1 tries to exit immediately (0 min < 15 min default) -> blocked
        _, note_early, _, _ = self.verify(sid, matched=True, uid='A1B2C3D4')
        self.assertIn('Minimum kalma süresi (15 dk)', note_early)

        # Backdate Student 1 CheckedAt by 16 minutes -> exit succeeds!
        from datetime import datetime, timedelta, timezone
        past = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
        with self.s.db:
            self.s.db.execute('UPDATE Attendance SET CheckedAt=? WHERE SessionId=? AND UserId=?', (past, sid, self.user['Id']))

        _, note_ok, _, _ = self.verify(sid, matched=True, uid='A1B2C3D4')
        self.assertIn('Katıldı (Tam)', note_ok)

        # Second exit scan -> already checked out
        _, note_dup, _, _ = self.verify(sid, matched=True, uid='A1B2C3D4')
        self.assertIn('Çıkış zaten işaretli', note_dup)

        # Summary & CSV export include ExitRequired semantics
        total, summary = self.s.course_attendance_summary(self.cid)
        self.assertEqual(total, 1)
        by_no = {r['OgrenciNo']: r for r in summary}
        self.assertEqual(by_no['16000000001']['AttendedCount'], 1)
        self.assertEqual(by_no['16000000001']['IncompleteCount'], 0)
        self.assertEqual(by_no['16000000002']['AttendedCount'], 0)

        csv_path = Path(self.tmp.name) / 'entry_exit.csv'
        self.s.export_attendance(sid, csv_path, self.key)
        content = csv_path.read_text(encoding='utf-8-sig')
        self.assertIn('Katıldı (Tam)', content)
        self.assertIn('Çıkış (yerel saat)', content)
        self.assertIn('Süre (dk)', content)


if __name__ == '__main__':
    unittest.main()

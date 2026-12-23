import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import error_codes as ec
from storage import Store, normalize_uid, valid_vector


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'desktop.db'
        self.store = Store(self.path)
        self.key = '16000000001'
        self.store.set_initial_key(self.key)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def add(self, uid='A1B2C3D4', number='16000000001', name='Test Öğrenci'):
        self.store.save_user(number, name, uid, True, self.key)

    def test_key_and_change_key(self):
        self.assertTrue(self.store.check_key(self.key))
        self.assertFalse(self.store.check_key('wrong'))
        with self.assertRaises(ValueError):
            self.store.set_initial_key('replacement123')
        stored = self.store.db.execute("SELECT Value FROM Settings WHERE Key='admin'").fetchone()[0]
        self.assertNotIn(self.key, stored)

        with self.assertRaises(ValueError):
            self.store.change_key('wrong', 'newsecretkey99')
        with self.assertRaises(ValueError):
            self.store.change_key(self.key, 'short')
        self.store.change_key(self.key, 'yeniYonetimAnahtari99')
        self.assertFalse(self.store.check_key(self.key))
        self.assertTrue(self.store.check_key('yeniYonetimAnahtari99'))

    def test_uid(self):
        self.assertEqual(normalize_uid('a1:b2:c3:d4'), 'A1B2C3D4')
        for value in ['ZZZZ', '1234', 'A1B2C3D4\n']:
            with self.assertRaises(ValueError):
                normalize_uid(value)

    def test_registration_and_user_crud(self):
        self.add()
        user = self.store.find('A1B2C3D4')
        self.assertEqual(user['AdSoyad'], 'Test Öğrenci')

        # Update RFID card UID (lost card replacement) & name
        self.store.update_user(user['Id'], '16000000001', 'Güncel Öğrenci', '11223344', False, self.key)
        self.assertIsNone(self.store.find('A1B2C3D4'))
        updated = self.store.find('11223344')
        self.assertEqual(updated['AdSoyad'], 'Güncel Öğrenci')
        self.assertEqual(updated['Yetki_Durumu'], 0)

        # Put student in course & session, then delete user: session snapshot must survive!
        cid = self.store.create_course('BM101', 'Programlama', 'Dr. Hoca', self.key)
        self.store.save_members(cid, [user['Id']], self.key)
        sid = self.store.open_session(cid, 'Hafta 1', self.key)
        self.store.close_session(sid, self.key)
        self.store.delete_user(user['Id'], self.key)
        self.assertIsNone(self.store.find('11223344'))
        self.assertEqual(self.store.members(cid), set())
        self.assertEqual(len(self.store.attendance(sid)), 1)

    def test_invalid_registration(self):
        for number in ['123', 'abc00000001']:
            with self.assertRaises(ValueError):
                self.store.save_user(number, 'Test', 'A1B2C3D4', True, self.key)

    def test_unauthorized_registration(self):
        with self.assertRaises(ValueError):
            self.store.save_user('16000000001', 'Test', 'A1B2C3D4', True, 'wrong')
        self.assertEqual(len(self.store.users()), 0)

    def test_unique_number_and_uid(self):
        self.add()
        with self.assertRaises(ValueError):
            self.add(number='16000000002')
        with self.assertRaises(ValueError):
            self.add(uid='11223344')

    def test_unknown_simulation_log(self):
        self.store.log('DEADBEEF', 'Kart kayıtlı değil')
        log = self.store.logs()[0]
        self.assertIsNone(log['UserId'])
        self.assertEqual(log['AccessGranted'], 0)
        self.assertEqual(log['IsSimulation'], 1)
        self.assertEqual(log['ErrorCode'], ec.CODE_SIMULASYON)
        self.assertEqual(log['Source'], 'simulator')

    def test_hardware_constraint_and_access_granted_policy(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute(
                "INSERT INTO AccessLogs(Kart_UID,Giris_Zamani,Durum,AccessGranted) VALUES('DEADBEEF','now','test',2)"
            )
        self.add()
        with self.store.db:
            self.store.db.execute("UPDATE Users SET Face_Encoding=? WHERE Kart_UID='A1B2C3D4'", (b'ref-blob',))
        digest = hashlib.sha256(b'ref-blob').hexdigest()

        # Physical UART + grant_physical_access=True -> AccessGranted=1, IsSimulation=0
        ok, note, code, granted = self.store.finalize_verification(
            'A1B2C3D4', True, None, digest,
            distance=0.31, threshold=0.5, liveness_passed=True,
            source='uart', grant_physical_access=True,
        )
        self.assertTrue(ok)
        self.assertEqual(code, ec.CODE_ESLESTI)
        self.assertTrue(granted)
        last = self.store.logs()[0]
        self.assertEqual(last['IsSimulation'], 0)
        self.assertEqual(last['AccessGranted'], 1)
        self.assertEqual(last['ErrorCode'], ec.CODE_ESLESTI)
        self.assertAlmostEqual(last['Distance'], 0.31, places=4)
        self.assertAlmostEqual(last['Threshold'], 0.5, places=4)
        self.assertEqual(last['LivenessPassed'], 1)
        self.assertEqual(last['Source'], 'uart')

        # Virtual UART & manual must NEVER set AccessGranted=1 even if grant_physical_access=True
        for src in ('virtual_uart', 'manual'):
            ok, _, code, granted = self.store.finalize_verification(
                'A1B2C3D4', True, None, digest,
                distance=0.33, threshold=0.5, liveness_passed=True,
                source=src, grant_physical_access=True,
            )
            self.assertTrue(ok)
            self.assertEqual(code, ec.CODE_ESLESTI)
            self.assertFalse(granted)
            row = self.store.logs()[0]
            self.assertEqual(row['IsSimulation'], 0)
            self.assertEqual(row['AccessGranted'], 0)
            self.assertEqual(row['Source'], src)

    def test_authority(self):
        self.add()
        self.store.set_authorized('A1B2C3D4', False, self.key)
        self.assertEqual(self.store.find('A1B2C3D4')['Yetki_Durumu'], 0)
        with self.assertRaises(ValueError):
            self.store.set_authorized('A1B2C3D4', True, 'wrong')

    def test_invalid_vector(self):
        self.add()
        for values in [[0] * 127, [math.nan] * 128, [math.inf] * 128, [True] * 128]:
            self.assertFalse(valid_vector(values))
            with self.assertRaises(ValueError):
                self.store.enroll('A1B2C3D4', values, self.key)

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_encryption_replace_delete_and_consent(self):
        self.add()
        vector = [0.0] * 128
        self.store.enroll('A1B2C3D4', vector, self.key, consent_version='KVKK-v1')
        user = self.store.find('A1B2C3D4')
        self.assertEqual(self.store.reference('A1B2C3D4'), vector)
        self.assertNotEqual(user['Face_Encoding'], json.dumps(vector).encode())
        self.assertIsNotNone(user['ConsentAt'])
        self.assertEqual(user['ConsentVersion'], 'KVKK-v1')
        self.assertIsNotNone(user['EnrolledAt'])
        self.assertIsNotNone(user['RetentionUntil'])
        with self.assertRaises(ValueError):
            self.store.enroll('A1B2C3D4', vector, self.key)
        with self.assertRaises(ValueError):
            self.store.delete_face('A1B2C3D4', 'wrong')
        self.store.enroll('A1B2C3D4', [0.1] * 128, self.key, replace=True)
        self.assertEqual(self.store.reference('A1B2C3D4'), [0.1] * 128)
        self.store.delete_face('A1B2C3D4', self.key)
        cleared = self.store.find('A1B2C3D4')
        self.assertIsNone(cleared['Face_Encoding'])
        self.assertIsNone(cleared['RetentionUntil'])

    def test_kvkk_retention_expiry_blocks_verification_and_purge(self):
        self.add()
        past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        with self.store.db:
            self.store.db.execute(
                "UPDATE Users SET Face_Encoding=?, EnrolledAt=?, RetentionUntil=? WHERE Kart_UID='A1B2C3D4'",
                (b'expired-blob', past, past),
            )
        user = self.store.find('A1B2C3D4')
        self.assertTrue(self.store.is_biometric_expired(user))
        self.assertEqual(len(self.store.expired_biometrics()), 1)

        cid = self.store.create_course('BM202', 'Güvenlik', 'Dr. Hoca', self.key)
        self.store.save_members(cid, [user['Id']], self.key)
        sid = self.store.open_session(cid, 'Ders 1', self.key)
        digest = hashlib.sha256(b'expired-blob').hexdigest()
        ok, note, code, granted = self.store.finalize_verification(
            'A1B2C3D4', True, sid, digest, source='uart', grant_physical_access=True
        )
        self.assertFalse(ok)
        self.assertEqual(code, ec.CODE_KAYITLI_VERI_YOK)
        self.assertFalse(granted)
        self.assertIn('saklama süresi', note.lower())
        self.assertEqual(sum(bool(r['CheckedAt']) for r in self.store.attendance(sid)), 0)

        with self.assertRaises(ValueError):
            self.store.purge_expired_biometrics('wrong')
        purged = self.store.purge_expired_biometrics(self.key)
        self.assertEqual(purged, 1)
        self.assertIsNone(self.store.find('A1B2C3D4')['Face_Encoding'])
        self.assertEqual(len(self.store.expired_biometrics()), 0)

    def test_course_and_session_crud(self):
        self.add()
        uid = self.store.find('A1B2C3D4')['Id']
        cid = self.store.create_course('BM301', 'Tasarım', 'Dr. A', self.key)
        self.store.update_course(cid, 'BM302', 'Tasarım II', 'Dr. B', self.key)
        course = self.store.courses()[0]
        self.assertEqual(course['Code'], 'BM302')
        self.assertEqual(course['Teacher'], 'Dr. B')

        self.store.save_members(cid, [uid], self.key)
        sid = self.store.open_session(cid, 'Oturum 1', self.key)
        with self.assertRaises(ValueError):
            self.store.delete_course(cid, self.key)
        with self.assertRaises(ValueError):
            self.store.delete_session(sid, self.key)  # still open

        self.store.close_session(sid, self.key)
        self.store.delete_session(sid, self.key)
        self.assertEqual(self.store.sessions(), [])
        self.store.delete_course(cid, self.key)
        self.assertEqual(self.store.courses(), [])

    def test_config_defaults_and_validation(self):
        cfg = self.store.get_config()
        self.assertAlmostEqual(cfg['threshold'], 0.50)
        self.assertEqual(cfg['timeout_sec'], 15)
        self.assertTrue(cfg['liveness_enabled'])
        self.assertEqual(cfg['max_failed_attempts'], 3)
        self.assertEqual(cfg['lockout_seconds'], 60)
        self.assertEqual(cfg['kiosk_reset_seconds'], 2)
        self.assertEqual(cfg['retention_days'], 180)
        self.assertTrue(cfg['hardware_access_enabled'])
        self.assertEqual(cfg['theme'], 'light')

        updated = self.store.update_config({'threshold': 0.45, 'liveness_enabled': False, 'uart_port': 'COM5', 'theme': 'dark'}, self.key)
        self.assertAlmostEqual(updated['threshold'], 0.45)
        self.assertFalse(updated['liveness_enabled'])
        self.assertEqual(updated['uart_port'], 'COM5')
        self.assertEqual(updated['theme'], 'dark')

        with self.assertRaises(ValueError):
            self.store.update_config({'theme': 'neon'}, self.key)

        with self.assertRaises(ValueError):
            self.store.update_config({'threshold': 0.9}, self.key)
        with self.assertRaises(ValueError):
            self.store.update_config({'threshold': 0.4}, 'wrong')

    def test_filtered_logs_and_keyed_exports(self):
        self.add()
        self.store.log('A1B2C3D4', 'SİMÜLASYON: başarılı')
        self.store.log_event('A1B2C3D4', 'Çoklu yüz', ec.CODE_COKLU_YUZ, is_simulation=False, source='uart')
        self.store.log_event('DEADBEEF', 'Bilinmeyen', ec.CODE_KART_KAYITLI_DEGIL, is_simulation=False, source='uart')

        real_only = self.store.logs(include_simulation=False)
        self.assertEqual(len(real_only), 2)
        multi_only = self.store.logs(error_code=ec.CODE_COKLU_YUZ)
        self.assertEqual(len(multi_only), 1)
        by_search = self.store.logs(search='DEADBEEF')
        self.assertEqual(len(by_search), 1)
        self.assertEqual(self.store.logs_count(include_simulation=False), 2)

        csv_path = Path(self.temp.name) / 'logs.csv'
        with self.assertRaises(ValueError):
            self.store.export_logs(csv_path, 'wrong')
        self.store.export_logs(csv_path, self.key, include_simulation=False)
        self.assertTrue(csv_path.read_bytes().startswith(b'\xef\xbb\xbf'))
        with csv_path.open(encoding='utf-8-sig', newline='') as fh:
            rows = list(csv.reader(fh, delimiter=';'))
        self.assertEqual(len(rows), 3)  # header + 2 real logs

    def test_v2_migration_idempotent_with_backup(self):
        legacy_path = Path(self.temp.name) / 'v0-desktop.db'
        admin_hash = self.store.db.execute("SELECT Value FROM Settings WHERE Key='admin'").fetchone()[0]
        with sqlite3.connect(legacy_path) as con:
            con.executescript('''
            CREATE TABLE Users(Id INTEGER PRIMARY KEY,OgrenciNo TEXT NOT NULL UNIQUE,AdSoyad TEXT NOT NULL,Kart_UID TEXT NOT NULL UNIQUE,Face_Encoding BLOB,Yetki_Durumu INTEGER NOT NULL);
            CREATE TABLE AccessLogs(LogId INTEGER PRIMARY KEY,UserId INTEGER REFERENCES Users(Id),Kart_UID TEXT NOT NULL,Giris_Zamani TEXT NOT NULL,Durum TEXT NOT NULL,IsSimulation INTEGER NOT NULL DEFAULT 1,AccessGranted INTEGER NOT NULL DEFAULT 0 CHECK(AccessGranted=0));
            CREATE TABLE Settings(Key TEXT PRIMARY KEY,Value TEXT NOT NULL);
            CREATE TABLE Courses(Id INTEGER PRIMARY KEY,Code TEXT NOT NULL UNIQUE,Name TEXT NOT NULL,Teacher TEXT NOT NULL);
            CREATE TABLE CourseMembers(CourseId INTEGER REFERENCES Courses(Id),UserId INTEGER REFERENCES Users(Id),PRIMARY KEY(CourseId,UserId));
            CREATE TABLE Sessions(Id INTEGER PRIMARY KEY,CourseId INTEGER NOT NULL REFERENCES Courses(Id),Title TEXT NOT NULL,OpenedAt TEXT NOT NULL,ClosedAt TEXT);
            CREATE TABLE SessionRoster(SessionId INTEGER REFERENCES Sessions(Id),UserId INTEGER REFERENCES Users(Id),OgrenciNo TEXT NOT NULL,AdSoyad TEXT NOT NULL,PRIMARY KEY(SessionId,UserId));
            CREATE TABLE Attendance(SessionId INTEGER,UserId INTEGER,CheckedAt TEXT NOT NULL,LogId INTEGER NOT NULL REFERENCES AccessLogs(LogId),PRIMARY KEY(SessionId,UserId),FOREIGN KEY(SessionId,UserId) REFERENCES SessionRoster(SessionId,UserId));
            ''')
            con.execute('INSERT INTO Settings VALUES(?,?)', ('admin', admin_hash))
            con.execute('INSERT INTO Users VALUES(1,?,?,?,?,?)', ('16000000001', 'Eski Öğrenci', 'A1B2C3D4', b'preserved-blob', 1))
            con.execute('INSERT INTO AccessLogs(UserId,Kart_UID,Giris_Zamani,Durum) VALUES(1,?,?,?)', ('A1B2C3D4', '2026-10-25T10:00:00+00:00', 'KAMERA TESTİ: yüz eşleşti'))
        con.close()

        upgraded = Store(legacy_path)
        try:
            self.assertEqual(upgraded.db.execute('PRAGMA user_version').fetchone()[0], 3)
            self.assertTrue(upgraded.check_key(self.key))
            user = upgraded.find('A1B2C3D4')
            self.assertEqual(user['Face_Encoding'], b'preserved-blob')
            self.assertEqual(user['ConsentVersion'], 'LEGACY-PRE-V2')
            self.assertIsNotNone(user['RetentionUntil'])
            self.assertEqual(len(upgraded.logs()), 1)
            backups = list(Path(self.temp.name).glob('before-v2-*.db'))
            self.assertEqual(len(backups), 1)
        finally:
            upgraded.close()

        # Re-open second time: idempotent, no second backup!
        reopened = Store(legacy_path)
        try:
            self.assertEqual(reopened.db.execute('PRAGMA user_version').fetchone()[0], 3)
            self.assertEqual(len(list(Path(self.temp.name).glob('before-v2-*.db'))), 1)
            # AccessGranted=1 now allowed by schema
            reopened.log_event('A1B2C3D4', 'Onaylandı', ec.CODE_ESLESTI, is_simulation=False, access_granted=True, source='uart')
            self.assertEqual(reopened.logs()[0]['AccessGranted'], 1)
        finally:
            reopened.close()


if __name__ == '__main__':
    unittest.main()

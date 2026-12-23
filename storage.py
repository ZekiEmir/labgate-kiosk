import csv
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import sqlite3

import error_codes as ec

SCHEMA_VERSION = 3

DEFAULT_CONFIG = {
    'threshold': 0.50,
    'timeout_sec': 15,
    'liveness_enabled': True,
    'blink_ear_threshold': 0.22,
    'max_failed_attempts': 3,
    'lockout_seconds': 60,
    'camera_index': 0,
    'uart_port': 'AUTO',
    'uart_baud': 115200,
    'hardware_access_enabled': True,
    'kiosk_reset_seconds': 2,
    'min_stay_minutes': 15,
    'retention_days': 180,
    'kiosk_fullscreen': True,
    'admin_idle_minutes': 10,
    'theme': 'light',
}


def normalize_uid(value):
    if not isinstance(value, str) or len(value) > 60 or not re.fullmatch(r'[0-9a-fA-F :\-]+', value):
        raise ValueError('Kart UID hex karakterlerden oluşmalı.')
    uid = re.sub(r'[ :\-]', '', value).upper()
    if len(uid) not in (8, 14, 20):
        raise ValueError('UID 8, 14 veya 20 hex karakter olmalı.')
    return uid


def valid_vector(v):
    return (
        isinstance(v, list)
        and len(v) == 128
        and all(type(x) in (int, float) and math.isfinite(x) and abs(x) <= 10 for x in v)
    )


def _safe_csv(value):
    text = '' if value is None else str(value)
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


def _validate_config_entry(name, value):
    if name == 'threshold':
        if type(value) not in (int, float) or not math.isfinite(value) or not (0.25 <= float(value) <= 0.60):
            raise ValueError('Eşik değeri 0.25 ile 0.60 arasında olmalı.')
        return round(float(value), 4)
    if name == 'timeout_sec':
        if type(value) is not int or not (5 <= value <= 30):
            raise ValueError('Zaman aşımı 5 ile 30 saniye arasında olmalı.')
        return value
    if name == 'liveness_enabled':
        if type(value) is not bool:
            raise ValueError('Canlılık ayarı geçersiz.')
        return value
    if name == 'blink_ear_threshold':
        if type(value) not in (int, float) or not math.isfinite(value) or not (0.15 <= float(value) <= 0.30):
            raise ValueError('EAR eşiği 0.15 ile 0.30 arasında olmalı.')
        return round(float(value), 4)
    if name == 'max_failed_attempts':
        if type(value) is not int or not (1 <= value <= 10):
            raise ValueError('Maksimum başarısız deneme 1 ile 10 arasında olmalı.')
        return value
    if name == 'lockout_seconds':
        if type(value) is not int or not (10 <= value <= 600):
            raise ValueError('Kilit süresi 10 ile 600 saniye arasında olmalı.')
        return value
    if name == 'camera_index':
        if type(value) is not int or not (0 <= value <= 10):
            raise ValueError('Kamera indeksi 0 ile 10 arasında olmalı.')
        return value
    if name == 'uart_port':
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 32:
            raise ValueError('Seri port adı geçersiz.')
        return value.strip()
    if name == 'uart_baud':
        if type(value) is not int or value not in (9600, 19200, 38400, 57600, 115200, 230400):
            raise ValueError('Desteklenmeyen baud hızı.')
        return value
    if name == 'hardware_access_enabled':
        if type(value) is not bool:
            raise ValueError('Donanım erişim ayarı geçersiz.')
        return value
    if name == 'kiosk_reset_seconds':
        if type(value) is not int or not (2 <= value <= 30):
            raise ValueError('Kiosk temizleme süresi 2 ile 30 saniye arasında olmalı.')
        return value
    if name == 'min_stay_minutes':
        if type(value) is not int or not (0 <= value <= 180):
            raise ValueError('Minimum kalma süresi 0 ile 180 dakika arasında olmalı.')
        return value
    if name == 'retention_days':
        if type(value) is not int or not (1 <= value <= 730):
            raise ValueError('Saklama süresi 1 ile 730 gün arasında olmalı.')
        return value
    if name == 'kiosk_fullscreen':
        if type(value) is not bool:
            raise ValueError('Tam ekran ayarı geçersiz.')
        return value
    if name == 'admin_idle_minutes':
        if type(value) is not int or not (1 <= value <= 60):
            raise ValueError('Yönetici hareketsizlik süresi 1 ile 60 dakika arasında olmalı.')
        return value
    if name == 'theme':
        if value not in ('light', 'dark'):
            raise ValueError('Tema yalnızca "light" veya "dark" olabilir.')
        return value
    raise ValueError(f'Bilinmeyen ayar anahtarı: {name}')


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_byte))]


def crypt(data, decrypt=False):
    if os.name != 'nt':
        raise RuntimeError('Yüz şifrelemesi Windows gerektirir.')
    buf = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    dst = Blob()
    api = ctypes.WinDLL('crypt32', use_last_error=True)
    method = api.CryptUnprotectData if decrypt else api.CryptProtectData
    method.argtypes = [
        ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob),
    ]
    method.restype = wintypes.BOOL
    if not method(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise OSError('Yüz verisi şifrelenemedi/çözülemedi. Aynı Windows hesabını kullanın.')
    kernel = ctypes.WinDLL('kernel32')
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        kernel.LocalFree(ctypes.cast(dst.data, ctypes.c_void_p))


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA secure_delete = ON')
        self.db.execute('PRAGMA foreign_keys = ON')
        self._init_and_migrate()

    def _init_and_migrate(self):
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if version >= SCHEMA_VERSION and 'Users' in tables:
            return

        if not tables:
            self._create_v2_schema()
            self.db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
            self.db.commit()
            return

        if version == 2 and 'Sessions' in tables and 'Attendance' in tables:
            backup = self.path.with_name('before-v3-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.db')
            target = sqlite3.connect(backup)
            try:
                self.db.backup(target)
            finally:
                target.close()
            with self.db:
                self._ensure_exit_columns()
            self.db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
            self.db.commit()
            return

        # Existing legacy database (v0/v1): take consistent SQLite backup before migrating to v2.
        backup = self.path.with_name('before-v2-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.db')
        target = sqlite3.connect(backup)
        try:
            self.db.backup(target)
        finally:
            target.close()

        self.db.commit()
        self.db.execute('PRAGMA foreign_keys = OFF')
        try:
            with self.db:
                # Ensure Settings and Users exist
                self.db.execute('CREATE TABLE IF NOT EXISTS Settings(Key TEXT PRIMARY KEY, Value TEXT NOT NULL)')
                user_cols = {r[1] for r in self.db.execute('PRAGMA table_info(Users)')}
                for col_name, col_def in (
                    ('ConsentAt', 'TEXT'),
                    ('ConsentVersion', 'TEXT'),
                    ('EnrolledAt', 'TEXT'),
                    ('RetentionUntil', 'TEXT'),
                ):
                    if col_name not in user_cols:
                        self.db.execute(f'ALTER TABLE Users ADD COLUMN {col_name} {col_def}')

                now = datetime.now(timezone.utc)
                now_iso = now.isoformat()
                retention_iso = (now + timedelta(days=DEFAULT_CONFIG['retention_days'])).isoformat()
                self.db.execute(
                    "UPDATE Users SET EnrolledAt=COALESCE(EnrolledAt, ?), RetentionUntil=COALESCE(RetentionUntil, ?), "
                    "ConsentVersion=COALESCE(ConsentVersion, 'LEGACY-PRE-V2') WHERE Face_Encoding IS NOT NULL",
                    (now_iso, retention_iso),
                )

                # Rebuild AccessLogs to remove CHECK(AccessGranted=0) and add v2 columns
                self.db.execute('''
                CREATE TABLE AccessLogs_v2(
                    LogId INTEGER PRIMARY KEY,
                    UserId INTEGER REFERENCES Users(Id) ON DELETE SET NULL,
                    Kart_UID TEXT NOT NULL,
                    Giris_Zamani TEXT NOT NULL,
                    Durum TEXT NOT NULL,
                    ErrorCode TEXT NOT NULL DEFAULT '',
                    Distance REAL,
                    Threshold REAL,
                    LivenessPassed INTEGER,
                    IsSimulation INTEGER NOT NULL DEFAULT 0,
                    AccessGranted INTEGER NOT NULL DEFAULT 0 CHECK(AccessGranted IN (0, 1)),
                    Source TEXT NOT NULL DEFAULT 'manual',
                    SyncedAt TEXT
                )
                ''')
                if 'AccessLogs' in tables:
                    old_cols = {r[1] for r in self.db.execute('PRAGMA table_info(AccessLogs)')}
                    err_expr = 'ErrorCode' if 'ErrorCode' in old_cols else "''"
                    dist_expr = 'Distance' if 'Distance' in old_cols else 'NULL'
                    thr_expr = 'Threshold' if 'Threshold' in old_cols else 'NULL'
                    live_expr = 'LivenessPassed' if 'LivenessPassed' in old_cols else 'NULL'
                    sim_expr = 'IsSimulation' if 'IsSimulation' in old_cols else '1'
                    grant_expr = 'AccessGranted' if 'AccessGranted' in old_cols else '0'
                    src_expr = 'Source' if 'Source' in old_cols else "'legacy'"
                    sync_expr = 'SyncedAt' if 'SyncedAt' in old_cols else 'NULL'
                    self.db.execute(
                        f'INSERT INTO AccessLogs_v2(LogId,UserId,Kart_UID,Giris_Zamani,Durum,ErrorCode,Distance,Threshold,LivenessPassed,IsSimulation,AccessGranted,Source,SyncedAt) '
                        f'SELECT LogId,UserId,Kart_UID,Giris_Zamani,Durum,{err_expr},{dist_expr},{thr_expr},{live_expr},{sim_expr},{grant_expr},{src_expr},{sync_expr} FROM AccessLogs'
                    )
                    self.db.execute('DROP TABLE AccessLogs')
                self.db.execute('ALTER TABLE AccessLogs_v2 RENAME TO AccessLogs')

                # Ensure attendance tables exist and migrate FKs cleanly
                self.db.execute('CREATE TABLE IF NOT EXISTS Courses(Id INTEGER PRIMARY KEY, Code TEXT NOT NULL UNIQUE, Name TEXT NOT NULL, Teacher TEXT NOT NULL)')
                self.db.execute('CREATE TABLE CourseMembers_v2(CourseId INTEGER REFERENCES Courses(Id) ON DELETE CASCADE, UserId INTEGER REFERENCES Users(Id) ON DELETE CASCADE, PRIMARY KEY(CourseId, UserId))')
                if 'CourseMembers' in tables:
                    self.db.execute('INSERT INTO CourseMembers_v2 SELECT CourseId, UserId FROM CourseMembers')
                    self.db.execute('DROP TABLE CourseMembers')
                self.db.execute('ALTER TABLE CourseMembers_v2 RENAME TO CourseMembers')

                self.db.execute('CREATE TABLE IF NOT EXISTS Sessions(Id INTEGER PRIMARY KEY, CourseId INTEGER NOT NULL REFERENCES Courses(Id), Title TEXT NOT NULL, OpenedAt TEXT NOT NULL, ClosedAt TEXT)')
                self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS OneActiveSession ON Sessions((1)) WHERE ClosedAt IS NULL')

                self.db.execute('CREATE TABLE SessionRoster_v2(SessionId INTEGER REFERENCES Sessions(Id) ON DELETE CASCADE, UserId INTEGER NOT NULL, OgrenciNo TEXT NOT NULL, AdSoyad TEXT NOT NULL, PRIMARY KEY(SessionId, UserId))')
                if 'SessionRoster' in tables:
                    self.db.execute('INSERT INTO SessionRoster_v2 SELECT SessionId, UserId, OgrenciNo, AdSoyad FROM SessionRoster')
                    self.db.execute('DROP TABLE SessionRoster')
                self.db.execute('ALTER TABLE SessionRoster_v2 RENAME TO SessionRoster')

                self.db.execute(
                    'CREATE TABLE Attendance_v2(SessionId INTEGER, UserId INTEGER, CheckedAt TEXT NOT NULL, '
                    'LogId INTEGER NOT NULL REFERENCES AccessLogs(LogId), PRIMARY KEY(SessionId, UserId), '
                    'FOREIGN KEY(SessionId, UserId) REFERENCES SessionRoster(SessionId, UserId) ON DELETE CASCADE)'
                )
                if 'Attendance' in tables:
                    self.db.execute('INSERT INTO Attendance_v2 SELECT SessionId, UserId, CheckedAt, LogId FROM Attendance')
                    self.db.execute('DROP TABLE Attendance')
                self.db.execute('ALTER TABLE Attendance_v2 RENAME TO Attendance')

                self._create_indexes()
                self._ensure_exit_columns()
            self.db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
            self.db.commit()
        finally:
            self.db.execute('PRAGMA foreign_keys = ON')

    def _ensure_exit_columns(self):
        sess_cols = {r[1] for r in self.db.execute('PRAGMA table_info(Sessions)')}
        if 'Phase' not in sess_cols:
            self.db.execute("ALTER TABLE Sessions ADD COLUMN Phase TEXT NOT NULL DEFAULT 'entry'")
        if 'ExitRequired' not in sess_cols:
            self.db.execute('ALTER TABLE Sessions ADD COLUMN ExitRequired INTEGER NOT NULL DEFAULT 0')
        att_cols = {r[1] for r in self.db.execute('PRAGMA table_info(Attendance)')}
        if 'CheckedOutAt' not in att_cols:
            self.db.execute('ALTER TABLE Attendance ADD COLUMN CheckedOutAt TEXT')
        if 'OutLogId' not in att_cols:
            self.db.execute('ALTER TABLE Attendance ADD COLUMN OutLogId INTEGER REFERENCES AccessLogs(LogId)')

    def _create_v2_schema(self):
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS Users(
            Id INTEGER PRIMARY KEY,
            OgrenciNo TEXT NOT NULL UNIQUE,
            AdSoyad TEXT NOT NULL,
            Kart_UID TEXT NOT NULL UNIQUE,
            Face_Encoding BLOB,
            Yetki_Durumu INTEGER NOT NULL,
            ConsentAt TEXT,
            ConsentVersion TEXT,
            EnrolledAt TEXT,
            RetentionUntil TEXT
        );
        CREATE TABLE IF NOT EXISTS AccessLogs(
            LogId INTEGER PRIMARY KEY,
            UserId INTEGER REFERENCES Users(Id) ON DELETE SET NULL,
            Kart_UID TEXT NOT NULL,
            Giris_Zamani TEXT NOT NULL,
            Durum TEXT NOT NULL,
            ErrorCode TEXT NOT NULL DEFAULT '',
            Distance REAL,
            Threshold REAL,
            LivenessPassed INTEGER,
            IsSimulation INTEGER NOT NULL DEFAULT 0,
            AccessGranted INTEGER NOT NULL DEFAULT 0 CHECK(AccessGranted IN (0, 1)),
            Source TEXT NOT NULL DEFAULT 'manual',
            SyncedAt TEXT
        );
        CREATE TABLE IF NOT EXISTS Settings(Key TEXT PRIMARY KEY, Value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS Courses(Id INTEGER PRIMARY KEY, Code TEXT NOT NULL UNIQUE, Name TEXT NOT NULL, Teacher TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS CourseMembers(
            CourseId INTEGER REFERENCES Courses(Id) ON DELETE CASCADE,
            UserId INTEGER REFERENCES Users(Id) ON DELETE CASCADE,
            PRIMARY KEY(CourseId, UserId)
        );
        CREATE TABLE IF NOT EXISTS Sessions(
            Id INTEGER PRIMARY KEY,
            CourseId INTEGER NOT NULL REFERENCES Courses(Id),
            Title TEXT NOT NULL,
            OpenedAt TEXT NOT NULL,
            ClosedAt TEXT,
            Phase TEXT NOT NULL DEFAULT 'entry',
            ExitRequired INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS OneActiveSession ON Sessions((1)) WHERE ClosedAt IS NULL;
        CREATE TABLE IF NOT EXISTS SessionRoster(
            SessionId INTEGER REFERENCES Sessions(Id) ON DELETE CASCADE,
            UserId INTEGER NOT NULL,
            OgrenciNo TEXT NOT NULL,
            AdSoyad TEXT NOT NULL,
            PRIMARY KEY(SessionId, UserId)
        );
        CREATE TABLE IF NOT EXISTS Attendance(
            SessionId INTEGER,
            UserId INTEGER,
            CheckedAt TEXT NOT NULL,
            LogId INTEGER NOT NULL REFERENCES AccessLogs(LogId),
            CheckedOutAt TEXT,
            OutLogId INTEGER REFERENCES AccessLogs(LogId),
            PRIMARY KEY(SessionId, UserId),
            FOREIGN KEY(SessionId, UserId) REFERENCES SessionRoster(SessionId, UserId) ON DELETE CASCADE
        );
        ''')
        self._create_indexes()

    def _create_indexes(self):
        self.db.execute('CREATE INDEX IF NOT EXISTS IdxAccessLogsTime ON AccessLogs(Giris_Zamani DESC)')
        self.db.execute('CREATE INDEX IF NOT EXISTS IdxAccessLogsCode ON AccessLogs(ErrorCode)')
        self.db.execute('CREATE INDEX IF NOT EXISTS IdxAccessLogsUid ON AccessLogs(Kart_UID)')

    def has_key(self):
        return self.db.execute("SELECT 1 FROM Settings WHERE Key='admin'").fetchone() is not None

    def set_initial_key(self, key):
        if self.has_key():
            raise ValueError('Anahtar zaten ayarlanmış.')
        if len(key) < 11:
            raise ValueError('Anahtar en az 11 karakter olmalı.')
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac('sha256', key.encode(), salt, 300000)
        with self.db:
            self.db.execute('INSERT INTO Settings VALUES(?,?)', ('admin', salt.hex() + ':' + digest.hex()))

    def check_key(self, key):
        if not isinstance(key, str):
            return False
        row = self.db.execute("SELECT Value FROM Settings WHERE Key='admin'").fetchone()
        if not row:
            return False
        salt, digest = row[0].split(':')
        return hmac.compare_digest(
            hashlib.pbkdf2_hmac('sha256', key.encode(), bytes.fromhex(salt), 300000),
            bytes.fromhex(digest),
        )

    def require_key(self, key):
        if not self.check_key(key):
            raise ValueError('Yönetim anahtarı yanlış.')

    def change_key(self, current_key, new_key):
        self.require_key(current_key)
        if not isinstance(new_key, str) or len(new_key) < 11:
            raise ValueError('Yeni anahtar en az 11 karakter olmalı.')
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac('sha256', new_key.encode(), salt, 300000)
        with self.db:
            self.db.execute("UPDATE Settings SET Value=? WHERE Key='admin'", (salt.hex() + ':' + digest.hex(),))

    def get_config(self):
        config = dict(DEFAULT_CONFIG)
        rows = self.db.execute("SELECT Key, Value FROM Settings WHERE Key LIKE 'config.%'").fetchall()
        for row in rows:
            name = row['Key'][7:]
            if name in config:
                try:
                    parsed = json.loads(row['Value'])
                    config[name] = _validate_config_entry(name, parsed)
                except Exception:
                    pass
        return config

    def update_config(self, updates, key):
        self.require_key(key)
        if not isinstance(updates, dict):
            raise ValueError('Ayar verisi geçersiz.')
        validated = {k: _validate_config_entry(k, v) for k, v in updates.items()}
        with self.db:
            for k, v in validated.items():
                self.db.execute(
                    'INSERT INTO Settings(Key, Value) VALUES(?, ?) ON CONFLICT(Key) DO UPDATE SET Value=excluded.Value',
                    ('config.' + k, json.dumps(v)),
                )
        return self.get_config()

    def users(self):
        return self.db.execute('SELECT * FROM Users ORDER BY Id DESC').fetchall()

    def find(self, uid):
        return self.db.execute('SELECT * FROM Users WHERE Kart_UID=?', (normalize_uid(uid),)).fetchone()

    def find_by_id(self, user_id):
        return self.db.execute('SELECT * FROM Users WHERE Id=?', (user_id,)).fetchone()

    def save_user(self, number, name, uid, authorized, key):
        self.require_key(key)
        if not re.fullmatch(r'[0-9]{11}', number.strip()):
            raise ValueError('Öğrenci numarası 11 rakam olmalı.')
        if not 2 <= len(name.strip()) <= 120:
            raise ValueError('Ad soyad 2–120 karakter olmalı.')
        uid = normalize_uid(uid)
        try:
            with self.db:
                cur = self.db.execute(
                    'INSERT INTO Users(OgrenciNo,AdSoyad,Kart_UID,Yetki_Durumu) VALUES(?,?,?,?)',
                    (number.strip(), name.strip(), uid, int(authorized)),
                )
                return cur.lastrowid
        except sqlite3.IntegrityError:
            raise ValueError('Öğrenci numarası veya kart zaten kayıtlı.') from None

    def update_user(self, user_id, number, name, uid, authorized, key):
        self.require_key(key)
        if not self.find_by_id(user_id):
            raise ValueError('Öğrenci bulunamadı.')
        if not re.fullmatch(r'[0-9]{11}', number.strip()):
            raise ValueError('Öğrenci numarası 11 rakam olmalı.')
        if not 2 <= len(name.strip()) <= 120:
            raise ValueError('Ad soyad 2–120 karakter olmalı.')
        uid = normalize_uid(uid)
        try:
            with self.db:
                self.db.execute(
                    'UPDATE Users SET OgrenciNo=?, AdSoyad=?, Kart_UID=?, Yetki_Durumu=? WHERE Id=?',
                    (number.strip(), name.strip(), uid, int(authorized), user_id),
                )
        except sqlite3.IntegrityError:
            raise ValueError('Öğrenci numarası veya kart UID başka bir kullanıcıda kayıtlı.') from None

    def delete_user(self, user_id, key):
        self.require_key(key)
        if not self.find_by_id(user_id):
            raise ValueError('Öğrenci bulunamadı.')
        with self.db:
            self.db.execute('UPDATE Users SET Face_Encoding=NULL WHERE Id=?', (user_id,))
            self.db.execute('DELETE FROM CourseMembers WHERE UserId=?', (user_id,))
            self.db.execute('DELETE FROM Users WHERE Id=?', (user_id,))
        self.db.execute('VACUUM')

    def set_authorized(self, uid, authorized, key):
        self.require_key(key)
        with self.db:
            self.db.execute('UPDATE Users SET Yetki_Durumu=? WHERE Kart_UID=?', (int(authorized), normalize_uid(uid)))

    def enroll(self, uid, vector, key, replace=False, consent_version='KVKK-v1'):
        self.require_key(key)
        user = self.find(uid)
        if not user:
            raise ValueError('Önce Öğrenci Kaydı ekranından kullanıcı oluşturun.')
        if user['Face_Encoding'] and not replace:
            raise ValueError('Referans mevcut; değiştirme kutusunu seçin.')
        if not valid_vector(vector):
            raise ValueError('Geçersiz yüz vektörü.')
        encrypted = crypt(json.dumps(vector, allow_nan=False).encode())
        now = datetime.now(timezone.utc)
        retention_days = self.get_config()['retention_days']
        retention_until = (now + timedelta(days=retention_days)).isoformat()
        now_iso = now.isoformat()
        with self.db:
            self.db.execute(
                'UPDATE Users SET Face_Encoding=?, ConsentAt=?, ConsentVersion=?, EnrolledAt=?, RetentionUntil=? WHERE Id=?',
                (encrypted, now_iso, consent_version, now_iso, retention_until, user['Id']),
            )

    def is_biometric_expired(self, user):
        if not user or not user['Face_Encoding']:
            return False
        until = user['RetentionUntil'] if 'RetentionUntil' in user.keys() else None
        if not until:
            return False
        try:
            expiry = datetime.fromisoformat(until)
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) > expiry
        except ValueError:
            return True

    def expired_biometrics(self):
        return [u for u in self.users() if self.is_biometric_expired(u)]

    def purge_expired_biometrics(self, key):
        self.require_key(key)
        expired_ids = [u['Id'] for u in self.expired_biometrics()]
        if not expired_ids:
            return 0
        with self.db:
            self.db.executemany(
                'UPDATE Users SET Face_Encoding=NULL, EnrolledAt=NULL, RetentionUntil=NULL WHERE Id=?',
                [(uid,) for uid in expired_ids],
            )
        self.db.execute('VACUUM')
        return len(expired_ids)

    def reference(self, uid):
        user = self.find(uid)
        if not user or not user['Face_Encoding']:
            raise ValueError('Referans yüz kaydı yok.')
        if self.is_biometric_expired(user):
            raise ValueError('Biyometrik veri saklama süresi doldu; yeniden yüz kaydı gerekir.')
        value = json.loads(crypt(user['Face_Encoding'], True))
        if not valid_vector(value):
            raise ValueError('Bozuk referans yüz kaydı.')
        return value

    def delete_face(self, uid, key):
        self.require_key(key)
        if not self.find(uid):
            raise ValueError('Kart kayıtlı değil.')
        with self.db:
            self.db.execute(
                'UPDATE Users SET Face_Encoding=NULL, EnrolledAt=NULL, RetentionUntil=NULL WHERE Kart_UID=?',
                (normalize_uid(uid),),
            )
        self.db.execute('VACUUM')

    def log_event(
        self,
        uid,
        status,
        error_code=ec.CODE_SISTEM_HATASI,
        *,
        distance=None,
        threshold=None,
        liveness_passed=None,
        is_simulation=False,
        access_granted=False,
        source='manual',
    ):
        uid = normalize_uid(uid)
        user = self.find(uid)
        code = ec.map_error_code(error_code)
        granted = 1 if (access_granted and not is_simulation and source == 'uart') else 0
        live_val = None if liveness_passed is None else (1 if liveness_passed else 0)
        with self.db:
            cur = self.db.execute(
                'INSERT INTO AccessLogs(UserId,Kart_UID,Giris_Zamani,Durum,ErrorCode,Distance,Threshold,LivenessPassed,IsSimulation,AccessGranted,Source) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (
                    user['Id'] if user else None,
                    uid,
                    datetime.now(timezone.utc).isoformat(),
                    status,
                    code,
                    distance,
                    threshold,
                    live_val,
                    1 if is_simulation else 0,
                    granted,
                    source,
                ),
            )
            return cur.lastrowid

    def log(self, uid, status):
        return self.log_event(
            uid,
            status,
            ec.CODE_SIMULASYON,
            is_simulation=True,
            access_granted=False,
            source='simulator',
        )

    def _build_log_where(self, search='', error_code='', date_from='', date_to='', include_simulation=True):
        clauses = []
        params = []
        if not include_simulation:
            clauses.append('a.IsSimulation = 0')
        if error_code and error_code != 'ALL':
            clauses.append('a.ErrorCode = ?')
            params.append(error_code)
        if search and search.strip():
            like = f'%{search.strip()}%'
            clauses.append('(a.Kart_UID LIKE ? OR COALESCE(u.AdSoyad, \'\') LIKE ? OR COALESCE(u.OgrenciNo, \'\') LIKE ? OR a.Durum LIKE ?)')
            params.extend([like, like, like, like])
        if date_from and date_from.strip():
            clauses.append('a.Giris_Zamani >= ?')
            params.append(date_from.strip())
        if date_to and date_to.strip():
            end = date_to.strip()
            if len(end) == 10:
                end = end + 'T23:59:59.999999+00:00'
            clauses.append('a.Giris_Zamani <= ?')
            params.append(end)
        where_sql = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        return where_sql, params

    def logs(self, limit=200, offset=0, search='', error_code='', date_from='', date_to='', include_simulation=True):
        where_sql, params = self._build_log_where(search, error_code, date_from, date_to, include_simulation)
        sql = (
            'SELECT a.*, u.AdSoyad, u.OgrenciNo FROM AccessLogs a '
            'LEFT JOIN Users u ON a.UserId=u.Id'
            f'{where_sql} ORDER BY a.LogId DESC LIMIT ? OFFSET ?'
        )
        return self.db.execute(sql, [*params, int(limit), int(offset)]).fetchall()

    def logs_count(self, search='', error_code='', date_from='', date_to='', include_simulation=True):
        where_sql, params = self._build_log_where(search, error_code, date_from, date_to, include_simulation)
        sql = f'SELECT COUNT(*) FROM AccessLogs a LEFT JOIN Users u ON a.UserId=u.Id{where_sql}'
        return self.db.execute(sql, params).fetchone()[0]

    def close(self):
        self.db.close()

    def courses(self):
        return self.db.execute('SELECT * FROM Courses ORDER BY Code').fetchall()

    def create_course(self, code, name, teacher, key):
        self.require_key(key)
        if not 1 <= len(code.strip()) <= 30 or not 2 <= len(name.strip()) <= 120 or not 2 <= len(teacher.strip()) <= 120:
            raise ValueError('Ders kodu, ders adı ve öğretim elemanı bilgilerini doldurun.')
        try:
            with self.db:
                cur = self.db.execute(
                    'INSERT INTO Courses(Code,Name,Teacher) VALUES(?,?,?)',
                    (code.strip().upper(), name.strip(), teacher.strip()),
                )
                return cur.lastrowid
        except sqlite3.IntegrityError:
            raise ValueError('Bu ders kodu zaten kayıtlı.') from None

    def update_course(self, course_id, code, name, teacher, key):
        self.require_key(key)
        if not self.db.execute('SELECT 1 FROM Courses WHERE Id=?', (course_id,)).fetchone():
            raise ValueError('Ders bulunamadı.')
        if not 1 <= len(code.strip()) <= 30 or not 2 <= len(name.strip()) <= 120 or not 2 <= len(teacher.strip()) <= 120:
            raise ValueError('Ders kodu, ders adı ve öğretim elemanı bilgilerini doldurun.')
        try:
            with self.db:
                self.db.execute(
                    'UPDATE Courses SET Code=?, Name=?, Teacher=? WHERE Id=?',
                    (code.strip().upper(), name.strip(), teacher.strip(), course_id),
                )
        except sqlite3.IntegrityError:
            raise ValueError('Bu ders kodu başka bir derste kayıtlı.') from None

    def delete_course(self, course_id, key):
        self.require_key(key)
        if not self.db.execute('SELECT 1 FROM Courses WHERE Id=?', (course_id,)).fetchone():
            raise ValueError('Ders bulunamadı.')
        if self.db.execute('SELECT 1 FROM Sessions WHERE CourseId=?', (course_id,)).fetchone():
            raise ValueError('Geçmiş yoklama oturumu bulunan ders silinemez.')
        with self.db:
            self.db.execute('DELETE FROM CourseMembers WHERE CourseId=?', (course_id,))
            self.db.execute('DELETE FROM Courses WHERE Id=?', (course_id,))

    def members(self, course_id):
        return {r[0] for r in self.db.execute('SELECT UserId FROM CourseMembers WHERE CourseId=?', (course_id,))}

    def save_members(self, course_id, user_ids, key, sync_active_session=False):
        self.require_key(key)
        if not self.db.execute('SELECT 1 FROM Courses WHERE Id=?', (course_id,)).fetchone():
            raise ValueError('Ders bulunamadı.')
        ids = set(user_ids)
        users_by_id = {u['Id']: u for u in self.users()}
        if not ids.issubset(users_by_id.keys()):
            raise ValueError('Geçersiz öğrenci listesi.')
        with self.db:
            self.db.execute('DELETE FROM CourseMembers WHERE CourseId=?', (course_id,))
            self.db.executemany('INSERT INTO CourseMembers VALUES(?,?)', [(course_id, uid) for uid in ids])
            if sync_active_session:
                active = self.active_session()
                if active and active['CourseId'] == course_id:
                    sid = active['Id']
                    existing_roster = {
                        r[0] for r in self.db.execute('SELECT UserId FROM SessionRoster WHERE SessionId=?', (sid,))
                    }
                    new_rows = [
                        (sid, uid, users_by_id[uid]['OgrenciNo'], users_by_id[uid]['AdSoyad'])
                        for uid in ids
                        if uid not in existing_roster
                    ]
                    if new_rows:
                        self.db.executemany(
                            'INSERT OR IGNORE INTO SessionRoster(SessionId,UserId,OgrenciNo,AdSoyad) VALUES(?,?,?,?)',
                            new_rows,
                        )

    def import_users_csv(self, path, key):
        """Bulk import students from semicolon- or comma-delimited CSV (OgrenciNo, AdSoyad, Kart_UID[, Yetki])."""
        self.require_key(key)
        added = 0
        skipped = 0
        errors = []
        with open(path, 'r', encoding='utf-8-sig', newline='') as fh:
            sample = fh.read(2048)
            fh.seek(0)
            delimiter = ';' if sample.count(';') >= sample.count(',') else ','
            reader = csv.reader(fh, delimiter=delimiter)
            for line_no, raw_row in enumerate(reader, start=1):
                if not raw_row or not any(cell.strip() for cell in raw_row):
                    continue
                first = raw_row[0].strip().lower()
                if line_no == 1 and not re.fullmatch(r'[0-9]{11}', first):
                    # Skip header row
                    continue
                if len(raw_row) < 3:
                    errors.append(f'Satır {line_no}: en az 3 sütun gerekli (OgrenciNo, AdSoyad, Kart_UID).')
                    continue
                number = raw_row[0].strip()
                name = raw_row[1].strip()
                uid_raw = raw_row[2].strip()
                auth_raw = raw_row[3].strip().lower() if len(raw_row) >= 4 else '1'
                authorized = auth_raw not in ('0', 'hayır', 'hayir', 'false', 'yok', 'no')
                try:
                    self.save_user(number, name, uid_raw, authorized, key)
                    added += 1
                except ValueError as exc:
                    msg = str(exc)
                    if 'zaten kayıtlı' in msg or 'zaten' in msg:
                        skipped += 1
                    else:
                        errors.append(f'Satır {line_no}: {msg}')
        return added, skipped, errors

    def mark_manual_attendance(self, session_id, user_id, reason, key):
        """Admin-approved manual attendance tick with audit trail (Source='manual', AccessGranted=0)."""
        self.require_key(key)
        clean_reason = (reason or '').strip()
        if not 2 <= len(clean_reason) <= 200:
            raise ValueError('Manuel yoklama için kısa bir gerekçe girin (2–200 karakter).')
        roster_row = self.db.execute(
            'SELECT r.UserId, r.OgrenciNo, r.AdSoyad, u.Kart_UID FROM SessionRoster r '
            'LEFT JOIN Users u ON u.Id=r.UserId WHERE r.SessionId=? AND r.UserId=?',
            (session_id, user_id),
        ).fetchone()
        if not roster_row:
            raise ValueError('Öğrenci bu oturumun yoklama listesinde değil.')
        now = datetime.now(timezone.utc).isoformat()
        uid = roster_row['Kart_UID'] or '00000000'
        status_text = f'MANUEL YOKLAMA: Katıldı ✓ · Gerekçe: {clean_reason}'
        with self.db:
            existing = self.db.execute(
                'SELECT 1 FROM Attendance WHERE SessionId=? AND UserId=?',
                (session_id, user_id),
            ).fetchone()
            if existing:
                return False
            cur = self.db.execute(
                'INSERT INTO AccessLogs(UserId,Kart_UID,Giris_Zamani,Durum,ErrorCode,Distance,Threshold,LivenessPassed,IsSimulation,AccessGranted,Source) '
                'VALUES(?,?,?,?,?,NULL,NULL,NULL,0,0,?)',
                (user_id, uid, now, status_text, ec.CODE_ESLESTI, 'manual'),
            )
            self.db.execute(
                'INSERT INTO Attendance(SessionId,UserId,CheckedAt,LogId) VALUES(?,?,?,?)',
                (session_id, user_id, now, cur.lastrowid),
            )
        return True

    def course_attendance_summary(self, course_id):
        """Return (total_sessions, rows) with per-student attendance count, incomplete exits, and percentage."""
        total = self.db.execute('SELECT COUNT(*) FROM Sessions WHERE CourseId=?', (course_id,)).fetchone()[0]
        rows = self.db.execute(
            'SELECT r.UserId, r.OgrenciNo, MAX(r.AdSoyad) AS AdSoyad, '
            'SUM(CASE WHEN s.ExitRequired = 1 THEN (CASE WHEN a.CheckedOutAt IS NOT NULL THEN 1 ELSE 0 END) '
            'ELSE (CASE WHEN a.CheckedAt IS NOT NULL THEN 1 ELSE 0 END) END) AS AttendedCount, '
            'SUM(CASE WHEN s.ExitRequired = 1 AND a.CheckedAt IS NOT NULL AND a.CheckedOutAt IS NULL THEN 1 ELSE 0 END) AS IncompleteCount '
            'FROM SessionRoster r '
            'JOIN Sessions s ON s.Id=r.SessionId '
            'LEFT JOIN Attendance a ON a.SessionId=r.SessionId AND a.UserId=r.UserId '
            'WHERE s.CourseId=? '
            'GROUP BY r.UserId, r.OgrenciNo '
            'ORDER BY AdSoyad',
            (course_id,),
        ).fetchall()
        result = []
        for row in rows:
            attended = int(row['AttendedCount'] or 0)
            pct = round((attended / total) * 100.0, 1) if total > 0 else 0.0
            result.append({
                'UserId': row['UserId'],
                'OgrenciNo': row['OgrenciNo'],
                'AdSoyad': row['AdSoyad'],
                'AttendedCount': attended,
                'IncompleteCount': int(row['IncompleteCount'] or 0),
                'TotalSessions': total,
                'Percent': pct,
            })
        return total, result

    def export_course_summary(self, course_id, path, key):
        self.require_key(key)
        course = self.db.execute('SELECT * FROM Courses WHERE Id=?', (course_id,)).fetchone()
        if not course:
            raise ValueError('Ders bulunamadı.')
        total, rows = self.course_attendance_summary(course_id)
        with open(path, 'w', encoding='utf-8-sig', newline='') as output:
            writer = csv.writer(output, delimiter=';')
            writer.writerow([
                'Ders kodu', 'Ders adı', 'Öğretim elemanı',
                'Öğrenci no', 'Ad soyad', 'Katıldığı oturum', 'Eksik çıkış', 'Toplam oturum', 'Devam oranı (%)',
            ])
            for row in rows:
                writer.writerow([
                    _safe_csv(x)
                    for x in (
                        course['Code'],
                        course['Name'],
                        course['Teacher'],
                        row['OgrenciNo'],
                        row['AdSoyad'],
                        row['AttendedCount'],
                        row['IncompleteCount'],
                        total,
                        f"{row['Percent']:.1f}",
                    )
                ])

    def active_session(self):
        return self.db.execute(
            'SELECT s.*,c.Code,c.Name,c.Teacher FROM Sessions s JOIN Courses c ON c.Id=s.CourseId WHERE s.ClosedAt IS NULL'
        ).fetchone()

    def sessions(self):
        return self.db.execute(
            'SELECT s.*,c.Code,c.Name,c.Teacher FROM Sessions s JOIN Courses c ON c.Id=s.CourseId ORDER BY s.Id DESC'
        ).fetchall()

    def open_session(self, course_id, title, key):
        self.require_key(key)
        if not 1 <= len(title.strip()) <= 120:
            raise ValueError('Oturum başlığı girin.')
        if self.active_session():
            raise ValueError('Önce açık yoklama oturumunu kapatın.')
        if not self.members(course_id):
            raise ValueError('Önce derse öğrenci ekleyin ve listeyi kaydedin.')
        with self.db:
            cur = self.db.execute(
                'INSERT INTO Sessions(CourseId,Title,OpenedAt) VALUES(?,?,?)',
                (course_id, title.strip(), datetime.now(timezone.utc).isoformat()),
            )
            sid = cur.lastrowid
            self.db.execute(
                'INSERT INTO SessionRoster SELECT ?,u.Id,u.OgrenciNo,u.AdSoyad FROM CourseMembers m JOIN Users u ON u.Id=m.UserId WHERE m.CourseId=?',
                (sid, course_id),
            )
        return sid

    def close_session(self, session_id, key):
        self.require_key(key)
        with self.db:
            self.db.execute(
                'UPDATE Sessions SET ClosedAt=? WHERE Id=? AND ClosedAt IS NULL',
                (datetime.now(timezone.utc).isoformat(), session_id),
            )

    def delete_session(self, session_id, key):
        self.require_key(key)
        row = self.db.execute('SELECT ClosedAt FROM Sessions WHERE Id=?', (session_id,)).fetchone()
        if not row:
            raise ValueError('Oturum bulunamadı.')
        if row['ClosedAt'] is None:
            raise ValueError('Açık oturum silinemez; önce oturumu kapatın.')
        with self.db:
            self.db.execute('DELETE FROM Attendance WHERE SessionId=?', (session_id,))
            self.db.execute('DELETE FROM SessionRoster WHERE SessionId=?', (session_id,))
            self.db.execute('DELETE FROM Sessions WHERE Id=?', (session_id,))

    def set_session_phase(self, session_id, phase, key):
        """Switch active session between 'entry' and 'exit' phase. Entering 'exit' marks ExitRequired=1."""
        self.require_key(key)
        if phase not in ('entry', 'exit'):
            raise ValueError('Oturum fazı "entry" veya "exit" olmalı.')
        row = self.db.execute('SELECT ClosedAt FROM Sessions WHERE Id=?', (session_id,)).fetchone()
        if not row:
            raise ValueError('Oturum bulunamadı.')
        if row['ClosedAt'] is not None:
            raise ValueError('Kapalı oturumun fazı değiştirilemez.')
        with self.db:
            if phase == 'exit':
                self.db.execute('UPDATE Sessions SET Phase=?, ExitRequired=1 WHERE Id=?', (phase, session_id))
            else:
                self.db.execute('UPDATE Sessions SET Phase=? WHERE Id=?', (phase, session_id))

    def attendance(self, session_id):
        return self.db.execute(
            'SELECT r.UserId,r.OgrenciNo,r.AdSoyad,a.CheckedAt,a.CheckedOutAt FROM SessionRoster r '
            'LEFT JOIN Attendance a ON a.SessionId=r.SessionId AND a.UserId=r.UserId '
            'WHERE r.SessionId=? ORDER BY r.AdSoyad',
            (session_id,),
        ).fetchall()

    def finalize_verification(
        self,
        uid,
        matched,
        session_id,
        reference_digest,
        *,
        distance=None,
        threshold=None,
        liveness_passed=None,
        source='manual',
        grant_physical_access=False,
    ):
        # Called only after strict real-worker result validation, never by the simulator.
        if type(matched) is not bool:
            raise ValueError('Geçersiz doğrulama sonucu.')
        uid = normalize_uid(uid)
        user = self.find(uid)
        now = datetime.now(timezone.utc).isoformat()
        expired = self.is_biometric_expired(user)

        if not user:
            verified = False
            error_code = ec.CODE_KART_KAYITLI_DEGIL
            note = ec.describe_code(error_code)
        elif not user['Yetki_Durumu']:
            verified = False
            error_code = ec.CODE_YETKI_YOK
            note = ec.describe_code(error_code)
        elif not user['Face_Encoding']:
            verified = False
            error_code = ec.CODE_KAYITLI_VERI_YOK
            note = ec.describe_code(error_code)
        elif expired:
            verified = False
            error_code = ec.CODE_KAYITLI_VERI_YOK
            note = 'Biyometrik veri saklama süresi doldu; yeniden yüz kaydı gerekir.'
        elif not hmac.compare_digest(hashlib.sha256(user['Face_Encoding']).hexdigest(), reference_digest or ''):
            verified = False
            error_code = ec.CODE_SISTEM_HATASI
            note = 'Referans yüz verisi doğrulama sırasında değişti; erişim reddedildi.'
        elif not matched:
            verified = False
            error_code = ec.CODE_ESLESMEDI
            note = ec.describe_code(error_code)
        else:
            verified = True
            error_code = ec.CODE_ESLESTI
            note = 'Yoklama işaretlenmedi.'

        access_granted = bool(verified and grant_physical_access and source == 'uart')
        result_prefix = 'DOĞRULAMA: yüz eşleşti' if verified else f'DOĞRULAMA REDDEDİLDİ ({error_code})'
        live_val = None if liveness_passed is None else (1 if liveness_passed else 0)

        with self.db:
            cur = self.db.execute(
                'INSERT INTO AccessLogs(UserId,Kart_UID,Giris_Zamani,Durum,ErrorCode,Distance,Threshold,LivenessPassed,IsSimulation,AccessGranted,Source) '
                'VALUES(?,?,?,?,?,?,?,?,0,?,?)',
                (
                    user['Id'] if user else None,
                    uid,
                    now,
                    result_prefix,
                    error_code,
                    distance,
                    threshold,
                    live_val,
                    1 if access_granted else 0,
                    source,
                ),
            )
            if verified:
                active = self.active_session()
                if session_id is None:
                    note = 'Aktif yoklama yok; yalnızca yüz doğrulandı.'
                elif not active or active['Id'] != session_id:
                    note = 'Oturum değişti veya kapandı; yoklama işaretlenmedi.'
                elif not self.db.execute(
                    'SELECT 1 FROM SessionRoster WHERE SessionId=? AND UserId=?',
                    (session_id, user['Id']),
                ).fetchone():
                    note = 'Öğrenci bu dersin listesinde yok; yoklama işaretlenmedi.'
                elif active['Phase'] == 'exit':
                    att_row = self.db.execute(
                        'SELECT CheckedAt, CheckedOutAt FROM Attendance WHERE SessionId=? AND UserId=?',
                        (session_id, user['Id']),
                    ).fetchone()
                    if not att_row:
                        note = 'Giriş kaydı yok; çıkış işaretlenmedi.'
                    elif att_row['CheckedOutAt']:
                        note = 'Çıkış zaten işaretli ✓'
                    else:
                        cfg = self.get_config()
                        min_stay = int(cfg.get('min_stay_minutes', 15))
                        in_dt = datetime.fromisoformat(att_row['CheckedAt'])
                        out_dt = datetime.fromisoformat(now)
                        elapsed_min = max(0.0, (out_dt - in_dt).total_seconds() / 60.0)
                        if min_stay > 0 and elapsed_min < min_stay:
                            note = f'Minimum kalma süresi ({min_stay} dk) dolmadı ({int(elapsed_min)} dk geçti).'
                        else:
                            self.db.execute(
                                'UPDATE Attendance SET CheckedOutAt=?, OutLogId=? WHERE SessionId=? AND UserId=?',
                                (now, cur.lastrowid, session_id, user['Id']),
                            )
                            note = f'Çıkış: Katıldı (Tam) ✓ ({int(elapsed_min)} dk)'
                else:
                    entry = self.db.execute(
                        'INSERT OR IGNORE INTO Attendance(SessionId,UserId,CheckedAt,LogId) VALUES(?,?,?,?)',
                        (session_id, user['Id'], now, cur.lastrowid),
                    )
                    note = 'Yoklama: Katıldı ✓' if entry.rowcount else 'Yoklama zaten işaretli ✓'
            self.db.execute(
                'UPDATE AccessLogs SET Durum=? WHERE LogId=?',
                (result_prefix + ' · ' + note, cur.lastrowid),
            )
        return verified, note, error_code, access_granted

    def export_attendance(self, session_id, path, key):
        self.require_key(key)
        session = self.db.execute(
            'SELECT s.*,c.Code,c.Name,c.Teacher FROM Sessions s JOIN Courses c ON c.Id=s.CourseId WHERE s.Id=?',
            (session_id,),
        ).fetchone()
        if not session:
            raise ValueError('Oturum seçin.')
        exit_req = bool(session['ExitRequired']) if 'ExitRequired' in session.keys() else False
        with open(path, 'w', encoding='utf-8-sig', newline='') as output:
            writer = csv.writer(output, delimiter=';')
            writer.writerow([
                'Ders kodu', 'Ders adı', 'Öğretim elemanı', 'Oturum',
                'Öğrenci no', 'Ad soyad', 'Durum',
                'Giriş (yerel saat)', 'Çıkış (yerel saat)', 'Süre (dk)',
            ])
            for row in self.attendance(session_id):
                in_stamp = (
                    datetime.fromisoformat(row['CheckedAt']).astimezone().strftime('%d.%m.%Y %H:%M:%S')
                    if row['CheckedAt']
                    else ''
                )
                out_stamp = (
                    datetime.fromisoformat(row['CheckedOutAt']).astimezone().strftime('%d.%m.%Y %H:%M:%S')
                    if row['CheckedOutAt']
                    else ''
                )
                duration_min = ''
                if row['CheckedAt'] and row['CheckedOutAt']:
                    duration_min = str(int(max(0.0, (
                        datetime.fromisoformat(row['CheckedOutAt']) - datetime.fromisoformat(row['CheckedAt'])
                    ).total_seconds() / 60.0)))
                if exit_req:
                    status_label = (
                        'Katıldı (Tam)' if (row['CheckedAt'] and row['CheckedOutAt'])
                        else 'Çıkış Yok' if row['CheckedAt']
                        else 'Henüz doğrulanmadı'
                    )
                else:
                    status_label = 'Katıldı' if row['CheckedAt'] else 'Henüz doğrulanmadı'
                writer.writerow([
                    _safe_csv(x)
                    for x in (
                        session['Code'],
                        session['Name'],
                        session['Teacher'],
                        session['Title'],
                        row['OgrenciNo'],
                        row['AdSoyad'],
                        status_label,
                        in_stamp,
                        out_stamp,
                        duration_min,
                    )
                ])

    def export_logs(self, path, key, **filters):
        self.require_key(key)
        rows = self.logs(limit=100000, offset=0, **filters)
        with open(path, 'w', encoding='utf-8-sig', newline='') as output:
            writer = csv.writer(output, delimiter=';')
            writer.writerow([
                'Zaman (yerel)', 'Öğrenci no', 'Ad soyad', 'Kart UID',
                'Hata Kodu', 'Mesafe', 'Eşik', 'Canlılık', 'Simülasyon', 'Fiziksel Erişim', 'Kaynak', 'Açıklama',
            ])
            for row in rows:
                stamp = datetime.fromisoformat(row['Giris_Zamani']).astimezone().strftime('%d.%m.%Y %H:%M:%S')
                dist = f"{row['Distance']:.4f}" if row['Distance'] is not None else ''
                thr = f"{row['Threshold']:.2f}" if row['Threshold'] is not None else ''
                live = '' if row['LivenessPassed'] is None else ('Geçti' if row['LivenessPassed'] else 'Başarısız')
                writer.writerow([
                    _safe_csv(x)
                    for x in (
                        stamp,
                        row['OgrenciNo'] or '',
                        row['AdSoyad'] or 'Bilinmeyen',
                        row['Kart_UID'],
                        row['ErrorCode'],
                        dist,
                        thr,
                        live,
                        'Evet' if row['IsSimulation'] else 'Hayır',
                        'Verildi' if row['AccessGranted'] else 'Hayır',
                        row['Source'],
                        row['Durum'],
                    )
                ])

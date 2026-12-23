# LabGate Faz 1: Tam Kiosk, USB-UART Donanım, Canlı Doğrulama ve KVKK Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mevcut LabGate masaüstü uygulamasını tam ekran İki Modlu Kiosk, tak-çalıştır USB-UART ESP32-S3 köprüsü + gömülü yazılım, kalıcı canlı kamera + göz kırpma (EAR) canlılık kontrolü, KVKK uyumlu v2 veritabanı, T1–T9 kalibrasyon aracı ve tekrarlanabilir E2E test paketiyle donanım takıldığı anda çalışmaya hazır hâle getirmek.

**Architecture:** Mevcut tek-seferlik alt süreç ve tek pencereli masaüstü prototipi; paylaşımlı hata kodları (`error_codes.py`), sürümlemeli SQLite/DPAPI katmanı (`storage.py`), kart hız sınırlayıcı (`attempt_limiter.py`), ayrı `QThread` USB-UART + sanal donanım köprüsü (`hardware_bridge.py`), kalıcı JSON-Lines izole kamera işçisi (`face_worker.py`), iki modlu PyQt6 arayüz (`ui_styles.py`, `app.py`), hazır ESP32-S3 Arduino kodu (`firmware/labgate_esp32s3/labgate_esp32s3.ino`) ve T1–T9 kalibrasyon betiği (`calibrate_face.py`) olarak modülerleştirilir.

**Tech Stack:** Python 3.11 (`kiosk-face` conda env), PyQt6 6.8.1, SQLite3 + Windows DPAPI (`crypt32`), OpenCV (`cv2`), `dlib` + `face_recognition` (68-nokta landmark + 128-D vektör), NumPy, `pyserial`, Arduino C++ (`MFRC522`), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-11-labgate-faz1-kiosk-design.md`

> **Ortam Notu:** Çalışma dizininde `.git` deposu bulunmadığından adımlarda git commit yerine her görev sonunda tam test doğrulaması kontrol noktası olarak kullanılır. Test komutları `%USERPROFILE%\miniforge3\envs\kiosk-face\python.exe` ile (`Library\bin` `PATH`'e ekli olarak) çalıştırılır.

---

## Global Constraints

- Tüm arayüz metinleri, hata iletileri ve CSV başlıkları Türkçe (UTF-8) olmalıdır.
- Ham kamera görüntüleri hiçbir koşulda diske yazılmaz; yalnızca 128 boyutlu yüz vektörleri Windows DPAPI ile şifrelenerek `Users.Face_Encoding` sütununda saklanır.
- Fiziksel `AccessGranted = 1` ve ESP32'ye `ALLOW` komutu yalnızca `verified is True` VE `config.hardware_access_enabled is True` VE `source == 'uart'` iken verilir; `virtual_uart`, `manual` ve `simulator` kaynakları daima `AccessGranted = 0` kalır.
- Gerçek doğrulamalar (`uart`, `virtual_uart`, `manual`) `AccessLogs.IsSimulation = 0`, simülatör `IsSimulation = 1` kaydeder.
- 13 standart durum/hata kodu (`ESLESTI`, `ESLESMEDI`, `KAMERA_HATASI`, `YUZ_BULUNAMADI`, `COKLU_YUZ`, `KAYITLI_VERI_YOK`, `ZAMAN_ASIMI`, `CANLILIK_BASARISIZ`, `KART_KAYITLI_DEGIL`, `YETKI_YOK`, `DENEME_LIMITI`, `SIMULASYON`, `SISTEM_HATASI`) tüm katmanlarda birebir aynı adlarla kullanılır.
- Her belirsiz, eksik, bozuk veya zaman aşımına uğrayan durumda sistem *fail-closed* davranır (erişim reddedilir, yoklama yazılmaz, `DENY` komutu üretilir).
- Mevcut `app_data/desktop.db` yükseltmesinde anahtar, kullanıcılar, şifreli yüz blob'ları ve geçmiş kayıtlar kayıpsız korunur ve geçiş öncesi otomatik SQLite yedeği alınır.

## Review Focus

1. **Kablo tak/çıkar sırasında ESP32'den gelen bozuk UTF-8 baytları veya satır sonu olmayan yarım seri paketler:** `hardware_bridge.py` çökmeden geçersiz satırı yoksaymalı ve doğrulama tetiklememeli (Task 2 `test_hardware.py` ile sabitlenir).
2. **Eski v0 `desktop.db` dosyasının v2'ye geçip ikinci kez açılması (idempotency):** İlk açılışta tek yedek almalı, anahtar/yüz/log verilerini koruyup `RetentionUntil` doldurmalı; ikinci açılışta yeni yedek veya şema hatası üretmemeli (Task 1 `test_storage.py` ile sabitlenir).
3. **`RetentionUntil` süresi dolmuş öğrencinin kart okutması:** Yönetici henüz `purge_expired_biometrics` çalıştırmamış olsa bile doğrulama `KAYITLI_VERI_YOK` ile fail-closed reddedilmeli ve yoklama yazılmamalı (Task 1 `test_storage.py` ile sabitlenir).
4. **Aktif bir yüz doğrulaması sürerken ikinci bir RFID kartın okutulması:** İkinci kart yoksayılmalı, paralel worker çağrısı açılmamalı ve iki öğrencinin UID/sonucu birbirine karışmamalı (Task 6 `test_e2e.py` ile sabitlenir).
5. **Kalıcı `face_worker.py` daemon'ının doğrulama ortasında çökmesi, bozuk/NaN JSON döndürmesi veya zaman aşımına girmesi:** Ana arayüz çökmemeli, işlem `KAMERA_HATASI`/`ZAMAN_ASIMI` ile reddedilip `DENY` gönderilmeli ve daemon bir sonraki öğrenci için otomatik yeniden başlatılmalı (Task 3 `test_worker.py` ve Task 6 `test_e2e.py` ile sabitlenir).

---

## Dosya Yapısı

- **Oluşturulacaklar:**
  - `error_codes.py` — 13 standart kod sabiti, Türkçe açıklamalar ve eski İngilizce kodlardan standart koda eşleme.
  - `attempt_limiter.py` — Kart UID başına ardışık başarısız deneme sayacı ve geçici kilitleme (`AttemptTracker`).
  - `hardware_bridge.py` — UART protokol ayrıştırıcı/biçimleyici, çift USB destekli `SerialHardwareWorker(QThread)` ve `VirtualHardwareController`.
  - `firmware/labgate_esp32s3/labgate_esp32s3.ino` ve `firmware/labgate_esp32s3/README.md` — Hazır ESP32-S3 + MFRC522 + LED firmware ve kurulum kılavuzu.
  - `ui_styles.py` — QSS koyu tema, yardımcı widget fonksiyonları ve KVKK aydınlatma metni sabiti.
  - `calibrate_face.py` — T1–T9 çevrimdışı manifest ve canlı kamera kalibrasyon/FAR/FRR CLI aracı.
  - `test_hardware.py`, `test_calibrate.py`, `test_e2e.py` — Yeni birim ve offscreen PyQt6 E2E test paketleri.
- **Güncellenecekler:**
  - `storage.py`, `face_worker.py`, `app.py`
  - `test_storage.py`, `test_attendance.py`, `test_worker.py`
  - `requirements-desktop.txt`, `Baslat.bat`, `README.md`, `TEST-SONUCLARI.md`

---

### Task 1: Standart Hata Kodları ve Veritabanı v2 Katmanı

**Files:**
- Create: `error_codes.py`
- Modify: `storage.py:1-202`
- Modify: `test_storage.py:1-60`
- Modify: `test_attendance.py:1-102`

**Interfaces:**
- Consumes: Yok (temel katman).
- Produces:
  - `error_codes.py`: `CODE_ESLESTI`, `CODE_ESLESMEDI`, `CODE_KAMERA_HATASI`, `CODE_YUZ_BULUNAMADI`, `CODE_COKLU_YUZ`, `CODE_KAYITLI_VERI_YOK`, `CODE_ZAMAN_ASIMI`, `CODE_CANLILIK_BASARISIZ`, `CODE_KART_KAYITLI_DEGIL`, `CODE_YETKI_YOK`, `CODE_DENEME_LIMITI`, `CODE_SIMULASYON`, `CODE_SISTEM_HATASI`, `ALL_CODES: tuple[str, ...]`, `LEGACY_ERROR_MAP: dict[str, str]`, `ERROR_MESSAGES: dict[str, str]`, `map_error_code(raw: str | None) -> str`, `describe_code(code: str) -> str`.
  - `storage.py`: `DEFAULT_CONFIG: dict[str, object]`, `normalize_uid(value: str) -> str`, `valid_vector(v) -> bool`, `Store(path)`:
    - `get_config() -> dict`, `update_config(updates: dict, key: str) -> dict`, `change_key(current_key: str, new_key: str) -> None`
    - `update_user(user_id: int, number: str, name: str, uid: str, authorized: bool, key: str) -> None`
    - `delete_user(user_id: int, key: str) -> None`
    - `enroll(uid: str, vector: list[float], key: str, replace: bool = False, consent_version: str = 'KVKK-v1') -> None`
    - `delete_face(uid: str, key: str) -> None`
    - `is_biometric_expired(user_row) -> bool`, `expired_biometrics() -> list`, `purge_expired_biometrics(key: str) -> int`
    - `update_course(course_id: int, code: str, name: str, teacher: str, key: str) -> None`, `delete_course(course_id: int, key: str) -> None`, `delete_session(session_id: int, key: str) -> None`
    - `log_event(uid: str, status: str, error_code: str, *, distance=None, threshold=None, liveness_passed=None, is_simulation=False, access_granted=False, source='manual') -> int`
    - `finalize_verification(uid: str, matched: bool, session_id: int | None, reference_digest: str, *, distance=None, threshold=None, liveness_passed=None, source='manual', grant_physical_access=False) -> tuple[bool, str, str, bool]` *(returns `(verified, note, error_code, access_granted)`)*
    - `logs(limit=200, offset=0, search='', error_code='', date_from='', date_to='', include_simulation=True) -> list`, `logs_count(...) -> int`
    - `export_attendance(session_id: int, path: str | Path, key: str) -> None`
    - `export_logs(path: str | Path, key: str, **filters) -> None`

- [ ] **Step 1: Write failing tests in `test_storage.py` and update `test_attendance.py` assertions for v2**

Add tests in `test_storage.py` covering:
- `test_v2_migration_idempotent_with_backup`: creates a v0 DB with `Users` (encrypted/raw `Face_Encoding`), `AccessLogs` (`CHECK(AccessGranted=0)`), `Settings`, `Courses`; opens `Store(path)` once (verifies `user_version == 2`, 1 backup file `before-v2-*.db`, `ConsentVersion == 'LEGACY-PRE-V2'`, `RetentionUntil` populated, old key & blob intact); re-opens `Store(path)` a second time (verifies backup count stays 1).
- `test_access_granted_policy_and_is_simulation`: verifies `finalize_verification(..., source='uart', grant_physical_access=True)` sets `IsSimulation == 0`, `AccessGranted == 1`, `ErrorCode == 'ESLESTI'`, records `Distance` and `Threshold`; verifies `source='virtual_uart'` and `source='manual'` keep `AccessGranted == 0` and `IsSimulation == 0` even when `grant_physical_access=True`; verifies `store.log(...)` sets `IsSimulation == 1`, `AccessGranted == 0`, `ErrorCode == 'SIMULASYON'`.
- `test_kvkk_retention_expiry_blocks_verification_and_purge`: sets `Users.RetentionUntil` to a past UTC timestamp; asserts `is_biometric_expired` is `True`, `finalize_verification` returns `(False, ..., 'KAYITLI_VERI_YOK', False)` and marks 0 attendance; asserts `purge_expired_biometrics(self.key)` clears `Face_Encoding`, returns `1`, and fails with wrong key.
- `test_user_and_course_crud_and_session_delete`: tests `update_user` (new RFID UID), `delete_user` (preserves historical `SessionRoster` while removing user and `CourseMembers`), `update_course`, `delete_course` (blocks if sessions exist, succeeds if none), `delete_session` (blocks open session, deletes closed session).
- `test_config_validation_and_change_key`: tests `get_config()` defaults (`threshold=0.5`, `timeout_sec=15`, `liveness_enabled=True`, `max_failed_attempts=3`, `lockout_seconds=60`, `kiosk_reset_seconds=5`, `retention_days=180`), rejects out-of-range values (`threshold=0.9`), and verifies `change_key` invalidates old key and activates new key.
- `test_filtered_logs_and_keyed_exports`: verifies `logs(search=..., error_code=..., include_simulation=False)` filtering, `export_logs(path, self.key)` UTF-8 BOM + CSV injection safety, and wrong-key rejection for `export_attendance` and `export_logs`.

Update `test_attendance.py`: adapt `finalize_verification` tuple unpacking (`ok, note, code, granted = ...`), pass `self.key` to `export_attendance`, and assert `IsSimulation == 0` on real verifications.

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_storage test_attendance -v
```
Expected: FAIL (missing `error_codes`, missing v2 methods/return tuple).

- [ ] **Step 3: Implement `error_codes.py` and upgrade `storage.py`**

- Create `error_codes.py` with all 13 codes from Global Constraints, `LEGACY_ERROR_MAP` (mapping `no_face -> YUZ_BULUNAMADI`, `multiple_faces -> COKLU_YUZ`, `camera_unavailable/capture_failed -> KAMERA_HATASI`, `timeout -> ZAMAN_ASIMI`, `liveness_failed -> CANLILIK_BASARISIZ`, etc.), and clear Turkish `ERROR_MESSAGES`.
- Update `storage.py`:
  - Enable `PRAGMA foreign_keys=ON` and `PRAGMA secure_delete=ON` on every connect.
  - Implement `_migrate()` using `PRAGMA user_version`: if existing tables present and `user_version < 2`, take `before-v2-<timestamp>.db` backup via `self.db.backup()`, rebuild `AccessLogs`, `CourseMembers`, `SessionRoster`, `Attendance` inside a transaction with `PRAGMA foreign_keys=OFF` around table swaps, add `Users` KVKK columns, backfill existing non-null `Face_Encoding` rows (`EnrolledAt=now`, `RetentionUntil=now+180d`, `ConsentVersion='LEGACY-PRE-V2'`), create indexes, and set `PRAGMA user_version = 2`.
  - Implement all new CRUD, config, KVKK retention/VACUUM, `change_key`, filtered `logs`, `export_logs`, keyed `export_attendance`, and 4-tuple `finalize_verification` enforcing the strict `source == 'uart'` rule for `AccessGranted = 1`.

- [ ] **Step 4: Run `test_storage.py` and `test_attendance.py` to verify all pass**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_storage test_attendance -v
```
Expected: All tests PASS (`OK`).

---

### Task 2: Deneme Sınırı, USB-UART Köprüsü ve ESP32-S3 Firmware

**Files:**
- Create: `attempt_limiter.py`
- Create: `hardware_bridge.py`
- Create: `firmware/labgate_esp32s3/labgate_esp32s3.ino`
- Create: `firmware/labgate_esp32s3/README.md`
- Create: `test_hardware.py`

**Interfaces:**
- Consumes: `storage.normalize_uid`.
- Produces:
  - `attempt_limiter.py`: `AttemptTracker(max_failures: int = 3, lockout_seconds: int = 60, clock=time.monotonic)`:
    - `configure(max_failures: int, lockout_seconds: int) -> None`
    - `remaining_lockout(uid: str) -> float` (`0.0` if not locked)
    - `record_failure(uid: str) -> tuple[bool, float]` *(returns `(locked_now, remaining_seconds)`)*
    - `record_success(uid: str) -> None`
    - `reset(uid: str | None = None) -> None`
  - `hardware_bridge.py`:
    - `PREFERRED_VIDS = (0x303A, 0x10C4, 0x1A86, 0x0403)`
    - `parse_serial_line(raw: bytes | str) -> dict | None` *(returns `{"type":"uid","uid":...}` | `{"type":"ready","info":...}` | `{"type":"pong","info":...}` | `{"type":"err","code":...}` | `None`)*
    - `format_led_command(kind: str, duration_ms: int = 3000) -> bytes` *(`kind` in `ALLOW|DENY|BUSY|PING|RESET`; clamps `duration_ms` to `500..10000`)*
    - `list_serial_ports() -> list[dict]` *(sorted with `PREFERRED_VIDS` first)*
    - `SerialHardwareWorker(QThread)`: signals `card_scanned(str, str)`, `status_changed(str, str)`, `device_error(str)`; methods `set_port(port: str, baud: int = 115200)`, `send_command(kind: str, duration_ms: int = 3000) -> bool`, `request_ping()`, `stop()`.
    - `VirtualHardwareController(QObject)`: signals `card_scanned(str, str)`, `led_changed(str, int)`; methods `tap_card(uid: str) -> str`, `set_led(kind: str, duration_ms: int = 3000)`.

- [ ] **Step 1: Install `pyserial` into `kiosk-face` conda environment**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m pip install pyserial
```
Expected: `pyserial` installed and `import serial` succeeds.

- [ ] **Step 2: Write failing tests in `test_hardware.py`**

Include tests:
- `test_parse_valid_and_corrupted_lines`: verifies `UID:a1:b2:c3:d4\r\n` -> `{"type":"uid","uid":"A1B2C3D4"}`, `READY:LABGATE_ESP32S3:v1`, `PONG:LABGATE_ESP32S3:v1`, `ERR:RC522_FAIL`; verifies invalid UTF-8 bytes `b"\xff\xfeUID:A1B2C3D4"`, invalid UID `UID:ZZZZ`, partial garbage, and empty lines safely return `None` without raising.
- `test_format_led_command_clamping`: verifies `ALLOW:3000\n`, `DENY:500\n` (clamped from `100`), `ALLOW:10000\n` (clamped from `99999`), `BUSY\n`, `PING\n`, `RESET\n`, and rejects unknown commands with `ValueError`.
- `test_attempt_tracker_lockout_and_reset`: uses injected monotonic clock; verifies 2 failures do not lock, 3rd failure locks for `60s`, lockout expires after `60s`, and `record_success` clears failure counter.
- `test_virtual_hardware_controller`: verifies `tap_card('a1b2c3d4')` emits `('A1B2C3D4', 'virtual_uart')` and `set_led('ALLOW', 3000)` emits `('ALLOW', 3000)`.
- `test_serial_handshake_with_mock_port`: exercises the serial handshake helper with a fake serial port object emitting `READY:LABGATE_ESP32S3:v1\n` or responding `PONG:LABGATE_ESP32S3:v1\n` to `PING\n` (and verifies `dtr=True` is set on open).

- [ ] **Step 3: Run `test_hardware.py` to verify it fails**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_hardware -v
```
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 4: Implement `attempt_limiter.py`, `hardware_bridge.py`, and ESP32-S3 firmware**

- Implement `attempt_limiter.py`.
- Implement `hardware_bridge.py`: pure `parse_serial_line`, `format_led_command`, `probe_serial_port(serial_factory, device, baud, timeout=2.0)` (handles both native USB-CDC with `DTR=True` and CP2102/CH340 reset boot wait + `PING` retries), `SerialHardwareWorker(QThread)` with thread-safe command queue and 3s auto-reconnect, and `VirtualHardwareController`.
- Create `firmware/labgate_esp32s3/labgate_esp32s3.ino` with clearly documented top `#define` pinout (`PIN_RC522_SS 10`, `PIN_SPI_MOSI 11`, `PIN_SPI_SCK 12`, `PIN_SPI_MISO 13`, `PIN_RC522_RST 9`, `PIN_LED_GREEN 4`, `PIN_LED_RED 5`, `LED_ACTIVE_HIGH true`), `115200` baud, 1500 ms UID debounce, non-blocking `millis()` LED timers, RC522 startup self-check, `READY`/`PONG`/`UID:`/`ERR:` output and `PING`/`BUSY`/`ALLOW:<ms>`/`DENY:<ms>`/`RESET` input.
- Create `firmware/labgate_esp32s3/README.md` explaining Arduino IDE board setup, `MFRC522` library install, Proteus/breadboard pin verification, and Serial Monitor test commands.

- [ ] **Step 5: Run `test_hardware.py` to verify all pass**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_hardware -v
```
Expected: PASS (`OK`).

---

### Task 3: Kalıcı İzole Kamera İşçisi, Kalite Kontrolü ve Göz Kırpma Canlılık Testi

**Files:**
- Modify: `face_worker.py:1-101`
- Modify: `test_worker.py:1-83`

**Interfaces:**
- Consumes: `error_codes.py` (`CODE_*`, `map_error_code`).
- Produces:
  - `face_worker.py`:
    - Pure testable functions:
      - `valid_encoding(values) -> bool`
      - `eye_aspect_ratio(eye_points) -> float`
      - `BlinkDetector(ear_threshold: float = 0.22)` with `update(landmarks_dict) -> tuple[bool, float]` *(returns `(blink_completed, ear)`)*
      - `assess_frame_quality(frame, location, landmarks=None) -> dict` *(returns `{"ok": bool, "brightness": float, "sharpness": float, "faceSize": int, "frontal": bool, "reason": str}`)*
      - `run(operation, request, cv2, recognition, np) -> dict` *(backward-compatible one-shot API, now also includes `"errorCode"`)*
      - `DaemonSession(cv2, recognition, np, emit=None, clock=time.monotonic)` with `handle_command(req: dict) -> dict` supporting `ping`, `preview`, `enroll`, `verify` (with `liveness`, `blinkEar`, `timeoutSec`, streaming `progress` events via `emit`), `shutdown`.
    - CLI entrypoints: `python face_worker.py snapshot|enroll|verify` (one-shot) AND `python face_worker.py daemon` (JSON-Lines persistent loop emitting `{"event":"ready"}` on startup).

- [ ] **Step 1: Add failing tests in `test_worker.py`**

Keep all 12 existing `WorkerTests` passing, and add tests for:
- `test_standard_error_codes_in_one_shot`: verifies `no_face -> YUZ_BULUNAMADI`, `multiple_faces -> COKLU_YUZ`, `camera_unavailable -> KAMERA_HATASI`, match -> `ESLESTI`, mismatch -> `ESLESMEDI`.
- `test_ear_and_blink_detector_live_vs_photo`: feeds synthetic 68-point eye landmark sequences:
  - Open -> Closed -> Open sequence completes blink (`blink_completed == True`).
  - Static open-eye frames (printed/phone photo spoof) never complete blink (`blink_completed == False`).
- `test_quality_checks_reject_dark_blurry_small`: verifies `assess_frame_quality` rejects dark frame (`mean < 45`), blurry uniform frame (`sharpness < 35`), and small face box (`< 80px`), while accepting well-lit textured `120×120` face.
- `test_daemon_verify_liveness_pass_and_spoof_fail`: runs `DaemonSession.handle_command({"id":1,"cmd":"verify",...,"liveness":True,"timeoutSec":1})` with mocked camera frames:
  - Blink sequence + matching vector -> `ok=True, match=True, errorCode="ESLESTI", livenessPassed=True` and emits progress events.
  - Static open eyes (spoof) until timeout -> `ok=False, errorCode="CANLILIK_BASARISIZ", livenessPassed=False`.
  - Multi-face frame mid-verify -> immediate fail-closed `errorCode="COKLU_YUZ"`.
  - No-face frames until timeout -> `errorCode="ZAMAN_ASIMI"`.
- `test_daemon_preview_and_shutdown`: verifies `preview` returns `ok=True`, `image`, `faceCount`, `box`, quality metrics, and `shutdown` releases camera.

- [ ] **Step 2: Run `test_worker.py` to verify new tests fail**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_worker -v
```
Expected: FAIL (`ImportError` on `BlinkDetector`, `DaemonSession`, etc.).

- [ ] **Step 3: Implement quality checks, EAR blink liveness, standard codes, and `DaemonSession` in `face_worker.py`**

- Implement `eye_aspect_ratio` using standard 6-point Euclidean formula, `BlinkDetector` (`WAIT_OPEN -> WAIT_CLOSE -> WAIT_REOPEN -> DONE`), and `assess_frame_quality` (mean gray `45..220`, Laplacian variance `>= 35.0`, min box `80px`, frontal nose/eye symmetry check when landmarks present).
- Update `run()` to include `errorCode` via `map_error_code` while keeping all existing keys intact.
- Implement `DaemonSession` holding a persistent `cv2.VideoCapture` handle (re-opening on index change, releasing on error/shutdown) and `run_daemon()` reading JSON lines from `sys.stdin` and flushing strict JSON lines to `sys.stdout` (all library noise redirected to `sys.stderr`).

- [ ] **Step 4: Run `test_worker.py` to verify all pass**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_worker -v
```
Expected: All tests PASS (`OK`).

---

### Task 4: T1–T9 Kalibrasyon ve Değerlendirme Aracı

**Files:**
- Create: `calibrate_face.py`
- Create: `test_calibrate.py`

**Interfaces:**
- Consumes: `error_codes.py`, `face_worker.py` (`BlinkDetector`, `assess_frame_quality`, `valid_encoding`).
- Produces:
  - `calibrate_face.py`:
    - `SCENARIOS: dict[str, dict]` (exact T1–T9 definitions from Spec Section 5.6)
    - `THRESHOLDS = (0.35, 0.40, 0.45, 0.50, 0.55, 0.60)`
    - `evaluate_records(records: list[dict], thresholds=THRESHOLDS) -> dict` *(computes per-threshold `far`, `frr`, `avg_ms`, `tech_error_rate`, `spoof_reject_rate`, per-scenario accuracy, and recommended threshold minimizing FAR while keeping FRR reasonable)*
    - `format_markdown_report(summary: dict) -> str`
    - `run_manifest(manifest_path: str | Path, output_path: str | Path | None = None) -> dict`
    - CLI: `python calibrate_face.py --manifest path/to/manifest.json [--output report.md]` and `python calibrate_face.py --live [--camera 0] [--output report.md]` (never writes raw camera images to disk).

- [ ] **Step 1: Write failing tests in `test_calibrate.py`**

Test `evaluate_records` and `format_markdown_report` across all 9 scenarios (`T1..T9`):
- T1/T2/T3 genuine distances (`0.38`, `0.46`, `0.52`), T4 impostor distances (`0.48`, `0.62`), T5 `YUZ_BULUNAMADI`, T6 `COKLU_YUZ`, T7 `KAMERA_HATASI`, T8 `KAYITLI_VERI_YOK`, T9 `CANLILIK_BASARISIZ`.
- Assert exact FAR/FRR values at `0.40` (FRR = 2/3, FAR = 0.0) and `0.50` (FRR = 1/3, FAR = 1/2), verify `spoof_reject_rate == 1.0`, verify all `T1..T9` appear in generated Markdown table.

- [ ] **Step 2: Run `test_calibrate.py` to verify it fails**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_calibrate -v
```
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `calibrate_face.py`**

Implement `SCENARIOS`, `evaluate_records`, `format_markdown_report`, `run_manifest` (supports single `image` or multi-frame `frames` for T9 blink test, using `face_recognition` + `BlinkDetector`), and `--live` interactive CLI mode (in-memory capture only, zero disk image writes).

- [ ] **Step 4: Run `test_calibrate.py` to verify it passes**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; & "$k\python.exe" -m unittest test_calibrate -v
```
Expected: PASS (`OK`).

---

### Task 5: İki Modlu Kiosk Çekirdeği — Stiller, Kalıcı İşçi İstemcisi ve Öğrenci Kiosk Ekranı

**Files:**
- Create: `ui_styles.py`
- Modify: `app.py:1-477` (yapılandırılmış İki Modlu `Window` + `FaceWorkerClient` + Kiosk ekranı + Yönetici iskeleti)

**Interfaces:**
- Consumes: `error_codes.py`, `storage.py`, `attempt_limiter.py`, `hardware_bridge.py`, `face_worker.py`.
- Produces:
  - `ui_styles.py`: `KVKK_VERSION = 'KVKK-v1'`, `KVKK_NOTICE_TEXT: str`, `STYLE: str`, `apply_theme(app, root)`, `field(...)`, `button(...)`, `table(...)`, `fill(...)`.
  - `app.py`:
    - `FaceWorkerClient(QObject)`: manages persistent `face_worker.py daemon` `QProcess` with automatic conda `Library\bin` `PATH` + `DLL_SEARCH_MODIFICATION_ENABLE=1`, watchdog timeout (`timeoutSec + 5s`), fail-closed auto-restart, signals `preview_ready(dict)`, `progress_received(dict)`, `command_finished(dict)`, `worker_failed(str, str)`.
    - `Window(QMainWindow)`:
      - `mode` (`'kiosk'` default | `'admin'`)
      - `enter_admin_mode(key=None) -> bool`, `enter_kiosk_mode() -> None`
      - `handle_card_scan(uid: str, source: str) -> None` (enforces single-active verification lock, `AttemptTracker`, retention expiry, `BUSY` -> `FaceWorkerClient.verify` -> `Store.finalize_verification` -> `ALLOW`/`DENY` LED + `kiosk_reset_seconds` auto-clear timer)
      - Full Student Kiosk screen (zero student list / history / CSV exposure, optional virtual test bar shown only when admin enabled virtual test mode, key-protected `closeEvent` in kiosk mode).

- [ ] **Step 1: Create `ui_styles.py`**

Extract existing dark theme styling from `app.py`, add Kiosk mode styling (status banner, large LED indicator badge green/red/idle, alignment frame overlay caption, admin lock bar), helper builders (`field`, `button`, `table`, `fill`), and concise Turkish `KVKK_NOTICE_TEXT` referencing 6698 sayılı KVKK Madde 6.

- [ ] **Step 2: Build `FaceWorkerClient` and Two-Mode `Window` foundation + Student Kiosk Mode in `app.py`**

- Implement `FaceWorkerClient` (with injectable worker runner / start toggle so offscreen E2E tests can inject deterministic mock worker responses cleanly without needing a webcam!).
- Implement `Window(store, *, auto_start_worker=True, auto_start_serial=True)`:
  - Root `QStackedWidget`: index 0 = Student Kiosk Screen, index 1 = Admin Panel Shell (populated with all 5 tabs in Task 6).
  - Student Kiosk Screen: top bar (brand, active course/session pill, hardware status badge, `"Yönetici Girişi"` button), live preview canvas with face bounding box painter overlay, result & guidance card with visual Green/Red LED indicator, `kiosk_reset_seconds` countdown & `clear_kiosk_result()` wiping preview/name/number/UID/state, and toggleable `"Sanal Kart Okut"` bar (only visible when virtual test mode is active).
  - Wire `SerialHardwareWorker` and `VirtualHardwareController` signals into `handle_card_scan(uid, source)`; ensure concurrent card scans while `self.verifying` is active are safely ignored.
  - Enforce key verification in `closeEvent` when in `'kiosk'` mode (bypassable cleanly via programmatic `self._allow_close = True` in tests).

- [ ] **Step 3: Verify `app.py` imports and launches cleanly in offscreen PyQt6**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; $env:QT_QPA_PLATFORM="offscreen"; & "$k\python.exe" -c "import tempfile; from pathlib import Path; from PyQt6.QtWidgets import QApplication; from storage import Store; from app import Window; app=QApplication([]); d=tempfile.TemporaryDirectory(); s=Store(Path(d.name)/'t.db'); s.set_initial_key('12345678901'); w=Window(s, auto_start_worker=False, auto_start_serial=False); assert w.mode=='kiosk'; w._allow_close=True; w.close(); s.close(); d.cleanup(); print('OK')"
```
Expected: `OK`.

---

### Task 6: Şifreli Yönetici Paneli (5 Sekme) ve Uçtan Uca (E2E) Arayüz Testleri

**Files:**
- Modify: `app.py` (5 Yönetici Paneli sekmesi + hareketsizlik otomatik kilidi)
- Create: `test_e2e.py`

**Interfaces:**
- Consumes: `Window` (Task 5), `Store` v2 (Task 1), `VirtualHardwareController` / `SerialHardwareWorker` (Task 2), `FaceWorkerClient` (Task 5).
- Produces:
  - Complete Admin Panel inside `Window`:
    1. **Donanım & Test:** COM port listesi + `AUTO`, `PING` testi, Yeşil/Kırmızı LED test butonları, Sanal UART Kart Okutma (gerçek kamerayla uçtan uca test), ayrı "Sadece Simülasyon (yoklamaya yazmaz)" aracı, Kiosk sanal test çubuğu aç/kapa anahtarı, özet istatistikler.
    2. **Öğrenci & Yüz Kaydı:** Öğrenci ekle, **düzenle** (kayıp RFID UID yenileme), **sil** (KVKK onayıyla), yetki aç/kapa, canlı önizleme + kalite göstergesi + tam KVKK aydınlatma metni diyaloğu + açık rıza onaylı referans kaydet/değiştir/sil.
    3. **Ders & Yoklama:** Ders ekle/düzenle/sil, üye listesi kaydet, oturum aç/kapat, kapalı oturum sil, yoklama tablosu ve **yönetici oturumu + anahtar korumalı CSV dışa aktarma**.
    4. **İşlem Geçmişi:** Arama kutusu (ad/no/UID), hata kodu filtresi (`ALL` + 13 kod), tarih başlangıç/bitiş, simülasyon göster/gizle, sayfalama (`Önceki`/`Sonraki`, sayfa başına 50 kayıt) ve **CSV denetim raporu dışa aktarma**.
    5. **Ayarlar & KVKK:** Tüm `config.*` parametreleri (eşik, zaman aşımı, canlılık + EAR eşiği, deneme limiti + kilit süresi, donanım erişim çıkışı, kamera indeksi, tam ekran, otomatik temizleme süresi, yönetici bekleme süresi, saklama süresi), **"Süresi Dolan Biyometrikleri Temizle"** butonu (mevcut süresi dolan sayacıyla) ve **Yönetim Anahtarı Değiştir** formu.
  - Admin session idle timeout (`config.admin_idle_minutes`) returning automatically to Kiosk Mode + `"Kiosk Ekranına Dön"` button.
  - `test_e2e.py`: reproducible offscreen PyQt6 E2E test suite.

- [ ] **Step 1: Write failing E2E tests in `test_e2e.py`**

Use `QT_QPA_PLATFORM=offscreen` and a fake/injected worker response driver on `Window(store, auto_start_worker=False, auto_start_serial=False)`:
- `test_kiosk_default_lock_and_admin_auth`: window opens in `'kiosk'` mode, admin stack hidden; wrong key keeps kiosk locked; correct key enters `'admin'` mode; `enter_kiosk_mode()` returns to `'kiosk'` and clears active admin session key; `export_csv` cannot succeed without active verified admin key.
- `test_virtual_uart_verify_marks_attendance_and_auto_clears`: opens course + session; triggers `virtual_uart` tap -> mocked match result (`distance=0.32, livenessPassed=True`) -> asserts attendance marked (`1/1`), `AccessLogs.IsSimulation == 0`, `AccessLogs.AccessGranted == 0`, `ErrorCode == 'ESLESTI'`, virtual LED `'ALLOW'`; triggers `clear_kiosk_result()` -> asserts previous student name/number/pixmap cleared from kiosk labels.
- `test_physical_uart_grants_access_and_sends_allow`: triggers `source='uart'` card scan with `hardware_access_enabled=True` -> asserts `AccessLogs.AccessGranted == 1`, `IsSimulation == 0`, and hardware command `'ALLOW:3000'` sent.
- `test_concurrent_card_scan_ignored_while_verifying`: starts verification for student A, injects card scan for student B while `self.verifying` is `True` -> asserts B is ignored and A's completion records only A.
- `test_repeated_failures_trigger_deneme_limiti`: injects 3 failed verifications -> asserts 4th scan is immediately rejected with `DENEME_LIMITI` and `DENY` without invoking worker.
- `test_worker_crash_or_corrupt_result_fails_closed`: injects NaN distance / worker crash -> asserts 0 attendance marked, `DENY` sent, error logged (`KAMERA_HATASI` / `SISTEM_HATASI`), window remains responsive.
- `test_simulation_never_marks_attendance_and_csv_export`: runs simulator in Admin Panel -> asserts 0 attendance; exports attendance CSV & logs CSV with verified admin key -> asserts UTF-8 BOM, Turkish headers, and formula sanitization.
- `test_student_crud_and_kvkk_purge_ui`: updates student RFID UID, deletes expired face via purge action, verifies UI tables refresh accurately.

- [ ] **Step 2: Run `test_e2e.py` to verify it fails**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; $env:QT_QPA_PLATFORM="offscreen"; & "$k\python.exe" -m unittest test_e2e -v
```
Expected: FAIL (missing Admin Panel widgets/handlers).

- [ ] **Step 3: Implement all 5 Admin Panel tabs, idle timer, and handlers in `app.py`**

Keep `self._admin_key` in memory only while in `'admin'` mode (wiped immediately on `enter_kiosk_mode()` or idle timeout), wire all 5 tabs cleanly to `Store` v2, `SerialHardwareWorker`, `VirtualHardwareController`, and `FaceWorkerClient`.

- [ ] **Step 4: Run `test_e2e.py` to verify all E2E scenarios pass**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; $env:QT_QPA_PLATFORM="offscreen"; & "$k\python.exe" -m unittest test_e2e -v
```
Expected: All E2E tests PASS (`OK`).

---

### Task 7: Kurulum Betikleri, Bağımlılıklar, Dokümantasyon ve Tam Doğrulama

**Files:**
- Modify: `requirements-desktop.txt:1-2`
- Modify: `Baslat.bat:1-14`
- Modify: `README.md:1-100`
- Modify: `TEST-SONUCLARI.md:1-14`

**Interfaces:**
- Consumes: Tüm önceki görevler.
- Produces: Güncel kurulum dosyaları, esnek başlatıcı, güncel Türkçe dokümantasyon ve doğrulanmış tam test raporu.

- [ ] **Step 1: Update `requirements-desktop.txt` and `Baslat.bat`**

- `requirements-desktop.txt`: List `PyQt6==6.8.1`, `PyQt6-Qt6==6.8.2`, `pyserial>=3.5`, `numpy`, `opencv-python`, `dlib`, `face_recognition` (with brief comment noting conda-forge `dlib` installation on Windows).
- `Baslat.bat`: Auto-detect `kiosk-face` under `miniforge3`, `miniconda3`, `anaconda3` (`%USERPROFILE%` and `%LOCALAPPDATA%`), falling back to local `.venv\Scripts\python.exe` or `python` in `PATH`; configure `Library\bin` in `PATH` and `DLL_SEARCH_MODIFICATION_ENABLE=1` automatically.

- [ ] **Step 2: Update `README.md` and `TEST-SONUCLARI.md`**

- `README.md`: Remove old hardcoded Codex path; document Two-Mode Kiosk usage, ESP32-S3 USB-UART plug-and-play setup (`firmware/labgate_esp32s3`), virtual hardware pre-testing, live camera + EAR blink liveness, KVKK retention/consent, T1–T9 `calibrate_face.py`, vector format note (DPAPI-encrypted JSON vs 1024-byte runtime float64), and Faz 2 Firebase plan note.
- `TEST-SONUCLARI.md`: Record actual fresh test counts and verified results from running the complete suite (`test_storage`, `test_attendance`, `test_worker`, `test_hardware`, `test_calibrate`, `test_e2e`), honestly noting physical ESP32/RC522/camera hardware verification remains pending until hardware arrives.

- [ ] **Step 3: Run the ENTIRE test suite + live environment sanity check**

Run:
```powershell
$k = "$env:USERPROFILE\miniforge3\envs\kiosk-face"; $env:PATH = "$k;$k\Library\bin;$k\Scripts;$env:PATH"; $env:CONDA_PREFIX = $k; $env:DLL_SEARCH_MODIFICATION_ENABLE = "1"; $env:QT_QPA_PLATFORM = "offscreen"; & "$k\python.exe" -m unittest discover -p "test_*.py" -v
```
Expected: Every single test across all 6 test files PASSES (`OK`, 0 failures, 0 errors).

- [ ] **Step 4: Verify existing `app_data/desktop.db` migration safety on a temporary copy**

Run a read-only copy test (copy `app_data/desktop.db` into `tempfile`, open with `Store`, verify all existing users/face blobs/logs/settings survive v2 upgrade and backup is created, without mutating live `app_data/desktop.db` unexpectedly).
Expected: `MIGRATION_COPY_OK`.

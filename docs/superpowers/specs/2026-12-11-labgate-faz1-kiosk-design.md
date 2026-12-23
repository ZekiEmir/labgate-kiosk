# LabGate Faz 1 Tasarım Dokümanı: Tam Kiosk, USB-UART Donanım Hazırlığı, Canlı Doğrulama ve KVKK Güvenliği

**Tarih:** 2026-12-11  
**Kapsam:** Faz 1 (Yerel Masaüstü Kiosk + ESP32-S3 Donanım Hazırlığı + Görüntü İşleme + Güvenlik/KVKK + Testler)  
**Sonraki Ayrı Faz (Kapsam Dışı):** Faz 2 — Çevrimdışı Öncelikli (Offline-First) Firebase Firestore Eşitleme Katmanı (yalnızca ders/yoklama/erişim özeti; `Face_Encoding` buluta çıkmaz).

---

## 1. Amaç ve Neden

LabGate, üniversite laboratuvarlarında RFID kartı ile 1:1 yüz doğrulamasını birleştirerek başkasının kartıyla yetkisiz girişi önlemeyi ve ders yoklamalarını otomatize etmeyi amaçlayan düşük maliyetli bir Çift Faktörlü Doğrulama (MFA) Kioskudur.

Elektrik-Elektronik ekibi ESP32-S3, MFRC522 RFID okuyucu ve kırmızı/yeşil LED donanımını henüz tedarik/montaj aşamasında tutmaktadır. Bu fazın amacı; yazılım tarafındaki tüm eksikleri, güvenlik/KVKK açıklarını, görüntü işleme sınırlılıklarını ve donanım haberleşme katmanını şimdiden eksiksiz hazırlayarak **donanım kurulduğu anda USB kablosunu takıp doğrudan çalıştırılabilir (tak-çalıştır)** bir sistem elde etmektir.

---

## 2. Hedefler, Kapsam Dışı (Non-Goals) ve Kaçınılması Gerekenler (Anti-Goals)

### Hedefler
- **İki Modlu Kiosk Deneyimi:** Açılışta tam ekran, öğrenciye dönük, sade ve veri sızdırmayan Kiosk Ekranı; yönetim anahtarıyla erişilen ayrı Yönetici Paneli.
- **Tak-Çalıştır USB-UART Donanım Hazırlığı:** ESP32-S3 ile 115200 baud seri port haberleşmesi (`UID` alımı, `ALLOW`/`DENY` LED komutları, otomatik COM port keşfi ve kopma sonrası yeniden bağlanma), Proteus şemasına uyumlu hazır `.ino` firmware ve fiziksel donanım gelene kadar birebir aynı akışı doğrulayan Sanal Donanım Sürücüsü.
- **Hızlı Canlı Kamera, Kalite Kontrolü ve Göz Kırpma Canlılık Testi:** Kalıcı çalışan izole `face_worker.py` süreciyle canlı önizleme, tek seferlik model yükleme, 7+ standart hata kodu, yapılandırılabilir eşik, Öklid mesafesi kaydı, göz kırpma (EAR) canlılık testi ve kart başına deneme sınırı.
- **KVKK Madde 6 Uyumu ve Tam Veri Yönetimi:** Açık rıza metni ve zaman damgası kaydı, saklama süresi takibi ve süresi dolan biyometrik verilerin temizlenmesi (`PRAGMA secure_delete=ON` + `VACUUM`), doğrulama sonrası öğrenci bilgisinin/görüntüsünün ekrandan otomatik silinmesi, şifreli CSV/denetim erişimi, tam öğrenci/ders CRUD ve filtreli işlem geçmişi.
- **Veritabanı ve Test Doğruluğu:** `AccessLogs.IsSimulation` hatasının giderilmesi, `AccessGranted` kilidinin kontrollü açılması, mevcut `app_data/desktop.db` dosyalarının kayıpsız sürüm yükseltmesi, T1–T9 kalibrasyon aracı ve depoda tekrarlanabilir E2E arayüz testleri.

### Kapsam Dışı (Non-Goals)
- Firebase Firestore bulut bağlantısı ve `firestore.rules` (Faz 2'ye bırakıldı; Faz 1'de yalnızca `SyncedAt` hazırlık sütunu eklenir).
- Okulun resmî Öğrenci Bilgi Sistemi (OBS) entegrasyonu.
- Fiziksel elektromanyetik kapı kilidi/röle devresi (mevcut donanım prototipinde geçiş onayı/reddi Yeşil/Kırmızı LED ile gösterilir; röle ileride `PIN_LED_GREEN` veya ek çıkışla sürülebilir).
- Çoklu öğretmen/rol hesabı altyapısı (tek yerel yönetim anahtarı + anahtar değiştirme ile ilerlenir; rol ayrımı gerekirse Faz 2'de eklenir).
- Derin öğrenme tabanlı harici anti-spoofing (3D derinlik/IR) modelleri (ek ağır GPU/model bağımlılığı olmadan 68-nokta dlib göz kırpma EAR canlılık kontrolü yeterlidir).

### Kaçınılması Gerekenler (Anti-Goals)
- Ağ kesildiğinde kapı doğrulamasının veya yoklamanın durması (sistem tamamen yerel ve çevrimdışı çalışmaya devam etmeli).
- Ham öğrenci kamera fotoğraflarının diske yazılması veya biyometrik vektörlerin düz metin/şifresiz saklanması.
- Yönetici anahtarı girilmeden kiosk ekranından öğrenci listesi, kart UID'si, işlem geçmişi veya CSV verisi görülebilmesi.
- Kamera sürücüsü veya dlib hatasında ana PyQt6 arayüzünün çökmesi ya da belirsiz durumda erişim verilmesi (*fail-open*).

---

## 3. Mimari Yaklaşımlar ve Seçim

Faz 1 için üç yaklaşım değerlendirildi:

| Yaklaşım | Özet | Ödün / Risk | Durum |
|---|---|---|---|
| **Yaklaşım 1: Modüler Çekirdek + Kalıcı İzole Kamera İşçisi** | `face_worker.py` uygulama boyunca açık kalan izole `QProcess` (JSON-Lines) olur; `hardware_bridge.py` ayrı `QThread` ile UART'ı yönetir; `storage.py` v2 şema + CRUD sunar; `app.py` İki Modlu Kiosk'a geçer. | Kalıcı alt süreç için watchdog ve yeniden başlatma protokolü gerekir; ancak hem hız/canlılık hem çökme izolasyonu korunur. | **Seçildi (Kullanıcı onayı)** |
| **Yaklaşım 2: Tek Süreçli (`QThread`) Kamera Mimarisi** | OpenCV ve `dlib` doğrudan `app.py` içinde thread olarak çalışır. | Kamera sürücüsü veya CUDA/dlib C++ katmanı kilitlenirse tüm kiosk çöker; rapordaki izole işçi ilkesini bozar. | Elendi |
| **Yaklaşım 3: Mevcut Tek-Seferlik `face_worker.py`** | Her doğrulamada yeni alt süreç açılmaya devam edilir. | Canlı önizleme ve akıcı göz kırpma testi yapılamaz; her doğrulamada ~1,6 sn import + kamera açılış gecikmesi kapıda kuyruk yaratır. | Elendi |

---

## 4. Kullanıcı Tarafından Belirlenen Kararlar ve Tasarım Önerileri

### Kullanıcının Doğrudan Belirledikleri
- **Donanım Haberleşmesi:** USB Seri Port (UART).
- **Arayüz Modeli:** İki Modlu Kiosk (açılışta tam ekran Öğrenci Kiosk Ekranı, şifreli Yönetici Paneli).
- **Mimari:** Yaklaşım 1 (Kalıcı İzole Kamera İşçisi + Modüler Çekirdek).
- **Faz Sıralaması:** Önce Faz 1 (yerel tam yazılım + donanım hazırlığı), sonra Faz 2 (offline-first Firebase eşitleme).

### Tasarım Tarafında Önerilen ve Sabitlenen Teknik Kararlar (Geliştirici / Mühendislik Çağrıları)
- **Seri Protokol:** 115200 baud, 8N1, UTF-8, `\n` sonlandırmalı metin komutları.
- **Vektör Depolama Biçimi:** Mevcut `app_data/desktop.db` ile geriye dönük uyumluluk için `Users.Face_Encoding` Windows DPAPI ile şifrelenmiş JSON (128 sonlu `float`) olarak kalır; bellek içinde `np.float64` (`128 × 8 = 1024 bayt`) vektöre dönüştürülerek işlenir.
- **Canlılık Yöntemi:** Mevcut `face_recognition` (dlib 68-nokta yüz işaretleri) ile Eye Aspect Ratio (EAR) göz kırpma algılama (ek kütüphane gerektirmez, ayarlardan açılıp kapatılabilir).
- **Deneme Sınırı:** Bellek içi kart başına sayaç (varsayılan: ardışık 3 başarısız deneme → 60 saniye bekleme).
- **Kiosk Otomatik Temizleme:** Doğrulama sonrası sonuç ve fotoğraf 5 saniye gösterilip otomatik sıfırlanır (ayarlardan değiştirilebilir).

---

## 5. Detaylı Modül Tasarımı

### 5.1. Veritabanı ve Veri Katmanı (`storage.py`)

#### Şema Sürümleme ve Güvenli Geçiş
- Her bağlantıda `PRAGMA foreign_keys = ON` ve `PRAGMA secure_delete = ON` etkinleştirilir.
- Şema sürümü `PRAGMA user_version` ile izlenir (mevcut DB'ler `0`, yeni şema `2`).
- Sürüm `0 -> 2` geçişinden önce `sqlite3.Connection.backup()` ile `app_data/before-v2-<YYYYMMDD-HHMMSS-ffffff>.db` yedeği alınır. Eski `Users`, `Settings` (mevcut yönetim anahtarı), şifreli `Face_Encoding`, `Courses`, `CourseMembers`, `Sessions`, `SessionRoster`, `Attendance` ve `AccessLogs` kayıtları kayıpsız taşınır.

#### Tablo Değişiklikleri (Sürüm 2)
1. **`Users` (eklenen sütunlar):**
   - `ConsentAt TEXT` — KVKK açık rıza zaman damgası (UTC ISO-8601).
   - `ConsentVersion TEXT` — Onaylanan aydınlatma metni sürümü (örn. `'KVKK-v1'`).
   - `EnrolledAt TEXT` — Referans yüz vektörünün oluşturulma/güncellenme zamanı (UTC ISO-8601).
   - `RetentionUntil TEXT` — Saklama süresi bitiş tarihi (`EnrolledAt + retention_days`).
   - **Geçiş ve Saklama Politikası (Mühendislik Kararı):**
     - `0 -> 2` geçişinde mevcut şifreli `Face_Encoding` kaydı bulunan kullanıcılar kilitlenmeden çalışmaya devam eder; `EnrolledAt = migration_utc`, `RetentionUntil = migration_utc + 180 gün`, `ConsentAt = NULL`, `ConsentVersion = 'LEGACY-PRE-V2'` olarak doldurulur.
     - Bir kullanıcının `RetentionUntil` tarihi geçtiyse doğrulama *fail-closed* olarak reddedilir (`ErrorCode = 'KAYITLI_VERI_YOK'`, açıklama: *"Biyometrik veri saklama süresi doldu; yeniden yüz kaydı gerekir"*) ve Yönetici Panelinde temizlik uyarısı gösterilir; anahtarsız otomatik silme yapılmaz, silme yalnızca `purge_expired_biometrics(key)` ile gerçekleşir.
     - `config.retention_days` ayarı sonradan değiştirildiğinde yeni/güncellenen kayıtlara uygulanır; geçmiş kayıtların rıza süresi geriye dönük değiştirilmez.
2. **`AccessLogs` (v2'de yeniden oluşturularak `CHECK(AccessGranted=0)` kaldırılır):**
   - `LogId INTEGER PRIMARY KEY`
   - `UserId INTEGER REFERENCES Users(Id) ON DELETE SET NULL`
   - `Kart_UID TEXT NOT NULL`
   - `Giris_Zamani TEXT NOT NULL`
   - `Durum TEXT NOT NULL`
   - `ErrorCode TEXT NOT NULL DEFAULT ''`
   - `Distance REAL` (hesaplanan Öklid mesafesi; kamera aşamasına gelinmediyse `NULL`)
   - `Threshold REAL` (kullanılan eşik değeri; `NULL` olabilir)
   - `LivenessPassed INTEGER` (`NULL` uygulanmadı/kapalı, `0` başarısız, `1` geçti)
   - `IsSimulation INTEGER NOT NULL DEFAULT 0` (yalnızca simülatör `1`, gerçek doğrulamalar `0`)
   - `AccessGranted INTEGER NOT NULL DEFAULT 0 CHECK(AccessGranted IN (0, 1))`
   - `Source TEXT NOT NULL DEFAULT 'manual'` (`'uart'`, `'virtual_uart'`, `'manual'`, `'simulator'`)
   - `SyncedAt TEXT` (Faz 2 Firebase hazırlık sütunu; Faz 1'de `NULL`)
   - Performans indeksleri: `AccessLogs(Giris_Zamani DESC)`, `AccessLogs(ErrorCode)`, `AccessLogs(Kart_UID)`.
3. **`SessionRoster` (v2'de `UserId` sütunu yumuşak referans olarak tutulur):**
   - `SessionRoster(SessionId INTEGER REFERENCES Sessions(Id) ON DELETE CASCADE, UserId INTEGER NOT NULL, OgrenciNo TEXT NOT NULL, AdSoyad TEXT NOT NULL, PRIMARY KEY(SessionId, UserId))`
   - Böylece bir öğrenci KVKK kapsamında `Users` tablosundan kalıcı olarak silindiğinde geçmiş dönem yoklama tutanakları bozulmaz (isteğe bağlı olarak isim anonimleştirme yapılmaz; geçmiş resmi yoklama kaydı korunur, aktif öğrenci ve biyometrik vektörü silinir).
   - `CourseMembers` tablosunda `UserId REFERENCES Users(Id) ON DELETE CASCADE` ve `CourseId REFERENCES Courses(Id) ON DELETE CASCADE` uygulanır.
4. **`Settings` Yapılandırma Anahtarları (varsayılan değerleriyle):**
   - `admin`: PBKDF2-HMAC-SHA256 (300.000 iterasyon, 16 bayt tuz) — mevcut format korunur.
   - `config.threshold`: `0.50` (`0.25 <= x <= 0.60`)
   - `config.timeout_sec`: `15` (`5 <= x <= 30`)
   - `config.liveness_enabled`: `true`
   - `config.blink_ear_threshold`: `0.22` (`0.15 <= x <= 0.30`)
   - `config.max_failed_attempts`: `3` (`1 <= x <= 10`)
   - `config.lockout_seconds`: `60` (`10 <= x <= 600`)
   - `config.camera_index`: `0` (`0 <= x <= 10`)
   - `config.uart_port`: `'AUTO'`
   - `config.uart_baud`: `115200`
   - `config.hardware_access_enabled`: `true` (`false` yapılırsa doğrulama yalnız yoklama/test için çalışır, `AccessGranted` `0` kalır)
   - `config.kiosk_reset_seconds`: `5` (`2 <= x <= 30`)
   - `config.retention_days`: `180` (`1 <= x <= 730`)
   - `config.kiosk_fullscreen`: `true`
   - `config.admin_idle_minutes`: `10` (`1 <= x <= 60`)

#### Yeni / Güncellenen `Store` Metotları
- `get_config()` / `update_config(updates: dict, key: str)` (tüm değerleri katı aralık kontrolüyle doğrular).
- `change_key(current_key: str, new_key: str)` (mevcut anahtarı doğrular, yeni anahtar en az 11 karakter olmalı).
- `update_user(user_id, number, name, uid, authorized, key)` (kayıp RFID kart UID değişimi ve bilgi düzeltme).
- `delete_user(user_id, key)` (biyometrik veriyi sıfırlar, `CourseMembers` temizler, `Users` kaydını siler, `VACUUM` çalıştırır).
- `enroll(uid, vector, key, replace=False, consent_version='KVKK-v1')` (`ConsentAt`, `ConsentVersion`, `EnrolledAt`, `RetentionUntil` yazar).
- `delete_face(uid, key)` (`Face_Encoding`, `EnrolledAt`, `RetentionUntil` alanlarını `NULL` yapar ve `VACUUM` çalıştırır).
- `expired_biometrics()` ve `purge_expired_biometrics(key)` (saklama süresi dolmuş biyometrik vektörleri toplu siler ve `VACUUM` çalıştırır).
- `update_course(course_id, code, name, teacher, key)` ve `delete_course(course_id, key)` (oturumu olan ders silinemez; net hata verir).
- `delete_session(session_id, key)` (yalnızca kapalı oturum silinebilir; `Attendance` ve `SessionRoster` birlikte silinir).
- `log_event(uid, status, error_code, *, distance=None, threshold=None, liveness_passed=None, is_simulation=False, access_granted=False, source='manual')` (geriye dönük `log(uid, status)` metodu `is_simulation=True, source='simulator', error_code='SIMULASYON'` ile korunur).
- `finalize_verification(uid, matched, session_id, reference_digest, *, distance=None, threshold=None, liveness_passed=None, source='manual', grant_physical_access=False)`:
  - `IsSimulation = 0` yazar!
  - `ErrorCode = 'ESLESTI'` (doğrulandıysa) veya `'ESLESMEDI'` / `'YETKI_YOK'` / `'KART_KAYITLI_DEGIL'` / `'KAYITLI_VERI_YOK'`.
  - **Fiziksel Erişim / `AccessGranted` Politikası (Mühendislik Kararı):** `AccessGranted = 1` **yalnızca** `verified is True` VE `grant_physical_access is True` VE `source == 'uart'` (fiziksel ESP32 RFID kartı okutması) iken yazılır. Klavyeden/sanal testten gelen `source == 'virtual_uart'` veya `source == 'manual'` akışları gerçek kamera doğrulaması ve yoklama kaydı (`IsSimulation = 0`) yapabilir, arayüzde sanal Yeşil LED gösterebilir, fakat `AccessLogs.AccessGranted` daima `0` kalır ve bağlı fiziksel ESP32'ye `ALLOW` komutu göndermez (MFA fiziksel erişim denetim garantisi korunur).
  - `AccessLogs` yazımı ve (varsa açık oturumda) `Attendance` eklenmesi tek atomik `with self.db:` işleminde kalır.
- `logs(limit=200, offset=0, search='', error_code='', date_from='', date_to='', include_simulation=True)` ve `logs_count(...)`.
- `export_attendance(session_id, path, key)` (yönetim anahtarı doğrulaması eklenecek; mevcut imzayla geriye dönük uyumluluk için `key` doğrulaması UI ve store katmanında zorunlu kılınır — **Not:** mevcut `test_attendance.py` çağrısı `export_attendance(sid, path)` şeklinde olduğundan `export_attendance(self, session_id, path, key=None)` yapılıp UI'da anahtar/oturum zorunlu tutulabilir ya da `test_attendance.py` güncellenebilir; güvenlik adına `Store.export_attendance` `key` zorunlu yapılıp testler de yeni imzaya güncellenecek).
- `export_logs(path, key, **filters)` (UTF-8 BOM, `;` ayracı, CSV formül enjeksiyonu temizliği).

---

### 5.2. Standart Durum ve Hata Kodları Sözleşmesi

Rapor Bölüm 3.4'teki 7 zorunlu kod ile ek kiosk güvenlik kodları sistemin tamamında (`face_worker.py`, `storage.py`, `app.py`) ortak kullanılır:

| Kod | Anlamı | Erişim / LED | Yoklama |
|---|---|---|---|
| `ESLESTI` | 1:1 yüz doğrulaması (ve açıksa canlılık) başarılı | Yetki+donanım açıksa `ALLOW` (Yeşil) | Açık oturum + liste üyesi ise `Katıldı` |
| `ESLESMEDI` | Öklid mesafesi eşik değerinin üzerinde | `DENY` (Kırmızı) | Yazılmaz |
| `KAMERA_HATASI` | Kamera açılamadı, kare alınamadı veya işçi kilitlendi | `DENY` (Kırmızı) | Yazılmaz |
| `YUZ_BULUNAMADI` | Karede yüz tespit edilemedi | `DENY` (Kırmızı) | Yazılmaz |
| `COKLU_YUZ` | Karede 2+ yüz algılandı (güvenlik reddi) | `DENY` (Kırmızı) | Yazılmaz |
| `KAYITLI_VERI_YOK` | Kullanıcının kayıtlı yüz referansı yok | `DENY` (Kırmızı) | Yazılmaz |
| `ZAMAN_ASIMI` | Doğrulama süresi doldu | `DENY` (Kırmızı) | Yazılmaz |
| `CANLILIK_BASARISIZ` | Göz kırpma canlılık testi süresi içinde tamamlanamadı | `DENY` (Kırmızı) | Yazılmaz |
| `KART_KAYITLI_DEGIL` | Okutulan RFID UID veritabanında yok | `DENY` (Kırmızı) | Yazılmaz |
| `YETKI_YOK` | Öğrencinin laboratuvar giriş yetkisi pasif | `DENY` (Kırmızı) | Yazılmaz |
| `DENEME_LIMITI` | Kart ardışık başarısız denemeler nedeniyle geçici kilitli | `DENY` (Kırmızı) | Yazılmaz |
| `SIMULASYON` | Yönetici sanal simülasyon kaydı | Yok (`AccessGranted=0`) | Asla yazılmaz |
| `SISTEM_HATASI` | Beklenmeyen dahili hata (fail-closed) | `DENY` (Kırmızı) | Yazılmaz |

---

### 5.3. Kalıcı İzole Kamera İşçisi (`face_worker.py`)

#### Çalışma Modları
1. **Tek-Seferlik Mod (`snapshot`, `enroll`, `verify`):** Mevcut CLI arayüzü ve `run(operation, request, cv2, recognition, np)` fonksiyonu korunur (mevcut `test_worker.py` testleri eksiksiz geçer, yanıtlar standart `errorCode` alanını da içerir).
2. **Kalıcı Daemon Modu (`python face_worker.py daemon`):**
   - Başlangıçta `cv2`, `face_recognition`, `numpy` bir kez import edilir; açılış tamamlandığında stdout'a `{"event":"ready"}` yazar.
   - `stdin`'den satır başına bir JSON komutu okur, `stdout`'a satır başına bir JSON yanıtı yazar (üçüncü parti kütüphane çıktıları `stderr`'e yönlendirilir).
   - Kamera (`cv2.VideoCapture`) tek bir oturumda açık tutulur; `cameraIndex` değişirse güvenle kapatılıp yenisi açılır; hata alınırsa serbest bırakılır.

#### Daemon Komutları ve Davranışı
- `{"id":1,"cmd":"ping"}` → `{"id":1,"ok":true,"event":"pong"}`
- `{"id":2,"cmd":"preview","cameraIndex":0}`:
  - Güncel kareyi alır, en fazla 640px genişliğe ölçekler.
  - Hızlı yüz konumu (`face_locations`, 0.5x ölçekli HOG ile ~25-40ms) ve kalite göstergeleri (`brightness`, `sharpness`, `faceCount`, `box`) hesaplar; ham görüntüyü diske kaydetmeden JPEG base64 ile döner.
- `{"id":3,"cmd":"enroll","cameraIndex":0}`:
  - En fazla 3 saniye boyunca kararlı tek yüz + kalite koşullarını arar:
    - `faceCount == 1` (0 → `YUZ_BULUNAMADI`, >1 → `COKLU_YUZ`).
    - Minimum yüz kutusu boyutu: `>= 80×80 px` (çok uzak uyarısı).
    - Ortalama parlaklık (gri ton): `45 <= mean <= 220` (çok karanlık / aşırı parlak uyarısı).
    - Keskinlik (Laplacian varyansı): `>= 35.0` (bulanık görüntü uyarısı).
    - Önden poz kontrolü: 68-nokta göz/burun yatay simetrisi tolerans dahilinde.
  - `face_encodings(rgb, known_face_locations=locations, num_jitters=2, model="large")` ile 128-D vektör çıkarır ve önizleme karesiyle birlikte döner.
- `{"id":4,"cmd":"verify","cameraIndex":0,"encoding":[...],"tolerance":0.5,"timeoutSec":15,"liveness":true,"blinkEar":0.22}`:
  - `timeoutSec` süresi boyunca döngüde kare yakalar ve arayüze ara durum olayları (`{"id":4,"event":"progress","stage":...,"message":...,"image":...,"box":...}`) gönderir.
  - Herhangi bir karede `len(locations) > 1` görülürse derhal fail-closed `COKLU_YUZ` ile sonlanır.
  - **`liveness == true` (Göz Kırpma EAR Testi):**
    - 68-nokta yüz işaretlerinden sol ve sağ gözün 6 noktası alınır:
      $$\mathrm{EAR} = \frac{\|p_2 - p_6\| + \|p_3 - p_5\|}{2 \|p_1 - p_4\|}$$
    - Ortalama $\mathrm{EAR} = (\mathrm{EAR}_{\text{sol}} + \mathrm{EAR}_{\text{sağ}})/2$ hesaplanır.
    - Durum makinesi: `WAIT_OPEN` ($\mathrm{EAR} \ge \text{blinkEar} + 0.03$) → `WAIT_CLOSE` ($\mathrm{EAR} < \text{blinkEar}$, en az 1 kare) → `WAIT_REOPEN` ($\mathrm{EAR} \ge \text{blinkEar} + 0.02$) → `LIVENESS_OK`!
    - Süre dolduğunda canlılık tamamlanmadıysa: hiç yüz görülmediyse `ZAMAN_ASIMI` / `YUZ_BULUNAMADI`, yüz görüldü ama göz kırpılmadıysa `CANLILIK_BASARISIZ` döner.
  - Canlılık geçildiğinde (veya `liveness == false` iken tek yüz yakalandığında) 128-D vektör çıkarılır, Öklid mesafesi hesaplanır:
    - `distance <= tolerance` → `{"id":4,"ok":true,"match":true,"distance":...,"errorCode":"ESLESTI","livenessPassed":...,"image":...}`
    - `distance > tolerance` → `{"id":4,"ok":true,"match":false,"distance":...,"errorCode":"ESLESMEDI","livenessPassed":...,"image":...}`
- `{"id":5,"cmd":"shutdown"}` → Kamerayı kapatır ve temiz çıkar.

#### İzolasyon ve DLL Ortamı
- `app.py` içinde `FaceWorkerClient`, daemon süreci yönetir; süreç ölürse veya cevap süresi `timeoutSec + 5` saniyeyi aşarsa süreci öldürür, doğrulamayı fail-closed (`ZAMAN_ASIMI`/`KAMERA_HATASI`) ile reddeder ve temiz yeni daemon başlatır.
- `QProcessEnvironment` içine `Path(sys.executable).parent / "Library" / "bin"` ve `DLL_SEARCH_MODIFICATION_ENABLE=1` otomatik eklenir (CUDA/cuDNN DLL'lerinin her türlü başlatma biçiminde bulunması için).

---

### 5.4. USB-UART Donanım Köprüsü (`hardware_bridge.py`) ve ESP32-S3 Firmware

#### UART Satır Protokolü (115200 baud, 8N1, `\n`)
- **ESP32-S3 → PC:**
  - `READY:LABGATE_ESP32S3:v1` (açılışta)
  - `PONG:LABGATE_ESP32S3:v1` (`PING` yanıtı)
  - `UID:<HEX>` (ör. `UID:A1B2C3D4`, 8/14/20 hex karakter)
  - `ERR:<KOD>` (ör. `ERR:RC522_FAIL`)
- **PC → ESP32-S3:**
  - `PING` (el sıkışma ve sağlık kontrolü)
  - `BUSY` (doğrulama başladı; iki LED kısa bekleme/sönük)
  - `ALLOW:<MS>` (Yeşil LED `<MS>` ms yanar, Kırmızı söner; varsayılan `3000`, sınır `500..10000`)
  - `DENY:<MS>` (Kırmızı LED `<MS>` ms yanar, Yeşil söner; varsayılan `3000`, sınır `500..10000`)
  - `RESET` (tüm LED'ler söner)

#### `hardware_bridge.py` Bileşenleri
- `parse_serial_line(line: str)` — saf ayrıştırıcı fonksiyon (birim test edilebilir).
- `SerialHardwareWorker(QThread)` — `pyserial` kurulu değilse çökmeden "Seri sürücü (pyserial) eksik — Sanal Mod aktif" sinyali yayar. Kuruluysa:
  - **Çift USB Arayüz Desteği (Mühendislik Kararı):** Hem ESP32-S3 dahili USB-CDC (`VID 0x303A`) hem harici USB-UART köprülü (`CP210x 0x10C4`, `CH340/CH343 0x1A86`, `FTDI 0x0403`) kartlarla sorunsuz çalışır. Port `'AUTO'` iken bu VID'ler öncelikli taranır; port açıldığında native USB-CDC için `DTR=True` ayarlanır, CP2102/CH340 auto-reset olasılığına karşı en fazla `2,0 sn` boyunca `READY:LABGATE_ESP32S3` dinlenir veya `PING` gönderilip 2 deneme içinde `PONG:LABGATE_ESP32S3` beklenir.
  - Bağlantı koparsa her 3 saniyede bir sessizce yeniden bağlanır.
  - Gelen `UID:<HEX>` paketlerini `normalize_uid()` ile doğrulayıp Qt sinyaliyle (`card_scanned(uid, 'uart')`) ana pencereye iletir.
  - Ana pencereden gelen `send_command('ALLOW:3000' | 'DENY:3000' | 'BUSY' | 'RESET')` çağrılarını seri porta yazar.
- `VirtualHardwareController` — Donanım yokken Yönetici Paneli veya Kiosk test çubuğundan `simulate_card_tap(uid)` ile birebir aynı `card_scanned(uid, 'virtual_uart')` akışını tetikler ve `ALLOW`/`DENY` LED durumlarını canlı görsel olarak arayüzde gösterir (bağlı fiziksel ESP32'ye `ALLOW` iletmez ve `AccessGranted = 0` kalır). Bu akış eski "yüz eşleşmesini taklit eden" simülatörden **ayrıdır**: `virtual_uart` gerçek kamera ve gerçek yüz doğrulamasını çalıştırır!

#### ESP32-S3 Gömülü Yazılım (`firmware/labgate_esp32s3/labgate_esp32s3.ino`)
- Arduino IDE / PlatformIO ile doğrudan derlenebilir tek `.ino` dosyası + `firmware/labgate_esp32s3/README.md` (kütüphane kurulumu: `MFRC522`, kart seçimi: `ESP32S3 Dev Module`, hem dahili USB-CDC hem harici UART0 portu için `Serial` ayarı ve breadboard pin eşleştirme rehberi).
- **Varsayılan Çakışmasız ESP32-S3 Pin Sabitleri (Mühendislik Kararı — EEM breadboard kurulumunda tek bloktan güncellenebilir):**
  - ESP32-S3'te boot strapping (`GPIO0/3/45/46`), USB (`GPIO19/20`) ve OPI PSRAM/Flash (`GPIO26–37`) pinleriyle çakışmayan standart FSPI ve güvenli GPIO varsayılanları:
    - `PIN_RC522_SS = 10`, `PIN_SPI_MOSI = 11`, `PIN_SPI_SCK = 12`, `PIN_SPI_MISO = 13`, `PIN_RC522_RST = 9`
    - `PIN_LED_GREEN = 4`, `PIN_LED_RED = 5`, `LED_ACTIVE_HIGH = true` (katot GND'ye, 220 Ω seri dirençle; anot/katot ters bağlanırsa `false` yapılabilir)
  - Dosya başında açık Türkçe yorumlarla elektrikçi ekibin nihai breadboard bağlantılarına göre tek bakışta doğrulayıp değiştirebileceği şekilde tanımlanır.
- Non-blocking `millis()` LED zamanlayıcısı, `1500 ms` kart tekrar engelleme (debounce), açılışta RC522 versiyon kontrolü (`PCD_ReadRegister(VersionReg)`) ve LED self-test (`300 ms`).

---

### 5.5. İki Modlu Kiosk Arayüzü (`app.py`) ve Güvenlik Akışı

```
+-----------------------------------------------------------------------+
| LabGate KİOSK  |  Aktif Ders: BM301 (Yoklama Açık)  | [ESP32] [Yönet] |
+-----------------------------------------------------------------------+
|                                         |                             |
|       CANLI KAMERA ÖNİZLEMESİ           |   DURUM / SONUÇ KARTI       |
|      [ Yüz Hizalama Çerçevesi ]         |   "RFID kartınızı okutun"   |
|                                         |   (Okutunca: Ad/No +        |
|   "Göz kırpın / Yüz doğrulanıyor..."    |    Göz kırpma yönlendirmesi |
|                                         |    + Yeşil/Kırmızı LED)     |
|                                         |   [5 sn sonra otomatik sil] |
+-----------------------------------------------------------------------+
```

1. **Öğrenci Kiosk Ekranı (Mod 1 — Varsayılan):**
   - `config.kiosk_fullscreen` açıkken tam ekran (`showFullScreen()`) açılır; yönetici test ederken ayardan pencere moduna alabilir.
   - Sol menü, öğrenci listesi, geçmiş, yoklama tablosu ve CSV butonları **gizlidir**.
   - Canlı kamera önizlemesi sürekli akar (~10 FPS, yeni doğrulama başlamadıysa); arka planda yüz konum çerçevesi çizilir.
   - **Otomatik Doğrulama Akışı:**
     1. `card_scanned(uid, source)` sinyali gelir (gerçek ESP32 UART veya sanal UART test kartı; ayrıca donanım yokken test kolaylığı için Kiosk ekranında yalnız "Donanım Bağlı Değil" durumunda isteğe bağlı küçük bir **Test Kart Girişi** değil — **hayır**, güvenlik için öğrenci ekranı temiz tutulur; elle kart testi Yönetici Paneli'nden veya Kiosk ekranında küçük bir `Kart UID` simülasyon alanı yerine **yönetici kilidini açmadan klavye ile öğrenci verisi sorgulanamaması** adına sadece gerçek UART ya da yönetici tarafından etkinleştirilen "Donanımsız Test Çubuğu" ile tetiklenir!).
        - *Düzeltme/Netleştirme:* Kullanıcının donanım gelmeden önce Kiosk ekranını rahatça test edebilmesi için: Yönetici Paneli'ndeki *"Sanal Donanım Test Modu"* açıkken Kiosk ekranının altında küçük bir `"Sanal Kart Okut (UID)"` test çubuğu görünür; gerçek üretimde bu ayar kapatıldığında Kiosk ekranında hiçbir metin kutusu bulunmaz, sadece fiziksel RFID tetikler!
     2. `AttemptTracker` kartın kilitli olup olmadığını kontrol eder (kilitliyse `DENEME_LIMITI` → `DENY:3000`).
     3. Kullanıcı/yetki/referans kontrolü yapılır (eksikse `KART_KAYITLI_DEGIL` / `YETKI_YOK` / `KAYITLI_VERI_YOK` → `DENY:3000` + log).
     4. ESP32'ye `BUSY` gönderilir; `FaceWorkerClient` üzerinden canlı doğrulama (ve açıksa göz kırpma) başlar.
     5. Sonuca göre:
        - `ESLESTI` → `finalize_verification(..., is_simulation=False, grant_physical_access=config.hardware_access_enabled)` → ESP32'ye `ALLOW:3000` (veya donanım erişimi kapalıysa bilgi mesajı) → Yeşil sonuç ekranı + yoklama tiki bildirimi.
        - Herhangi bir ret/hata (`ESLESMEDI`, `COKLU_YUZ`, `YUZ_BULUNAMADI`, `CANLILIK_BASARISIZ`, `ZAMAN_ASIMI`, `KAMERA_HATASI`) → `AttemptTracker` başarısız sayacını artırır → log yazar → ESP32'ye `DENY:3000` → Kırmızı sonuç ekranı.
     6. `kiosk_reset_seconds` (varsayılan 5 sn) sonra ekrandaki öğrenci adı, numarası, UID'si ve doğrulama fotoğrafı **tamamen temizlenir** ve sistem `"Kartınızı Okutun"` bekleme durumuna döner.
   - Pencere kapatma (`closeEvent`) kiosk modundayken yönetim anahtarı ister (yetkisiz kapatma engeli).

2. **Yönetici Paneli (Mod 2 — Şifreli):**
   - Kiosk ekranındaki `"Yönetici Girişi"` butonuna basıldığında yönetim anahtarı istenir; doğruysa yönetici oturumu açılır ve 5 yönetici sekmesi görünür:
     1. **Donanım & Test:** COM port durumu, port seçimi (`AUTO` / `COMx`), `PING` testi, Yeşil/Kırmızı LED test butonları, Sanal UART Kart Okutma (gerçek kamerayla uçtan uca test), ayrıca ayrı "Sadece Simülasyon (yoklamaya yazmaz)" aracı ve sistem özeti.
     2. **Öğrenci & Yüz Kaydı:** Öğrenci ekle, düzenle (kayıp RFID UID yenileme), sil (KVKK), yetki aç/kapa; seçili öğrenciye canlı kamera önizlemesi + kalite göstergesi + tam **KVKK Aydınlatma Metni** + açık rıza onay kutusu ile referans yüz kaydetme/güncelleme/silme.
     3. **Ders & Yoklama:** Ders ekle/düzenle/sil, ders listesi kaydet, tek aktif oturum aç/kapat, kapalı oturum sil, oturum tablosu ve **yönetici oturumu + anahtar korumalı CSV dışa aktarma**.
     4. **İşlem Geçmişi:** Arama (ad/no/UID), hata kodu açılır filtresi, tarih aralığı, simülasyon göster/gizle, sayfalama (50'şer kayıt), CSV denetim raporu dışa aktarma.
     5. **Ayarlar & KVKK:** Eşik, zaman aşımı, canlılık (EAR), deneme limiti/kilit süresi, donanım erişim çıkışı, kamera seçimi, tam ekran/otomatik sıfırlama süresi, KVKK saklama süresi + süresi dolan biyometrikleri temizle, yönetim anahtarı değiştirme.
   - `admin_idle_minutes` (varsayılan 10 dk) hareketsizlikte yönetici oturumu otomatik kilitlenir ve Kiosk Ekranına dönülür; üstte her zaman `"Kiosk Ekranına Dön"` butonu bulunur.

---

### 5.6. Kalibrasyon Aracı (`calibrate_face.py`), Test Stratejisi ve Dağıtım

- **`calibrate_face.py` (Rapor Bölüm 3.5 — T1–T9 Senaryo Tanımları ve Skorlama):**
  - Ara raporda tanımlanan **9 senaryo (T1–T9)** için hem manifest/klasör tabanlı çevrimdışı mod hem de etkileşimli canlı kamera modu sunar (ham kamera görüntülerini asla diske kaydetmez):
    - **T1 — Normal ışık (Gerçek kullanıcı):** Beklenen `ESLESTI` → **FRR** hesabına girer.
    - **T2 — Düşük ışık (Gerçek kullanıcı):** Beklenen `ESLESTI` → **FRR** ve teknik hata oranı hesabına girer.
    - **T3 — Gözlük / maske (Gerçek kullanıcı):** Beklenen `ESLESTI` → **FRR** hesabına girer.
    - **T4 — Başka kişi / sahtekâr (Impostor):** Beklenen `ESLESMEDI` → **FAR** hesabına girer.
    - **T5 — Yüz bulunmaması:** Beklenen `YUZ_BULUNAMADI` → teknik hata/doğruluk raporu.
    - **T6 — Çoklu yüz:** Beklenen `COKLU_YUZ` → güvenlik ret raporu.
    - **T7 — Kamera yokluğu / geçersiz indeks:** Beklenen `KAMERA_HATASI` → *fail-closed* raporu.
    - **T8 — Eksik referans verisi:** Beklenen `KAYITLI_VERI_YOK` → *fail-closed* raporu.
    - **T9 — Fotoğraf gösterimi (Spoofing):** Canlı kamera veya çoklu kare dizisi üzerinden EAR canlılık hattıyla çalıştırılır; beklenen `CANLILIK_BASARISIZ` → spoofing ret oranı ve FAR/güvenlik raporu.
  - Çevrimdışı manifest biçimi (`manifest.json`): `references` (kullanıcı → referans görüntü yolu) ve `cases` (`scenario`: `T1..T9`, `user`, `image` veya `frames` listesi, `expectedCode`) içerir.
  - Eşik taraması: T1–T4 mesafe değerleri üzerinden `0.35, 0.40, 0.45, 0.50, 0.55, 0.60` eşiklerinde **FAR, FRR, ortalama doğrulama süresi (ms) ve teknik hata oranı** tablosu üretir; terminale ve isteğe bağlı `--output` Markdown/CSV raporuna yazar.
- **Test Paketi:**
  - `test_storage.py`: Eski 11 test + v2 migration/backup, `AccessGranted` (0/1), `IsSimulation` (0/1), `ErrorCode`/`Distance`, `ConsentAt`/`RetentionUntil`, `update_user`/`delete_user`, `update_course`/`delete_course`, `change_key`, `purge_expired_biometrics`, filtreli geçmiş ve log CSV testi.
  - `test_attendance.py`: Eski 19 test (yeni imzalara uyumlu ve tüm güvenlik kuralları korunarak).
  - `test_worker.py`: Eski 12 test + daemon modu, 7 standart hata kodu, kalite reddi (karanlık/bulanık/küçük yüz), EAR göz kırpma canlılık testi (gerçek kırpma geçer, sabit fotoğraf `CANLILIK_BASARISIZ` döner).
  - `test_hardware.py`: Seri protokol ayrıştırma (`UID:`, `PONG:`, `ERR:`), debounce/normalizasyon, `ALLOW`/`DENY` komut üretimi, sanal donanım köprüsü.
  - `test_e2e.py`: Offscreen PyQt6 E2E testleri — açılışta Kiosk modu kilidi, şifresiz yönetim/CSV engeli, yönetici girişi + ders/oturum açma, sanal UART + sahte/gerçek doğrulama sonucu → otomatik yoklama tiki + LED komutu + 5 sn otomatik ekran temizleme, ardışık rette `DENEME_LIMITI` kilidi, simülasyonun yoklama yazmaması, CSV dışa aktarma.
- **Dağıtım:**
  - `requirements-desktop.txt` tüm gerekli bağımlılıkları (`PyQt6`, `pyserial`, `numpy`, `opencv-python`, `dlib`, `face_recognition`) içerir (`pyserial` `kiosk-face` ortamına kurulacak).
  - `Baslat.bat` sabit tek yol yerine `miniforge3`, `miniconda3`, `anaconda3` altındaki `kiosk-face` ortamını, yoksa yerel `.venv` veya sistem `python`'ını otomatik bulur ve `Library\bin` DLL yolunu ekler.
  - `README.md` ve `TEST-SONUCLARI.md` güncel klasör, donanım kurulumu ve test kanıtlarıyla yenilenir.

---

## 6. Uygulayıcıya (Builder) Bırakılan Ayrıntılar

- Qt widget hiyerarşisinin ve QSS renk/boşluk stillerinin ayrıntıları (mevcut koyu mavi tema ve SVG ikon dili korunur).
- `face_worker.py` daemon içindeki kare zamanlama döngüsü (`sleep`/FPS) ve önizleme JPEG kalite ince ayarı.
- `app.py` çok büyürse arayüz sayfalarının yardımcı modüllere bölünmesi (ör. `ui_kiosk.py`, `ui_admin.py` veya `attempt_limiter.py`).
- Testlerde kullanılacak sentetik göz kırpma landmark dizileri ve mock seri port nesnelerinin kurulumu.

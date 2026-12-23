# LabGate — Çift Faktörlü (MFA) Akıllı Laboratuvar Güvenlik Kiosku

PyQt6, SQLite (v2 + Windows DPAPI), OpenCV, `face_recognition` (dlib) ve USB-UART ESP32-S3 + MFRC522 donanım köprüsünü birleştiren yerel masaüstü güvenlik ve yoklama kiosku (Faz 1 — tam yerel sürüm).

## Hızlı Başlatma

Windows'ta doğrudan [Baslat.bat](Baslat.bat) dosyasına çift tıklayın; betik `kiosk-face` conda ortamını (Miniforge/Miniconda/Anaconda), `.venv` veya sistem Python'ını otomatik bulur ve gerekli `Library\bin` DLL yolunu ayarlar.

Komut satırından çalıştırmak için:

```bat
conda activate kiosk-face
python app.py
```

## Mimari ve Modüller

| Dosya / Dizin | Görevi |
|---|---|
| `app.py` | İki Modlu Kiosk arayüzü (Tam ekran Öğrenci Kiosku + 4 sekmeli Şifreli Yönetici Paneli) ve `FaceWorkerClient` |
| `ui_styles.py` | Varsayılan Açık Tema + Koyu Tema QSS, renk uyumlu SVG ikonlar, kamera kutu çizimi ve KVKK Madde 6 aydınlatma metni |
| `storage.py` | SQLite v2 şeması, otomatik yedekli sürüm geçişi, Windows DPAPI yüz şifrelemesi, CRUD, KVKK saklama süresi ve CSV dışa aktarma |
| `error_codes.py` | 13 standart durum/hata kodu (`ESLESTI`, `ESLESMEDI`, `KAMERA_HATASI`, `YUZ_BULUNAMADI`, `COKLU_YUZ`, `KAYITLI_VERI_YOK`, `ZAMAN_ASIMI`, `CANLILIK_BASARISIZ`, `KART_KAYITLI_DEGIL`, `YETKI_YOK`, `DENEME_LIMITI`, `SIMULASYON`, `SISTEM_HATASI`) |
| `face_worker.py` | Kalıcı JSON-Lines izole kamera işçisi (canlı önizleme, kalite kontrolü, göz kırpma EAR canlılık testi) + geriye dönük tek-seferlik CLI |
| `hardware_bridge.py` | Çift USB destekli (USB-CDC + CP2102/CH340) USB-UART seri port dinleyici, otomatik COM port keşfi, LED komutları ve Sanal Donanım Sürücüsü |
| `attempt_limiter.py` | Kart UID başına ardışık başarısız deneme sayacı ve geçici kilitleme (`DENEME_LIMITI`) |
| `calibrate_face.py` | T1–T9 senaryoları için FAR, FRR, doğrulama süresi ve hata oranı kalibrasyon aracı |
| `firmware/labgate_esp32s3/` | ESP32-S3 + MFRC522 + Yeşil/Kırmızı LED Arduino gömülü yazılımı ve pin/kurulum kılavuzu |

## İki Modlu Kiosk Kullanımı

1. **Öğrenci Kiosk Ekranı (Varsayılan Açılış):**
   * Canlı kamera önizlemesi akar; öğrenci RFID kartını okuttuğunda doğrulama (ve açıksa göz kırpma canlılık testi) otomatik başlar.
   * Eşleşme başarılıysa açık ders yoklamasında öğrenci otomatik `Katıldı ✓` işaretlenir; fiziksel ESP32-S3 bağlı ve erişim çıkışı açıksa Yeşil LED (`ALLOW:3000`) yanar ve `AccessGranted = 1` kaydedilir.
   * Doğrulama sonucundan `5 sn` sonra önceki öğrencinin adı, numarası ve görüntüsü ekrandan otomatik temizlenir.
   * Öğrenci listesi, işlem geçmişi, ders yönetimi ve CSV dışa aktarma Kiosk ekranında kapalıdır; pencereyi kapatmak da yönetim anahtarı ister.
2. **Yönetici Paneli (`Yönetici` → Yönetim Anahtarı — 4 Sade Sekme):**
   * **Yoklama *(Açılış sekmesi)*:** Ders seçimi, tek aktif oturum aç/kapat, canlı yoklama tablosu, anahtar korumalı CSV ve açılır-kapanır ders/liste yönetimi.
   * **Öğrenciler ve Yüz:** Öğrenci tablosu, açılır-kapanır öğrenci ekle/güncelle (kayıp RFID kart değişimi) formu, kalıcı silme (KVKK), yetki aç/kapa ve KVKK Aydınlatma Metni + açık rıza onaylı yüz kaydı/silme.
   * **Geçmiş:** Arama, hata kodu/tarih/simülasyon filtresi, sayfalama ve CSV denetim raporu.
   * **Donanım ve Ayarlar:** 3 alt sekmede ESP32-S3 USB-UART + Sanal UART testi, Açık/Koyu tema ve eşik/canlılık/deneme limiti kalibrasyonu, KVKK süresi dolan biyometrik imha (`PRAGMA secure_delete=ON` + `VACUUM`) ve anahtar değiştirme.

## ESP32-S3 Donanım Entegrasyonu (Tak-Çalıştır)

Donanım kurulduğunda `firmware/labgate_esp32s3/labgate_esp32s3.ino` kodunu ESP32-S3 kartına yükleyip USB kablosuyla bilgisayara takmanız yeterlidir. Ayrıntılı pin tablosu ve Arduino IDE adımları `firmware/labgate_esp32s3/README.md` dosyasındadır.

> **Güvenlik Notu:** Donanım gelmeden önce kullanılan `Sanal UART` testi gerçek kamerayı, canlılığı ve yoklamayı birebir çalıştırır, ancak MFA fiziksel erişim bütünlüğünü korumak için `AccessLogs.AccessGranted` değerini `0` tutar ve bağlı fiziksel donanıma `ALLOW` göndermez.

## Biyometrik Veri Formatı ve KVKK

* Ham kamera fotoğrafları diske yazılmaz.
* 128 boyutlu yüz vektörleri çalışma zamanında `float64` (1024 bayt) olarak işlenir, diskte geriye dönük uyumluluk ve doğrulama için Windows DPAPI ile şifrelenmiş JSON BLOB olarak `app_data/desktop.db` içinde saklanır.
* **Faz 2 (Planlanan Firebase Eşitleme):** İleride eklenecek bulut eşitleme katmanı çevrimdışı öncelikli (SQLite birincil) olacak ve KVKK Madde 6 & 9 gereği `Face_Encoding` vektörleri asla buluta aktarılmayacaktır.

## T1–T9 Kalibrasyon ve Testler

Tüm otomatik test paketi:

```bat
set QT_QPA_PLATFORM=offscreen
python -m unittest discover -p "test_*.py" -v
```

T1–T9 eşik kalibrasyonu (canlı kamera veya manifest dosyasıyla):

```bat
python calibrate_face.py --live --output kalibrasyon-raporu.md
python calibrate_face.py --manifest ornek-manifest.json --output kalibrasyon-raporu.md
```

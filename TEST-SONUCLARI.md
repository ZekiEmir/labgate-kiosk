# Test Sonuçları — LabGate Faz 1 (Tam Kiosk, USB-UART, Canlılık ve KVKK)

**Tarih:** 11 Aralık 2026  
**Ortam:** Windows, Python 3.11 (`kiosk-face`), PyQt6 6.8.1 / Qt 6.8.2, `pyserial` 3.5, OpenCV, dlib (CUDA), `face_recognition`.

## Doğrulanan Otomatik Test Paketi — **72 / 72 Başarılı**

`python -X faulthandler -m unittest discover -p "test_*.py" -v` (`QT_QPA_PLATFORM=offscreen`, çıkış kodu `0`):

| Test Dosyası | Test Sayısı | Kapsam | Sonuç |
|---|---:|---|---|
| `test_storage.py` | 16 | SQLite v2 geçişi + otomatik yedek + idempotency, Windows DPAPI şifreleme/çözme, `AccessGranted` (`uart` vs `virtual_uart`), `IsSimulation=0`, KVKK saklama süresi reddi ve imha (`VACUUM`), öğrenci/ders/oturum CRUD, ayar doğrulama, anahtar değiştirme, filtreli geçmiş ve anahtar korumalı CSV | 16 / 16 Başarılı |
| `test_attendance.py` | 19 | Tek aktif oturum, sabit sınıf listesi, gerçek eşleşmede tekil katılım, simülasyonun yoklama yazmaması, atomik log+yoklama geri alma, anahtar korumalı CSV ve formül enjeksiyonu temizliği | 19 / 19 Başarılı |
| `test_worker.py` | 16 | Tek-seferlik 12 uyumluluk testi + 13 standart hata kodu eşlemesi, EAR göz kırpma canlılık testi (canlı kullanıcı geçer / sabit fotoğraf `CANLILIK_BASARISIZ`), karanlık/bulanık/küçük yüz kalite reddi, kalıcı daemon önizleme/çoklu yüz/zaman aşımı ve izole `protocol_out` ilerleme yayını | 16 / 16 Başarılı |
| `test_hardware.py` | 7 | UART protokol ayrıştırma (bozuk UTF-8 / yarım satır dayanıklılığı), `SerialLineFramer` `\n`-sonlu çerçeveleme ve parçalı UID birleştirme, `2.2 s` ESP32 boot probe zaman aşımı, firmware `rxOverflow`/katı komut doğrulaması, LED süre kısıtlama (`500..10000 ms`), `AttemptTracker`, `VirtualHardwareController` | 7 / 7 Başarılı |
| `test_calibrate.py` | 3 | T1–T9 senaryo tanımları, eşik taraması (`0.35..0.60`), FAR/FRR/spoofing ret oranı, Markdown rapor üretimi ve canlı T5/T8 yardımcı doğrulamaları | 3 / 3 Başarılı |
| `test_e2e.py` | 11 | Offscreen PyQt6 İki Modlu Kiosk kilidi, yetkisiz yönetici/CSV engeli, Sanal UART → doğrulama → yoklama + sanal LED + otomatik ekran temizleme, fiziksel UART `AccessGranted=1`, eşzamanlı ikinci kart yoksayma, Yönetici/kayıt sırasında kart engeli, 3 hata sonrası `DENEME_LIMITI`, önizleme sırasında `verify` kuyruklama, `NaN`/çökme yeniden başlatma + `fatal` döngü durdurma + bozuk base64 koruması, simülasyon yalıtımı, ayar/KVKK imha arayüzü | 11 / 11 Başarılı |

## Ek Doğrulamalar
- **Canlı `face_worker.py daemon` başlangıç testi:** Gerçek `cv2`, `dlib` ve `face_recognition` yüklemesiyle `{"event":"ready"}` → `ping` → `pong` → `shutdown` (çıkış kodu `0`) doğrulandı.
- **Mevcut `app_data/desktop.db` kopyası üzerinde v2 geçiş testi:** 2 öğrenci, 1 Windows DPAPI şifreli yüz vektörü (çözülüp 128 boyut doğrulandı) ve 6 erişim kaydı otomatik `before-v2-*.db` yedeğiyle `PRAGMA user_version = 2` şemasına kayıpsız yükseltildi.

## Fiziksel Donanım ve Canlı Test Notu
- Kamera ve seri port birim/E2E testleri deterministik taklit kaynaklarla doğrulanmıştır.
- Fiziksel ESP32-S3, MFRC522 RFID okuyucu ve kırmızı/yeşil LED devresi montajı tamamlandığında `firmware/labgate_esp32s3/labgate_esp32s3.ino` yüklenip canlı kamera + fiziksel kart + `calibrate_face.py --live` ile saha doğrulaması yapılacaktır.

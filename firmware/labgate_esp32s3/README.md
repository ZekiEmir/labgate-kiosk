# LabGate ESP32 / ESP32-S3 + MFRC522 + LED Firmware Kurulum Kılavuzu

Bu klasördeki `labgate_esp32s3.ino` dosyası, LabGate masaüstü kiosku ile **USB Seri Port (UART — 115200 baud)** üzerinden tak-çalıştır haberleşmek için hazırlanmıştır. Hedef karta göre (`CONFIG_IDF_TARGET_ESP32S3`) pin bloğunu otomatik seçer.

## 1. Gerçek Breadboard Pin Eşleşmesi (ESP32-WROOM-32 DevKit V1 + HW-126 RC522)

| Bileşen Pini | ESP32 Pin | Renk / Not |
|---|---|---|
| MFRC522 `SDA (SS)` | `D5` (`GPIO 5`) | Beyaz |
| MFRC522 `SCK` | `D18` (`GPIO 18`) | Turuncu |
| MFRC522 `MISO` | `D19` (`GPIO 19`) | Kırmızı |
| MFRC522 `MOSI` | `D23` (`GPIO 23`) | Kahverengi |
| MFRC522 `RST` | `D22` (`GPIO 22`) | Yeşil |
| MFRC522 `3.3V` / `GND` | `3V3` / `GND` | **Kesinlikle 5V bağlamayın** |
| Yeşil LED (+ 220 Ω) | `D25` (`GPIO 25`) | Katot → GND |
| Kırmızı LED (+ 220 Ω) | `D26` (`GPIO 26`) | Katot → GND |

## 2. ESP32-S3 Varsayılan Pin Eşleşmesi (`CONFIG_IDF_TARGET_ESP32S3`)

ESP32-S3 hedeflendiğinde kullanılan güvenli pinler (boot `GPIO0/3/45/46`, USB `GPIO19/20`, OPI PSRAM `GPIO26–37` dışındadır):

| Bileşen Pini | ESP32-S3 GPIO | Not |
|---|---|---|
| MFRC522 `SDA (SS)` | `GPIO 10` | `PIN_RC522_SS` |
| MFRC522 `MOSI` | `GPIO 11` | `PIN_SPI_MOSI` |
| MFRC522 `SCK` | `GPIO 12` | `PIN_SPI_SCK` |
| MFRC522 `MISO` | `GPIO 13` | `PIN_SPI_MISO` |
| MFRC522 `RST` | `GPIO 9` | `PIN_RC522_RST` |
| MFRC522 `3.3V` / `GND` | `3V3` / `GND` | **Kesinlikle 5V bağlamayın** |
| Yeşil LED (+ 220 Ω) | `GPIO 4` | `PIN_LED_GREEN` (katot GND) |
| Kırmızı LED (+ 220 Ω) | `GPIO 5` | `PIN_LED_RED` (katot GND) |

> Breadboard bağlantısı farklı GPIO pinleriyle yapılırsa `labgate_esp32s3.ino` dosyasının en üstündeki `#define` satırlarını değiştirip yeniden yüklemeniz yeterlidir.

## 2. Arduino IDE ile Yükleme

1. **Boards Manager** üzerinden `esp32` (Espressif Systems) paketini kurun.
2. **Library Manager** üzerinden **`MFRC522`** (GithubCommunity / miguelbalboa) kütüphanesini kurun.
3. **Tools → Board:** `ESP32S3 Dev Module` seçin.
4. Kabloyu karttaki hangi USB portuna taktığınıza göre:
   * **Native USB (`USB` portu):** `Tools → USB CDC On Boot → Enabled`
   * **Harici UART köprüsü (`UART` / CP2102 / CH340 portu):** `Tools → USB CDC On Boot → Disabled`
5. `labgate_esp32s3.ino` dosyasını açıp **Upload** edin.

## 3. Hızlı Doğrulama (Serial Monitor — 115200 baud, Newline)

* Açılışta her iki LED 300 ms yanıp söner ve ekranda `READY:LABGATE_ESP32S3:v1` görünür.
  * Eğer `ERR:RC522_INIT_FAIL` görürseniz 3.3V besleme ve SPI kablolarını (`SS/SCK/MOSI/MISO/RST`) kontrol edin.
* `PING` yazıp gönderin → `PONG:LABGATE_ESP32S3:v1` dönmelidir.
* `ALLOW:2000` gönderin → Yeşil LED 2 saniye yanıp sönmelidir.
* `DENY:2000` gönderin → Kırmızı LED 2 saniye yanıp sönmelidir.
* Bir 13.56 MHz RFID kart okutun → `UID:A1B2C3D4` biçiminde satır gelmelidir.
* Ardından Serial Monitor'ü kapatıp LabGate masaüstü uygulamasını açın; uygulama portu otomatik (`AUTO`) bulup bağlanacaktır.

/*
 * LabGate — ESP32 / ESP32-S3 + MFRC522 RFID + Durum LED Gömülü Yazılımı (v1)
 * Protokol: 115200 baud, 8N1, UTF-8, '\n' satır sonlandırmalı
 *
 * ESP32 -> PC:
 *   READY:LABGATE_ESP32S3:v1
 *   PONG:LABGATE_ESP32S3:v1
 *   UID:<HEX>          (ör. UID:A1B2C3D4)
 *   ERR:RC522_INIT_FAIL
 *
 * PC -> ESP32:
 *   PING               -> PONG:LABGATE_ESP32S3:v1
 *   BUSY               -> Her iki LED sönük/hazır
 *   ALLOW:<ms>         -> Yeşil LED <ms> ms yanar (500..10000, varsayılan 3000)
 *   DENY:<ms>          -> Kırmızı LED <ms> ms yanar (500..10000, varsayılan 3000)
 *   RESET              -> Tüm LED'ler hemen söner
 */

#include <SPI.h>
#include <MFRC522.h>

// ============================================================================
// PIN TANIMLARI — Hedef karta göre otomatik seçilir:
//   * Klasik ESP32-WROOM-32 DevKit V1 (gerçek breadboard devresi)
//   * ESP32-S3 DevKitC-1 (çakışmasız FSPI varsayılan pinleri)
// ============================================================================
#if defined(CONFIG_IDF_TARGET_ESP32S3)
  #define PIN_RC522_SS     10
  #define PIN_SPI_MOSI     11
  #define PIN_SPI_SCK      12
  #define PIN_SPI_MISO     13
  #define PIN_RC522_RST    9

  #define PIN_LED_GREEN    4   // 220 Ohm direnç + Yeşil LED
  #define PIN_LED_RED      5   // 220 Ohm direnç + Kırmızı LED
#else
  // Gerçek breadboard bağlantısı (ESP32-WROOM-32 DevKit V1 + RC522 HW-126)
  #define PIN_RC522_SS     5   // RC522 SDA (Beyaz)
  #define PIN_SPI_SCK      18  // RC522 SCK (Turuncu)
  #define PIN_SPI_MISO     19  // RC522 MISO (Kırmızı)
  #define PIN_SPI_MOSI     23  // RC522 MOSI (Kahverengi)
  #define PIN_RC522_RST    22  // RC522 RST (Yeşil)

  #define PIN_LED_GREEN    25  // 220 Ohm direnç + Yeşil LED (katot GND)
  #define PIN_LED_RED      26  // 220 Ohm direnç + Kırmızı LED (katot GND)
#endif
#define LED_ACTIVE_HIGH  true // Katot GND'ye bağlıysa true; anot 3.3V'a bağlıysa false

#define SERIAL_BAUD          115200UL
#define CARD_DEBOUNCE_MS     1500UL
#define DEFAULT_LED_MS       3000UL
#define MIN_LED_MS           500UL
#define MAX_LED_MS           10000UL

MFRC522 rfid(PIN_RC522_SS, PIN_RC522_RST);

static char rxBuffer[64];
static size_t rxLen = 0;
static bool rxOverflow = false;

static bool ledTimerActive = false;
static unsigned long ledOffAtMs = 0;

static String lastUid = "";
static unsigned long lastUidAtMs = 0;

static void writeLed(uint8_t pin, bool on) {
  digitalWrite(pin, (on == LED_ACTIVE_HIGH) ? HIGH : LOW);
}

static void ledsOff() {
  writeLed(PIN_LED_GREEN, false);
  writeLed(PIN_LED_RED, false);
  ledTimerActive = false;
}

static void triggerLed(uint8_t pin, unsigned long durationMs) {
  if (durationMs < MIN_LED_MS) durationMs = MIN_LED_MS;
  if (durationMs > MAX_LED_MS) durationMs = MAX_LED_MS;
  writeLed(PIN_LED_GREEN, pin == PIN_LED_GREEN);
  writeLed(PIN_LED_RED, pin == PIN_LED_RED);
  ledOffAtMs = millis() + durationMs;
  ledTimerActive = true;
}

static unsigned long parseDurationArg(const char* arg) {
  if (!arg || !*arg) return DEFAULT_LED_MS;
  long parsed = atol(arg);
  if (parsed <= 0) return DEFAULT_LED_MS;
  return (unsigned long)parsed;
}

static void handleCommand(char* line) {
  // Trim trailing whitespace/CR
  size_t len = strlen(line);
  while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n' || line[len - 1] == ' ')) {
    line[--len] = '\0';
  }
  if (len == 0) return;

  if (strcmp(line, "PING") == 0) {
    Serial.println("PONG:LABGATE_ESP32S3:v1");
  } else if (strcmp(line, "RESET") == 0 || strcmp(line, "BUSY") == 0) {
    ledsOff();
    Serial.print("ACK:");
    Serial.println(line);
  } else if (strncmp(line, "ALLOW", 5) == 0 && (line[5] == '\0' || line[5] == ':')) {
    const char* arg = (line[5] == ':') ? (line + 6) : nullptr;
    unsigned long ms = parseDurationArg(arg);
    triggerLed(PIN_LED_GREEN, ms);
    Serial.print("ACK:ALLOW:");
    Serial.println(ms);
  } else if (strncmp(line, "DENY", 4) == 0 && (line[4] == '\0' || line[4] == ':')) {
    const char* arg = (line[4] == ':') ? (line + 5) : nullptr;
    unsigned long ms = parseDurationArg(arg);
    triggerLed(PIN_LED_RED, ms);
    Serial.print("ACK:DENY:");
    Serial.println(ms);
  }
}

static void pollSerial() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n') {
      if (!rxOverflow) {
        rxBuffer[rxLen] = '\0';
        handleCommand(rxBuffer);
      }
      rxLen = 0;
      rxOverflow = false;
    } else if (c != '\r' && !rxOverflow) {
      if (rxLen < sizeof(rxBuffer) - 1) {
        rxBuffer[rxLen++] = c;
      } else {
        // Overflow: discard all remaining bytes until next newline
        rxLen = 0;
        rxOverflow = true;
      }
    }
  }
}

static void pollRfid() {
  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) {
    return;
  }

  String uidStr = "";
  uidStr.reserve(rfid.uid.size * 2);
  for (byte i = 0; i < rfid.uid.size; i++) {
    char hexBuf[3];
    snprintf(hexBuf, sizeof(hexBuf), "%02X", rfid.uid.uidByte[i]);
    uidStr += hexBuf;
  }

  unsigned long now = millis();
  if (uidStr.length() > 0 && (uidStr != lastUid || (now - lastUidAtMs) >= CARD_DEBOUNCE_MS)) {
    lastUid = uidStr;
    lastUidAtMs = now;
    Serial.print("UID:");
    Serial.println(uidStr);
  }

  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
}

void setup() {
  pinMode(PIN_LED_GREEN, OUTPUT);
  pinMode(PIN_LED_RED, OUTPUT);
  ledsOff();

  Serial.begin(SERIAL_BAUD);
  unsigned long t0 = millis();
  while (!Serial && (millis() - t0) < 1500UL) {
    delay(10);
  }

  // Açılış LED öz-testi: önce Yeşil (300 ms), sonra Kırmızı (300 ms)
  writeLed(PIN_LED_GREEN, true);
  delay(300);
  writeLed(PIN_LED_GREEN, false);
  writeLed(PIN_LED_RED, true);
  delay(300);
  ledsOff();

  SPI.begin(PIN_SPI_SCK, PIN_SPI_MISO, PIN_SPI_MOSI, PIN_RC522_SS);
  rfid.PCD_Init();
  delay(50);

  byte ver = rfid.PCD_ReadRegister(rfid.VersionReg);
  if (ver == 0x00 || ver == 0xFF) {
    Serial.println("ERR:RC522_INIT_FAIL");
  }

  Serial.println("READY:LABGATE_ESP32S3:v1");
}

void loop() {
  pollSerial();

  if (ledTimerActive && (long)(millis() - ledOffAtMs) >= 0) {
    ledsOff();
  }

  pollRfid();
}

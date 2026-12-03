// Конечное устройство (Узел): отвечает на REQ телеметрией, выполняет CMD
// (неблокирующее мигание светодиодом) и подтверждает ACK.
// Сборка: PlatformIO, окружение [env:slave] (см. platformio.ini).
#include <Arduino.h>
#include <esp_now.h>
#include <WiFi.h>
#include <esp_mac.h>
#include <esp_system.h>  // esp_random() — на ядре 2.x не гарантирован через Arduino.h

#define LED_PIN 2  // Встроенный светодиод (GPIO 2)

// MAC-адрес Хаба (замените на свой!)
uint8_t hubMac[] = { 0x14, 0x33, 0x5C, 0x2F, 0xB8, 0xB8 };

const char* DEVICE_ID = "01";
const char* TOPIC = "sensors";
const char* SCHEMA = "v1";

// Переменные для неблокирующего мигания светодиодом
bool isLedActive = false;
unsigned long ledStartTime = 0;
unsigned long ledDuration = 0;

// Колбэк приёма ESP-NOW.
// Шлюз совместимости: ядро Arduino 3.x передаёт esp_now_recv_info_t,
// ядро 2.x (платформа espressif32@6.9.0) — MAC-адрес отправителя.
#if ESP_ARDUINO_VERSION >= ESP_ARDUINO_VERSION_VAL(3, 0, 0)
void OnDataRecv(const esp_now_recv_info_t* info, const uint8_t* incomingData, int len) {
  (void)info;
#else
void OnDataRecv(const uint8_t* mac, const uint8_t* incomingData, int len) {
  (void)mac;
#endif
  String msg = String((char*)incomingData).substring(0, len);

  // 1. Обработка планового запроса телеметрии
  if (msg == "REQ") {
    float mockTemp = random(200, 300) / 10.0;
    float mockHum = random(400, 700) / 10.0;

    // Timestamp: у ESP32 нет источника реального времени (RTC).
    // По спецификации v1.1 передаём 0 — сервер подставит NOW().
    unsigned long timestamp = 0;

    String payload = "TLM " + String(DEVICE_ID) + " " + String(TOPIC) + " "
                     + String(timestamp) + " " + String(SCHEMA) + " "
                     + String(mockTemp, 1) + " " + String(mockHum, 1);

    esp_now_send(hubMac, (uint8_t*)payload.c_str(), payload.length());
    Serial.println("TX: " + payload);
  }

  // 2. Обработка внеплановой команды (CMD)
  else if (msg.startsWith("CMD")) {
    Serial.println("RX CMD: " + msg);

    // Формат: CMD <DEV_ID> <CMD_ID> <CMD_TYPE> <ARG_1> ... <ARG_N>
    int space1 = msg.indexOf(' ');                    // после "CMD"
    int space2 = msg.indexOf(' ', space1 + 1);        // после DEV_ID
    int space3 = msg.indexOf(' ', space2 + 1);        // после CMD_ID
    int space4 = msg.indexOf(' ', space3 + 1);        // после CMD_TYPE

    if (space4 > 0) {
      String devId = msg.substring(space1 + 1, space2);
      String cmdId = msg.substring(space2 + 1, space3);
      String cmdType = msg.substring(space3 + 1, space4);
      String arg = msg.substring(space4 + 1);

      // Команда адресована другому узлу — игнорируем
      if (devId != DEVICE_ID) {
        Serial.println("IGNORED: command for device " + devId);
        return;
      }

      if (cmdType == "led") {
        // НЕБЛОКИРУЮЩИЙ ЗАПУСК
        ledDuration = arg.toInt();
        ledStartTime = millis();
        isLedActive = true;
        digitalWrite(LED_PIN, HIGH);  // Включаем сразу

        Serial.println("Action: LED ON for " + String(ledDuration) + " ms");

        // Отправляем ACK СРАЗУ, как только приняли команду к исполнению
        String ack = "ACK " + String(DEVICE_ID) + " " + cmdId + " OK";
        esp_now_send(hubMac, (uint8_t*)ack.c_str(), ack.length());
        Serial.println("TX: " + ack);
      } else {
        // Неизвестная команда — подтверждаем отказом (спека v1.1: OK | FAIL)
        String ack = "ACK " + String(DEVICE_ID) + " " + cmdId + " FAIL";
        esp_now_send(hubMac, (uint8_t*)ack.c_str(), ack.length());
        Serial.println("TX: " + ack);
      }
    }
  }
}

void setup() {
  Serial.begin(115200);
  // Аппаратный ГСЧ ESP32 — разные mock-данные после каждой перезагрузки
  randomSeed(esp_random());

  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);  // Изначально выключен

  WiFi.mode(WIFI_STA);
  esp_now_init();
  esp_now_register_recv_cb(OnDataRecv);

  esp_now_peer_info_t peerInfo = {};
  memcpy(peerInfo.peer_addr, hubMac, 6);
  peerInfo.channel = 0;
  peerInfo.encrypt = false;
  esp_now_add_peer(&peerInfo);

  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  Serial.printf("NODE MAC: %02X:%02X:%02X:%02X:%02X:%02X\n", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}

void loop() {
  // Неблокирующая проверка: не пора ли выключить светодиод?
  if (isLedActive && (millis() - ledStartTime >= ledDuration)) {
    digitalWrite(LED_PIN, LOW);
    isLedActive = false;
    Serial.println("Action: LED OFF");
  }
}

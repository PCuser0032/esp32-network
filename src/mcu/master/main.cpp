// Концентратор (Хаб): плановый опрос узла по ESP-NOW и мост ESP-NOW <-> UART.
// Сборка: PlatformIO, окружение [env:master] (см. platformio.ini).
#include <Arduino.h>
#include <esp_now.h>
#include <WiFi.h>
#include <esp_mac.h>

// MAC-адрес Узла (замените на свой!)
uint8_t nodeMac[] = { 0x20, 0xE7, 0xC8, 0xAD, 0x0C, 0xC8 };

// ТЗ: концентратор опрашивает контроллеры каждую минуту.
// Для ускорения отладки временно можно уменьшить (например, 5000).
const unsigned long POLL_INTERVAL = 60000;
unsigned long lastPoll = 0;

// Максимальная длина полезной нагрузки UART-фрейма (по спецификации протокола, §3)
const uint8_t MAX_PAYLOAD_LEN = 250;

// Буфер приема команд из UART.
// Кадр после 0xAA: 1(LEN) + 250(PAYLOAD) + 2(CRC) + 1(END) = 254 байта.
uint8_t rxBuf[255];
int rxIdx = 0;
bool rxFrame = false;

uint16_t calculateCRC16(const uint8_t *data, size_t length) {
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < length; i++) {
    crc ^= (uint16_t)data[i] << 8;
    for (uint8_t j = 0; j < 8; j++) {
      if (crc & 0x8000) crc = (crc << 1) ^ 0x1021;
      else crc <<= 1;
    }
  }
  return crc;
}

void sendUartFrame(String payload) {
  // Спека, §3: при длине > 250 байт отправка не производится, пишется лог
  if (payload.length() > MAX_PAYLOAD_LEN) {
    Serial.printf("ERR: payload too long (%d > %d), frame dropped\n",
                  payload.length(), MAX_PAYLOAD_LEN);
    return;
  }

  uint8_t len = payload.length();
  // Статические буферы вместо VLA — переносимо и предсказуемо по памяти
  uint8_t frame[MAX_PAYLOAD_LEN + 5];
  uint8_t dataToCrc[MAX_PAYLOAD_LEN + 1];

  frame[0] = 0xAA;
  frame[1] = len;
  for (int i = 0; i < len; i++) frame[2 + i] = payload[i];

  dataToCrc[0] = len;
  for (int i = 0; i < len; i++) dataToCrc[1 + i] = payload[i];

  uint16_t crc = calculateCRC16(dataToCrc, len + 1);
  frame[len + 2] = (crc >> 8) & 0xFF;
  frame[len + 3] = crc & 0xFF;
  frame[len + 4] = 0x55;

  Serial.write(frame, len + 5);
}

// Колбэк приёма ESP-NOW.
// Шлюз совместимости: ядро Arduino 3.x передаёт esp_now_recv_info_t,
// ядро 2.x (платформа espressif32@6.9.0) — MAC-адрес отправителя.
#if ESP_ARDUINO_VERSION >= ESP_ARDUINO_VERSION_VAL(3, 0, 0)
void OnDataRecv(const esp_now_recv_info_t *info, const uint8_t *incomingData, int len) {
  (void)info;
#else
void OnDataRecv(const uint8_t *mac, const uint8_t *incomingData, int len) {
  (void)mac;
#endif
  String payload = String((char *)incomingData).substring(0, len);
  sendUartFrame(payload);
}

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  esp_now_init();
  esp_now_register_recv_cb(OnDataRecv);

  esp_now_peer_info_t peerInfo = {};
  memcpy(peerInfo.peer_addr, nodeMac, 6);
  peerInfo.channel = 0;
  peerInfo.encrypt = false;
  esp_now_add_peer(&peerInfo);

  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  Serial.printf("HUB MAC: %02X:%02X:%02X:%02X:%02X:%02X\n", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}

void loop() {
  // 1. Плановый опрос узла
  if (millis() - lastPoll >= POLL_INTERVAL) {
    lastPoll = millis();
    const char *req = "REQ";
    esp_now_send(nodeMac, (uint8_t *)req, strlen(req));
  }

  // 2. Прием команд из UART и отправка на Узел
  while (Serial.available() > 0) {
    uint8_t b = Serial.read();

    if (b == 0xAA) {
      rxFrame = true;
      rxIdx = 0;
    } else if (rxFrame) {
      // Защита от переполнения буфера: некорректный кадр сбрасывается
      if (rxIdx >= (int)sizeof(rxBuf)) {
        Serial.println("ERR: UART frame too long, dropped");
        rxFrame = false;
        rxIdx = 0;
        continue;
      }

      rxBuf[rxIdx++] = b;

      // rxBuf[0] — байт длины (записан первым после 0xAA)
      uint8_t payloadLen = rxBuf[0];

      // Полный кадр после 0xAA: 1(LEN) + payloadLen(PAYLOAD) + 2(CRC) + 1(END)
      if (rxIdx >= (int)payloadLen + 4) {
        // Проверка стопового байта на ожидаемой позиции
        if (rxBuf[payloadLen + 3] != 0x55) {
          Serial.println("ERR: UART frame missing end byte 0x55");
          rxFrame = false;
          continue;
        }

        // Извлекаем принятую контрольную сумму (2 байта перед стоповым)
        uint16_t receivedCrc = ((uint16_t)rxBuf[payloadLen + 1] << 8) | rxBuf[payloadLen + 2];

        // Пересчитываем CRC от [LEN] + [PAYLOAD]
        uint16_t calculatedCrc = calculateCRC16(rxBuf, payloadLen + 1);

        if (receivedCrc != calculatedCrc) {
          Serial.printf("ERR: UART CRC mismatch (got 0x%04X, expected 0x%04X)\n",
                        receivedCrc, calculatedCrc);
          rxFrame = false;
          continue;
        }

        // Извлекаем полезную нагрузку (строку команды)
        String payloadStr = "";
        for (int i = 0; i < payloadLen; i++) {
          payloadStr += (char)rxBuf[1 + i];
        }

        // Отправляем чистую строку по ESP-NOW
        esp_now_send(nodeMac, (uint8_t *)payloadStr.c_str(), payloadStr.length());

        rxFrame = false;  // Кадр обработан
      }
    }
  }
}

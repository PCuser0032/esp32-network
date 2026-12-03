"""
Модуль транспортного уровня: UART-фрейминг.

Формат кадра (спецификация протокола v1.1, раздел 3):
    [START_BYTE 0xAA] [LENGTH] [PAYLOAD] [CRC16] [END_BYTE 0x55]

CRC-16/CCITT-FALSE считается от байтов [LENGTH] + [PAYLOAD].
Реализация побайтово идентична прошивке ESP32 (см. master.ino / slave.ino).
"""

import struct

START_BYTE = 0xAA
END_BYTE = 0x55
MAX_PAYLOAD_LEN = 250  # по спецификации v1.1 (лимит полезной нагрузки ESP-NOW)


def calculate_crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (полином 0x1021, начальное значение 0xFFFF, без отражения)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = (crc << 1) ^ 0x1021
            else:
                crc <<= 1
            crc &= 0xFFFF
    return crc


def build_frame(payload) -> bytes:
    """Собирает UART-фрейм из строки (или байтов).

    Бросает ValueError, если payload пуст или длиннее MAX_PAYLOAD_LEN.
    """
    if isinstance(payload, str):
        payload = payload.encode("ascii")
    if not 1 <= len(payload) <= MAX_PAYLOAD_LEN:
        raise ValueError(
            f"длина payload ({len(payload)}) вне диапазона [1..{MAX_PAYLOAD_LEN}]"
        )
    length = len(payload)
    crc = calculate_crc16(bytes([length]) + payload)
    return (
        bytes([START_BYTE, length])
        + payload
        + struct.pack(">H", crc)
        + bytes([END_BYTE])
    )


class FrameParser:
    """Потоковый разбор UART-фреймов.

    Экземпляр накапливает байты из потока. Метод feed() возвращает список
    результатов обработки:

        {"payload": str}           — валидный кадр, строка полезной нагрузки;
        {"error": "bad_crc"}       — кадр собран, но CRC не сошлась;
        {"error": "bad_end"}       — на позиции стоп-байта не 0x55;
        {"error": "bad_length"}    — некорректный байт длины (0 или > 250);
        {"error": "bad_encoding"}  — payload не является ASCII.
    """

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list:
        self._buffer.extend(data)
        results = []
        while True:
            start = self._buffer.find(START_BYTE)
            if start == -1:
                # В буфере нет стартового байта — это сплошной мусор.
                self._buffer.clear()
                return results
            if start > 0:
                del self._buffer[:start]

            if len(self._buffer) < 2:
                return results  # ждём байт длины

            length = self._buffer[1]
            if not 1 <= length <= MAX_PAYLOAD_LEN:
                results.append({"error": "bad_length", "detail": length})
                del self._buffer[:2]  # отрезаем невалидный заголовок
                continue

            frame_size = length + 5  # AA + LEN + PAYLOAD + CRC(2) + 55
            if len(self._buffer) < frame_size:
                return results  # кадр ещё не доехал

            if self._buffer[frame_size - 1] != END_BYTE:
                results.append({"error": "bad_end"})
                del self._buffer[:1]  # сдвиг на 1 байт, ищем следующий 0xAA
                continue

            frame = bytes(self._buffer[:frame_size])
            del self._buffer[:frame_size]

            payload = frame[2:-3]
            received_crc = struct.unpack(">H", frame[-3:-1])[0]
            calculated_crc = calculate_crc16(bytes([length]) + payload)
            if received_crc != calculated_crc:
                results.append({"error": "bad_crc"})
                continue

            try:
                results.append({"payload": payload.decode("ascii")})
            except UnicodeDecodeError:
                results.append({"error": "bad_encoding"})

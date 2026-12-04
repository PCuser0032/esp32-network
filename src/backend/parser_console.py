"""
Консольный (облегчённый) парсер UART: только транспортный уровень,
без БД и команд. Полезен для отладки канала.

Использует общий модуль framing.py — единую реализацию CRC/фрейминга.

Настройка порта: переменная окружения SERIAL_PORT (или файл .env).
"""

import os
import sys
import time
from datetime import datetime

import serial

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import load_env      # noqa: E402
from framing import FrameParser  # noqa: E402


def main():
    load_env()  # читает .env (не переопределяя переменные окружения)
    serial_port = os.environ.get("SERIAL_PORT", "COM4")
    baud_rate = int(os.environ.get("BAUD_RATE", "115200"))

    print(f"[{datetime.now().strftime('%H:%M:%S')}] Открываю порт {serial_port}...")
    try:
        ser = serial.Serial(serial_port, baud_rate, timeout=1)
    except Exception as e:
        print(f"Ошибка открытия порта: {e}")
        return

    parser = FrameParser()
    print(f"[{datetime.now().strftime('%H:%M:%S')}] "
          f"Ожидание данных... (Ctrl+C для выхода)\n")

    try:
        while True:
            if ser.in_waiting > 0:
                data = ser.read(ser.in_waiting)
                for result in parser.feed(data):
                    now = datetime.now().strftime('%H:%M:%S.%f')[:-3]
                    if "payload" in result:
                        print(f"[{now}] [+] CRC OK | {result['payload']}")
                    elif result.get("error") == "bad_crc":
                        print(f"[{now}] [-] Ошибка CRC! Кадр отброшен.")
                    else:
                        print(f"[{now}] [-] {result.get('error')}")
            else:
                time.sleep(0.01)
    except KeyboardInterrupt:
        print("\nЗавершение работы...")
        ser.close()


if __name__ == "__main__":
    main()

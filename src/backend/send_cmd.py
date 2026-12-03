"""
Утилита отправки команд бэкенду (parser.py) через TCP-сокет.

Использование:
    python send_cmd.py "CMD 01 101 led 2000"

Порт задаётся переменной окружения TCP_PORT (по умолчанию 65432).
"""

import os
import socket
import sys

TCP_HOST = "127.0.0.1"
TCP_PORT = int(os.environ.get("TCP_PORT", "65432"))


def main():
    if len(sys.argv) < 2:
        print('Использование: python send_cmd.py "CMD 01 101 led 2000"')
        sys.exit(1)

    cmd = " ".join(sys.argv[1:])
    if not cmd.startswith("CMD"):
        print('[-] Ошибка: команда должна начинаться с "CMD". '
              'Пример: "CMD 01 101 led 2000"')
        sys.exit(1)

    try:
        with socket.create_connection((TCP_HOST, TCP_PORT), timeout=5) as client:
            client.sendall(cmd.encode("ascii"))
            print(f"[*] Команда отправлена бэкенду: {cmd}")
    except ConnectionRefusedError:
        print("[-] Ошибка: Бэкенд (parser.py) не запущен или не слушает порт.")
        sys.exit(1)
    except OSError as e:
        print(f"[-] Ошибка соединения: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

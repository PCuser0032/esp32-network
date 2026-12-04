"""
Утилита отправки команд бэкенду (parser.py) через TCP-сокет.

Использование:
    python send_cmd.py "CMD 01 101 led 2000"

Порт задаётся переменной окружения TCP_PORT (по умолчанию 65432).
"""

import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import load_env  # noqa: E402

TCP_HOST = "127.0.0.1"


def main():
    if len(sys.argv) < 2:
        print('Использование: python send_cmd.py "CMD 01 101 led 2000"')
        sys.exit(1)

    cmd = " ".join(sys.argv[1:])
    if not cmd.startswith("CMD"):
        print('[-] Ошибка: команда должна начинаться с "CMD". '
              'Пример: "CMD 01 101 led 2000"')
        sys.exit(1)

    load_env()  # читает .env (не переопределяя переменные окружения)
    tcp_port = int(os.environ.get("TCP_PORT", "65432"))

    try:
        with socket.create_connection((TCP_HOST, tcp_port), timeout=5) as client:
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

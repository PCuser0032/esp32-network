"""
Загрузка конфигурации из переменных окружения и файла .env.

Единая реализация для всех скриптов бэкенда (parser.py, parser_console.py,
send_cmd.py), чтобы поведение конфигурации не расходилось между ними.
"""

import os


def load_env(path=".env"):
    """Загружает KEY=VALUE из файла, НЕ переопределяя уже заданные переменные окружения.

    Отсутствие файла — не ошибка (конфигурация может задаваться только окружением).
    """
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())
    except FileNotFoundError:
        pass

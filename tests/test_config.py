"""
Тесты загрузки конфигурации (config.py).

Покрывают единый механизм load_env(), используемый parser.py,
parser_console.py и send_cmd.py (исправление дефекта C2, ROADMAP 5.2):
чтение файла .env, приоритет переменных окружения, отсутствие файла.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from config import load_env  # noqa: E402


def test_load_env_reads_values(tmp_path, monkeypatch):
    """Строки KEY=VALUE из .env попадают в окружение; комментарии и пустые строки игнорируются."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SERIAL_PORT=COM7\nBAUD_RATE=9600\n# комментарий\n\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SERIAL_PORT", raising=False)
    monkeypatch.delenv("BAUD_RATE", raising=False)
    load_env(str(env_file))
    assert os.environ["SERIAL_PORT"] == "COM7"
    assert os.environ["BAUD_RATE"] == "9600"


def test_load_env_does_not_override_existing(tmp_path, monkeypatch):
    """Уже заданная переменная окружения приоритетнее значения из .env (setdefault-семантика)."""
    env_file = tmp_path / ".env"
    env_file.write_text("SERIAL_PORT=COM7\n", encoding="utf-8")
    monkeypatch.setenv("SERIAL_PORT", "COM5")
    load_env(str(env_file))
    assert os.environ["SERIAL_PORT"] == "COM5"  # окружение приоритетнее файла


def test_load_env_missing_file_is_noop(tmp_path):
    """Отсутствие файла .env — штатная ситуация: функция не бросает исключений."""
    load_env(str(tmp_path / "missing.env"))  # не должно бросать исключений

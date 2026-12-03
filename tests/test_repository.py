"""Тесты SQLiteRepository (in-memory база данных)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from db.repository import SQLiteRepository  # noqa: E402


@pytest.fixture
def repo():
    r = SQLiteRepository(":memory:")
    r.init_db()
    return r


# ------------------------------------------------------------
# Инициализация и справочники
# ------------------------------------------------------------

def test_init_seeds_reference_data(repo):
    assert repo.topic_is_allowed("sensors")
    assert not repo.topic_is_allowed("boiler")


def test_field_definitions(repo):
    fields = repo.get_field_definitions("sensors", "v1")
    assert fields == [
        {"name": "temperature", "type": "float"},
        {"name": "humidity", "type": "float"},
    ]
    assert repo.get_field_definitions("sensors", "v99") is None


# ------------------------------------------------------------
# Устройства
# ------------------------------------------------------------

def test_register_and_exists(repo):
    assert not repo.device_exists("01")
    repo.register_device("01")
    assert repo.device_exists("01")


def test_schema_lifecycle(repo):
    repo.register_device("01")
    assert repo.get_device_schema("01") is None
    repo.set_device_schema("01", "v1")
    assert repo.get_device_schema("01") == "v1"


# ------------------------------------------------------------
# Телеметрия
# ------------------------------------------------------------

def test_save_telemetry_sets_device_online(repo):
    repo.register_device("01")
    repo.save_telemetry(
        "01", {"temperature": 25.5},
        ts="2026-12-03T10:00:00", schema="v1", raw="TLM 01 sensors 0 v1 25.5 61.8",
    )
    row = repo.conn.execute(
        "SELECT status, last_seen_at FROM devices WHERE device_id = '01'"
    ).fetchone()
    assert row["status"] == "online"
    assert row["last_seen_at"] == "2026-12-03T10:00:00"

    row = repo.conn.execute(
        "SELECT payload, raw_string FROM telemetry WHERE device_id = '01'"
    ).fetchone()
    assert row["payload"] == '{"temperature": 25.5}'
    assert row["raw_string"] == "TLM 01 sensors 0 v1 25.5 61.8"


def test_save_telemetry_adopts_schema_once(repo):
    repo.register_device("01")
    repo.save_telemetry("01", {"temperature": 1.0}, schema="v1")
    repo.save_telemetry("01", {"temperature": 2.0}, schema="v9")
    assert repo.get_device_schema("01") == "v1"  # смена схемы — только миграцией


# ------------------------------------------------------------
# Offline-детекция
# ------------------------------------------------------------

def test_offline_detection(repo):
    repo.register_device("01")
    repo.save_telemetry("01", {"temperature": 1.0})
    assert repo.conn.execute(
        "SELECT status FROM devices WHERE device_id = '01'"
    ).fetchone()["status"] == "online"

    n = repo.set_devices_offline(-1)  # cutoff в будущем -> все online устарели
    assert n == 1
    assert repo.conn.execute(
        "SELECT status FROM devices WHERE device_id = '01'"
    ).fetchone()["status"] == "offline"


# ------------------------------------------------------------
# Команды (CMD/ACK)
# ------------------------------------------------------------

def test_commands_lifecycle(repo):
    repo.register_device("01")
    repo.add_command("101", "01", "led", "2000")
    row = repo.conn.execute(
        "SELECT status FROM commands WHERE proto_cmd_id = '101'"
    ).fetchone()
    assert row["status"] == "pending"

    assert repo.update_command_status("101", "sent") == 1
    assert repo.update_command_status("101", "ack") == 1
    # Повторное обновление завершённой команды не проходит
    assert repo.update_command_status("101", "ack") == 0


def test_stale_commands_fail(repo):
    repo.register_device("01")
    repo.add_command("102", "01", "led", "2000")
    n = repo.fail_stale_commands(-1)  # cutoff в будущем -> все старые
    assert n == 1
    row = repo.conn.execute(
        "SELECT status FROM commands WHERE proto_cmd_id = '102'"
    ).fetchone()
    assert row["status"] == "failed"


# ------------------------------------------------------------
# Audit
# ------------------------------------------------------------

def test_audit_log(repo):
    repo.audit("BAD_UART_CRC", "test")
    row = repo.conn.execute(
        "SELECT event, detail FROM audit_log ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert (row["event"], row["detail"]) == ("BAD_UART_CRC", "test")

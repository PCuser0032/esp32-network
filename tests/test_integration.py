"""Интеграционные тесты: UART-фрейминг -> логическая валидация -> репозиторий."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from db.repository import SQLiteRepository              # noqa: E402
from framing import FrameParser, build_frame            # noqa: E402
from parser import log_frame_error, process_message     # noqa: E402


@pytest.fixture
def repo():
    r = SQLiteRepository(":memory:")
    r.init_db()
    return r


def _feed_payload(frame_parser, repo, payload):
    """Прогоняет один payload через транспорт и обработку сообщений."""
    for result in frame_parser.feed(build_frame(payload)):
        if "payload" in result:
            process_message(repo, result["payload"])
        else:
            log_frame_error(repo, result)


def test_end_to_end_telemetry(repo):
    frame_parser = FrameParser()
    _feed_payload(frame_parser, repo, "TLM 01 sensors 0 v1 25.5 61.8")

    row = repo.conn.execute(
        "SELECT payload, schema_version FROM telemetry WHERE device_id = '01'"
    ).fetchone()
    assert row["schema_version"] == "v1"
    assert '"temperature": 25.5' in row["payload"]

    dev = repo.conn.execute(
        "SELECT status, current_schema_version FROM devices WHERE device_id = '01'"
    ).fetchone()
    assert dev["status"] == "online"
    assert dev["current_schema_version"] == "v1"


def test_end_to_end_unknown_topic_audited(repo):
    frame_parser = FrameParser()
    _feed_payload(frame_parser, repo, "TLM 01 boiler 0 v1 25.5 61.8")

    row = repo.conn.execute(
        "SELECT event FROM audit_log ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["event"] == "UNKNOWN_TOPIC"
    assert repo.conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0] == 0


def test_end_to_end_ack_updates_command(repo):
    repo.register_device("01")
    repo.add_command("101", "01", "led", "2000")

    frame_parser = FrameParser()
    _feed_payload(frame_parser, repo, "ACK 01 101 OK")

    row = repo.conn.execute(
        "SELECT status FROM commands WHERE proto_cmd_id = '101'"
    ).fetchone()
    assert row["status"] == "ack"


def test_end_to_end_bad_crc_audited(repo):
    frame_parser = FrameParser()
    frame = bytearray(build_frame("TLM 01 sensors 0 v1 25.5 61.8"))
    frame[-2] ^= 0xFF  # портим CRC
    for result in frame_parser.feed(bytes(frame)):
        log_frame_error(repo, result)

    row = repo.conn.execute(
        "SELECT event FROM audit_log ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["event"] == "BAD_UART_CRC"

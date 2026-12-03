"""Тесты логической валидации сообщений (protocol.py, спека v1.1 §4.1)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from protocol import ValidationError, parse_ack, parse_cmd, parse_tlm  # noqa: E402


class FakeRepo:
    """Минимальная «утиная» реализация интерфейса репозитория."""

    def __init__(self, devices=None, topics=None, fields=None, schemas=None):
        self.devices = set(devices or [])
        self.topics = set(topics or ["sensors"])
        self.fields = fields or {"v1": [
            {"name": "temperature", "type": "float"},
            {"name": "humidity", "type": "float"},
        ]}
        self.device_schemas = dict(schemas or {})
        self.set_calls = []

    def topic_is_allowed(self, topic):
        return topic in self.topics

    def device_exists(self, device_id):
        return device_id in self.devices

    def get_device_schema(self, device_id):
        return self.device_schemas.get(device_id)

    def set_device_schema(self, device_id, schema):
        self.device_schemas[device_id] = schema
        self.set_calls.append((device_id, schema))

    def get_field_definitions(self, topic, schema):
        return self.fields.get(schema)


# ------------------------------------------------------------
# TLM
# ------------------------------------------------------------

def test_tlm_happy_path():
    repo = FakeRepo(devices={"01"})
    dev_id, topic, schema, payload, ts = parse_tlm(
        repo, "TLM 01 sensors 0 v1 25.5 61.8"
    )
    assert (dev_id, topic, schema) == ("01", "sensors", "v1")
    assert payload == {"temperature": 25.5, "humidity": 61.8}
    assert ts is None  # '0' -> серверное время


def test_tlm_unix_timestamp_converted():
    repo = FakeRepo(devices={"01"})
    *_, ts = parse_tlm(repo, "TLM 01 sensors 1714132801 v1 25.5 61.8")
    assert ts == "2024-04-26T12:00:01+00:00"


def test_tlm_unknown_header():
    repo = FakeRepo(devices={"01"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "XYZ 01 sensors 0 v1 25.5")
    assert e.value.code == "UNKNOWN_HEADER"


def test_tlm_unknown_topic():
    repo = FakeRepo(devices={"01"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 01 boiler 0 v1 25.5")
    assert e.value.code == "UNKNOWN_TOPIC"


def test_tlm_unknown_device():
    repo = FakeRepo()
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 99 sensors 0 v1 25.5 61.8")
    assert e.value.code == "UNKNOWN_DEVICE"
    assert e.value.detail == "99"


def test_tlm_schema_mismatch():
    repo = FakeRepo(devices={"01"}, schemas={"01": "v2"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 01 sensors 0 v1 25.5 61.8")
    assert e.value.code == "SCHEMA_MISMATCH"


def test_tlm_first_packet_adopts_schema():
    repo = FakeRepo(devices={"01"})
    parse_tlm(repo, "TLM 01 sensors 0 v1 25.5 61.8")
    assert repo.device_schemas["01"] == "v1"


def test_tlm_type_error():
    repo = FakeRepo(devices={"01"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 01 sensors 0 v1 abc 61.8")
    assert e.value.code == "TYPE_ERROR"


def test_tlm_empty_field_becomes_null():
    repo = FakeRepo(devices={"01"})
    # Пустое поле кодируется двойным пробелом
    *_, payload, _ts = parse_tlm(repo, "TLM 01 sensors 0 v1 25.5  61.8")
    assert payload["temperature"] == 25.5
    assert payload["humidity"] is None


def test_tlm_missing_field_becomes_null():
    repo = FakeRepo(devices={"01"})
    *_, payload, _ts = parse_tlm(repo, "TLM 01 sensors 0 v1 25.5")
    assert payload == {"temperature": 25.5, "humidity": None}


def test_tlm_extra_values_ignored():
    repo = FakeRepo(devices={"01"})
    *_, payload, _ts = parse_tlm(repo, "TLM 01 sensors 0 v1 25.5 61.8 99.9")
    assert payload == {"temperature": 25.5, "humidity": 61.8}


# ------------------------------------------------------------
# ACK
# ------------------------------------------------------------

def test_ack_happy_path():
    repo = FakeRepo()
    assert parse_ack(repo, "ACK 01 42 OK") == ("01", "42", "OK")


def test_ack_fail_status():
    repo = FakeRepo()
    assert parse_ack(repo, "ACK 01 42 FAIL") == ("01", "42", "FAIL")


def test_ack_bad_status():
    repo = FakeRepo()
    with pytest.raises(ValidationError) as e:
        parse_ack(repo, "ACK 01 42 MAYBE")
    assert e.value.code == "BAD_STATUS"


def test_ack_malformed():
    repo = FakeRepo()
    with pytest.raises(ValidationError) as e:
        parse_ack(repo, "ACK 01 42")
    assert e.value.code == "MALFORMED"


# ------------------------------------------------------------
# CMD
# ------------------------------------------------------------

def test_cmd_parsing():
    dev_id, cmd_id, cmd_type, arg = parse_cmd("CMD 01 101 led 2000")
    assert (dev_id, cmd_id, cmd_type, arg) == ("01", "101", "led", "2000")


def test_cmd_with_multiword_arg():
    *_, arg = parse_cmd("CMD 01 101 set_interval 30 5")
    assert arg == "30 5"


def test_cmd_rejects_non_cmd():
    with pytest.raises(ValidationError):
        parse_cmd("TLM 01 sensors 0 v1 1.0")


def test_cmd_too_short():
    with pytest.raises(ValidationError) as e:
        parse_cmd("CMD 01 101 led")
    assert e.value.code == "MALFORMED"

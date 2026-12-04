"""
Тесты логической валидации сообщений (protocol.py, спека §4.1).

Покрывают конвейер разбора TLM/ACK/CMD: все коды сброса (MALFORMED,
UNKNOWN_HEADER, UNKNOWN_TOPIC, UNKNOWN_DEVICE, SCHEMA_MISMATCH, TYPE_ERROR,
BAD_STATUS), обработку timestamp и пустых полей, приём версии схемы.
Протокольные функции тестируются с FakeRepo — «утиной» реализацией
интерфейса репозитория, реальная БД не требуется.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from protocol import ValidationError, parse_ack, parse_cmd, parse_tlm  # noqa: E402


class FakeRepo:
    """Минимальная «утиная» реализация интерфейса репозитория для protocol.py.

    Хранит в памяти устройства, whitelist топиков, описания полей схем
    и версии схем устройств — ровно то, что используют parse_tlm/parse_ack.
    """

    def __init__(self, devices=None, topics=None, fields=None, schemas=None):
        self.devices = set(devices or [])
        self.topics = set(topics or ["sensors"])
        self.fields = fields or {"v1": [
            {"name": "temperature", "type": "float"},
            {"name": "humidity", "type": "float"},
        ]}
        self.device_schemas = dict(schemas or {})
        self.set_calls = []  # журнал вызовов set_device_schema для проверок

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
    """Валидный TLM: поля распознаются, значения приводятся к типам, timestamp=0 -> None (серверное время)."""
    repo = FakeRepo(devices={"01"})
    dev_id, topic, schema, payload, ts = parse_tlm(
        repo, "TLM 01 sensors 0 v1 25.5 61.8"
    )
    assert (dev_id, topic, schema) == ("01", "sensors", "v1")
    assert payload == {"temperature": 25.5, "humidity": 61.8}
    assert ts is None  # '0' -> серверное время


def test_tlm_unix_timestamp_converted():
    """Unix-время из пакета конвертируется в ISO-строку UTC (спека §1: timestamp)."""
    repo = FakeRepo(devices={"01"})
    *_, ts = parse_tlm(repo, "TLM 01 sensors 1714132801 v1 25.5 61.8")
    assert ts == "2024-04-26T12:00:01+00:00"


def test_tlm_unknown_header():
    """Заголовок, отличный от TLM, сбрасывает пакет с кодом UNKNOWN_HEADER (спека §4.1)."""
    repo = FakeRepo(devices={"01"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "XYZ 01 sensors 0 v1 25.5")
    assert e.value.code == "UNKNOWN_HEADER"


def test_tlm_unknown_topic():
    """Топик вне whitelist (topic_mappings) сбрасывает пакет с кодом UNKNOWN_TOPIC (спека §4.1)."""
    repo = FakeRepo(devices={"01"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 01 boiler 0 v1 25.5")
    assert e.value.code == "UNKNOWN_TOPIC"


def test_tlm_unknown_device():
    """Неизвестный DEV_ID сбрасывает пакет с кодом UNKNOWN_DEVICE; detail содержит идентификатор (для авто-регистрации)."""
    repo = FakeRepo()
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 99 sensors 0 v1 25.5 61.8")
    assert e.value.code == "UNKNOWN_DEVICE"
    assert e.value.detail == "99"


def test_tlm_schema_mismatch():
    """Версия схемы пакета отличается от принятой устройством — сброс SCHEMA_MISMATCH (спека §4.1)."""
    repo = FakeRepo(devices={"01"}, schemas={"01": "v2"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 01 sensors 0 v1 25.5 61.8")
    assert e.value.code == "SCHEMA_MISMATCH"


def test_tlm_first_packet_adopts_schema():
    """Первая посылка устройства фиксирует его версию схемы (set_device_schema)."""
    repo = FakeRepo(devices={"01"})
    parse_tlm(repo, "TLM 01 sensors 0 v1 25.5 61.8")
    assert repo.device_schemas["01"] == "v1"


def test_tlm_type_error():
    """Значение, не приводимое к типу схемы (abc -> float), сбрасывает пакет с кодом TYPE_ERROR."""
    repo = FakeRepo(devices={"01"})
    with pytest.raises(ValidationError) as e:
        parse_tlm(repo, "TLM 01 sensors 0 v1 abc 61.8")
    assert e.value.code == "TYPE_ERROR"


def test_tlm_empty_field_becomes_null():
    """Пустое поле (двойной пробел) сохраняется как NULL, соседние значения не смещаются (спека §2.1)."""
    repo = FakeRepo(devices={"01"})
    # Пустое поле кодируется двойным пробелом
    *_, payload, _ts = parse_tlm(repo, "TLM 01 sensors 0 v1 25.5  61.8")
    assert payload["temperature"] == 25.5
    assert payload["humidity"] is None


def test_tlm_missing_field_becomes_null():
    """Недостающее значение заполняется NULL без ошибки (спека §4.1: недостающие поля -> NULL)."""
    repo = FakeRepo(devices={"01"})
    *_, payload, _ts = parse_tlm(repo, "TLM 01 sensors 0 v1 25.5")
    assert payload == {"temperature": 25.5, "humidity": None}


def test_tlm_extra_values_ignored():
    """Значения сверх описания схемы игнорируются — пакет не сбрасывается."""
    repo = FakeRepo(devices={"01"})
    *_, payload, _ts = parse_tlm(repo, "TLM 01 sensors 0 v1 25.5 61.8 99.9")
    assert payload == {"temperature": 25.5, "humidity": 61.8}


# ------------------------------------------------------------
# ACK
# ------------------------------------------------------------

def test_ack_happy_path():
    """Валидный ACK разбирается в тройку (dev_id, cmd_id, status)."""
    repo = FakeRepo()
    assert parse_ack(repo, "ACK 01 42 OK") == ("01", "42", "OK")


def test_ack_fail_status():
    """Статус FAIL распознаётся как валидный (спека §2.3: OK | FAIL)."""
    repo = FakeRepo()
    assert parse_ack(repo, "ACK 01 42 FAIL") == ("01", "42", "FAIL")


def test_ack_bad_status():
    """Неизвестный статус (MAYBE) сбрасывает ACK с кодом BAD_STATUS."""
    repo = FakeRepo()
    with pytest.raises(ValidationError) as e:
        parse_ack(repo, "ACK 01 42 MAYBE")
    assert e.value.code == "BAD_STATUS"


def test_ack_malformed():
    """ACK с числом полей меньше 4 сбрасывается с кодом MALFORMED."""
    repo = FakeRepo()
    with pytest.raises(ValidationError) as e:
        parse_ack(repo, "ACK 01 42")
    assert e.value.code == "MALFORMED"


# ------------------------------------------------------------
# CMD
# ------------------------------------------------------------

def test_cmd_parsing():
    """Команда CMD разбирается в (dev_id, cmd_id, cmd_type, arg) (спека §2.2)."""
    dev_id, cmd_id, cmd_type, arg = parse_cmd("CMD 01 101 led 2000")
    assert (dev_id, cmd_id, cmd_type, arg) == ("01", "101", "led", "2000")


def test_cmd_with_multiword_arg():
    """Несколько слов после типа команды склеиваются в один аргумент."""
    *_, arg = parse_cmd("CMD 01 101 set_interval 30 5")
    assert arg == "30 5"


def test_cmd_rejects_non_cmd():
    """Строка без заголовка CMD не принимается как команда."""
    with pytest.raises(ValidationError):
        parse_cmd("TLM 01 sensors 0 v1 1.0")


def test_cmd_too_short():
    """Команда без аргумента (меньше 5 полей) сбрасывается с кодом MALFORMED."""
    with pytest.raises(ValidationError) as e:
        parse_cmd("CMD 01 101 led")
    assert e.value.code == "MALFORMED"

"""
Модуль логического уровня: разбор и валидация сообщений протокола.

Реализует конвейер валидации из спецификации v1.1, раздел 4.1
(проверки выполняются на сервере, после транспортного уровня framing.py).

Функции зависят только от «утиного» интерфейса репозитория
(topic_is_allowed, device_exists, get_device_schema, set_device_schema,
get_field_definitions), поэтому легко тестируются с фейковой реализацией
(см. tests/test_protocol.py).
"""

from datetime import datetime, timezone


class ValidationError(Exception):
    """Ошибка валидации сообщения. `code` — код инцидента для лога/audit_log."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _convert_value(raw: str, type_name: str):
    try:
        if type_name == "float":
            return float(raw)
        if type_name == "int":
            return int(raw)
        return raw  # "string" и неизвестные типы — как строку
    except ValueError:
        raise ValidationError(
            "TYPE_ERROR", f"не удалось привести '{raw}' к типу {type_name}"
        )


def _resolve_timestamp(ts_field: str):
    """Поле '0' или пустое -> None (сервер подставит NOW()).
    Иначе Unix-время -> ISO-строка в UTC. Невалидное значение не роняет пакет."""
    if not ts_field or ts_field == "0":
        return None
    try:
        return datetime.fromtimestamp(int(ts_field), tz=timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def parse_tlm(repo, payload_str: str):
    """Валидирует TLM-сообщение и собирает словарь значений по схеме.

    Возвращает кортеж (dev_id, topic, schema, payload_dict, ts_iso).
    Бросает ValidationError с кодом инцидента при сбросе пакета.
    """
    # Пустые поля кодируются двойным пробелом — используем split(' '),
    # чтобы не потерять их (в отличие от split()).
    parts = payload_str.split(" ")
    if len(parts) < 6:
        raise ValidationError(
            "MALFORMED", f"ожидалось >= 6 полей, получено {len(parts)}"
        )

    header, dev_id, topic, ts_field, schema = parts[:5]
    values = parts[5:]

    if header != "TLM":
        raise ValidationError("UNKNOWN_HEADER", header)

    if not repo.topic_is_allowed(topic):
        raise ValidationError("UNKNOWN_TOPIC", topic)

    if not repo.device_exists(dev_id):
        raise ValidationError("UNKNOWN_DEVICE", dev_id)

    device_schema = repo.get_device_schema(dev_id)
    if device_schema is None:
        # Первая посылка устройства — принимаем его версию схемы.
        repo.set_device_schema(dev_id, schema)
    elif device_schema != schema:
        raise ValidationError(
            "SCHEMA_MISMATCH", f"устройство: {device_schema}, пакет: {schema}"
        )

    fields = repo.get_field_definitions(topic, schema)
    if not fields:
        raise ValidationError("UNKNOWN_SCHEMA", f"{topic}/{schema}")

    payload = {}
    for i, field in enumerate(fields):
        raw = values[i] if i < len(values) else None
        if raw is None or raw == "":
            payload[field["name"]] = None  # недостающее поле -> NULL
        else:
            payload[field["name"]] = _convert_value(raw, field.get("type", "string"))
    # Лишние значения (сверх схемы) игнорируются.

    return dev_id, topic, schema, payload, _resolve_timestamp(ts_field)


def parse_ack(repo, payload_str: str):
    """Валидирует ACK-сообщение. Возвращает (dev_id, cmd_id, status)."""
    parts = payload_str.split()
    if len(parts) != 4:
        raise ValidationError(
            "MALFORMED", f"ожидалось 4 поля, получено {len(parts)}"
        )

    header, dev_id, cmd_id, status = parts
    if header != "ACK":
        raise ValidationError("UNKNOWN_HEADER", header)
    if status not in ("OK", "FAIL"):
        raise ValidationError("BAD_STATUS", status)
    return dev_id, cmd_id, status


def parse_cmd(cmd_str: str):
    """Валидирует строку команды (приходит из TCP).
    Возвращает (dev_id, cmd_id, cmd_type, arg)."""
    parts = cmd_str.split()
    if len(parts) < 5:
        raise ValidationError(
            "MALFORMED",
            f"формат: CMD <DEV_ID> <CMD_ID> <CMD_TYPE> <ARG...>, "
            f"получено {len(parts)} полей",
        )
    header, dev_id, cmd_id, cmd_type = parts[:4]
    arg = " ".join(parts[4:])
    if header != "CMD":
        raise ValidationError("UNKNOWN_HEADER", header)
    return dev_id, cmd_id, cmd_type, arg

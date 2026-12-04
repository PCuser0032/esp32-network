"""
Слой доступа к данным (Repository Pattern).

Интерфейс TelemetryRepository изолирует код парсера от конкретной СУБД:
сейчас используется SQLite (MVP), в планах — PostgreSQL с JSONB (веха 4.2).

Схема данных соответствует ER-диаграмме artifacts/diagrams/d1-er.mermaid
(с сокращениями для MVP: таблица device_schema_transitions отложена).
"""

import json
import logging
import sqlite3
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1  # версия схемы БД (для будущих миграций)

# ==========================================
# 1. Интерфейс (Абстракция)
# ==========================================


class TelemetryRepository(ABC):
    """Контракт хранилища телеметрии."""

    @abstractmethod
    def init_db(self) -> None:
        """Создает таблицы и справочники, если их нет."""

    @abstractmethod
    def device_exists(self, device_id: str) -> bool: ...

    @abstractmethod
    def register_device(self, device_id: str, type_id: int = 1) -> None: ...

    @abstractmethod
    def topic_is_allowed(self, topic: str) -> bool: ...

    @abstractmethod
    def get_device_schema(self, device_id: str): ...

    @abstractmethod
    def set_device_schema(self, device_id: str, schema: str) -> None: ...

    @abstractmethod
    def get_field_definitions(self, topic: str, schema: str): ...

    @abstractmethod
    def save_telemetry(self, device_id: str, payload: dict,
                       ts: str = None, schema: str = None,
                       raw: str = None) -> None: ...

    @abstractmethod
    def add_command(self, cmd_id: str, device_id: str, cmd_type: str,
                    arg: str = "") -> bool: ...

    @abstractmethod
    def update_command_status(self, device_id: str, cmd_id: str,
                              status: str) -> int: ...

    @abstractmethod
    def set_devices_offline(self, timeout_seconds: int) -> int: ...

    @abstractmethod
    def fail_stale_commands(self, timeout_seconds: int) -> int: ...

    @abstractmethod
    def audit(self, event: str, detail: str = "") -> None: ...


# ==========================================
# 2. Реализация для SQLite (MVP)
# ==========================================

_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_types (
    type_id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_name TEXT NOT NULL UNIQUE,
    description TEXT
);

-- Реестр версий схем: JSON-описание полей (позиция задаётся порядком в массиве)
CREATE TABLE IF NOT EXISTS schema_versions (
    schema_id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id INTEGER NOT NULL REFERENCES device_types(type_id),
    version TEXT NOT NULL,
    field_definitions TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    UNIQUE (type_id, version)
);

-- Маршрутизация topic -> тип устройства (whitelist)
CREATE TABLE IF NOT EXISTS topic_mappings (
    topic_name TEXT PRIMARY KEY,
    type_id INTEGER NOT NULL REFERENCES device_types(type_id),
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    type_id INTEGER NOT NULL DEFAULT 1 REFERENCES device_types(type_id),
    status TEXT NOT NULL DEFAULT 'offline',
    current_schema_version TEXT,
    last_seen_at TEXT
);

CREATE TABLE IF NOT EXISTS telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL REFERENCES devices(device_id),
    schema_version TEXT,
    ts TEXT NOT NULL,
    payload TEXT NOT NULL,
    raw_string TEXT
);

CREATE INDEX IF NOT EXISTS idx_telemetry_dev_ts ON telemetry (device_id, ts);

-- Журнал команд: pending -> sent -> ack | failed
CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proto_cmd_id TEXT NOT NULL,
    device_id TEXT NOT NULL REFERENCES devices(device_id),
    command_type TEXT NOT NULL,
    arg TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_commands_status ON commands (status);

-- Универсальный журнал инцидентов (валидация, CRC и т.д.)
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);
"""


class SQLiteRepository(TelemetryRepository):
    """Реализация для SQLite (MVP).

    Соединение разделяется потоками (check_same_thread=False) и защищено
    локом — каждая операция короткая и атомарная.
    """

    def __init__(self, db_path="iot.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()

    # ------------------------------------------------------------
    # Инициализация и миграции
    # ------------------------------------------------------------

    def init_db(self):
        with self._lock, self.conn:
            self.conn.executescript(_BASE_SCHEMA)
            self._upgrade_existing_db()
            self._migrate()
            self._seed()
        logger.info("SQLite initialized successfully (%s).", self.db_path)

    def _upgrade_existing_db(self):
        """Дополняет старые таблицы (БД этапов 2-3) недостающими колонками."""
        self._add_column_if_missing("devices", "type_id", "INTEGER NOT NULL DEFAULT 1")
        self._add_column_if_missing("devices", "current_schema_version", "TEXT")
        self._add_column_if_missing("telemetry", "schema_version", "TEXT")
        self._add_column_if_missing("telemetry", "raw_string", "TEXT")

        # C1: в старых БД могли остаться активные дубликаты (device_id, proto_cmd_id).
        # Оставляем последнюю строку каждой пары, более старые активные помечаем failed.
        self.conn.execute(
            """
            UPDATE commands SET status = 'failed', updated_at = ?
            WHERE status IN ('pending', 'sent')
              AND id NOT IN (
                  SELECT MAX(id) FROM commands
                  WHERE status IN ('pending', 'sent')
                  GROUP BY device_id, proto_cmd_id
              )
            """,
            (datetime.now().isoformat(),),
        )
        # Защита от повторного создания активного дубликата (partial unique index)
        self.conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_commands_active_cmd
            ON commands (device_id, proto_cmd_id)
            WHERE status IN ('pending', 'sent')
            """
        )

    def _add_column_if_missing(self, table, column, ddl):
        cols = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")

    def _migrate(self):
        """Простейшие версионные миграции (таблица schema_migrations)."""
        current = self.conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
        ).fetchone()["v"]
        if current < SCHEMA_VERSION:
            # v1 — текущая схема; создана идемпотентно в _BASE_SCHEMA.
            # Будущие версии добавляются здесь последовательными шагами.
            self.conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, datetime.now().isoformat()),
            )

    def _seed(self):
        """Справочники по умолчанию: тип 'sensors', схема v1, маршрут topic."""
        self.conn.execute(
            "INSERT OR IGNORE INTO device_types (type_id, type_name, description) "
            "VALUES (1, 'sensors', 'Датчики температуры и влажности (mock)')"
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO schema_versions "
            "(type_id, version, field_definitions, is_active) VALUES (1, 'v1', ?, 1)",
            (json.dumps([
                {"name": "temperature", "type": "float"},
                {"name": "humidity", "type": "float"},
            ]),),
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO topic_mappings (topic_name, type_id, is_active) "
            "VALUES ('sensors', 1, 1)"
        )

    # ------------------------------------------------------------
    # Справочники и устройства
    # ------------------------------------------------------------

    def device_exists(self, device_id: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            return row is not None

    def register_device(self, device_id: str, type_id: int = 1) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO devices (device_id, type_id, status) "
                "VALUES (?, ?, 'offline')",
                (device_id, type_id),
            )

    def topic_is_allowed(self, topic: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM topic_mappings WHERE topic_name = ? AND is_active = 1",
                (topic,),
            ).fetchone()
            return row is not None

    def get_device_schema(self, device_id: str):
        with self._lock:
            row = self.conn.execute(
                "SELECT current_schema_version FROM devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()
            return row["current_schema_version"] if row else None

    def set_device_schema(self, device_id: str, schema: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "UPDATE devices SET current_schema_version = ? WHERE device_id = ?",
                (schema, device_id),
            )

    def get_field_definitions(self, topic: str, schema: str):
        """Возвращает список полей схемы [{'name':..., 'type':...}] или None."""
        with self._lock:
            row = self.conn.execute(
                """
                SELECT sv.field_definitions
                FROM topic_mappings tm
                JOIN schema_versions sv ON sv.type_id = tm.type_id
                WHERE tm.topic_name = ? AND tm.is_active = 1
                  AND sv.version = ? AND sv.is_active = 1
                """,
                (topic, schema),
            ).fetchone()
            return json.loads(row["field_definitions"]) if row else None

    # ------------------------------------------------------------
    # Телеметрия
    # ------------------------------------------------------------

    def save_telemetry(self, device_id: str, payload: dict,
                       ts: str = None, schema: str = None,
                       raw: str = None) -> None:
        ts = ts or datetime.now().isoformat()
        with self._lock, self.conn:
            # UPSERT устройства: online + last_seen_at; схему принимаем
            # только при первом появлении (смену схемы ведёт транзакция миграций).
            self.conn.execute(
                """
                INSERT INTO devices
                    (device_id, type_id, status, last_seen_at, current_schema_version)
                VALUES (?, 1, 'online', ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    status = 'online',
                    last_seen_at = excluded.last_seen_at,
                    current_schema_version = COALESCE(
                        devices.current_schema_version, excluded.current_schema_version)
                """,
                (device_id, ts, schema),
            )
            self.conn.execute(
                "INSERT INTO telemetry (device_id, schema_version, ts, payload, raw_string) "
                "VALUES (?, ?, ?, ?, ?)",
                (device_id, schema, ts, json.dumps(payload), raw),
            )

    # ------------------------------------------------------------
    # Команды (CMD/ACK)
    # ------------------------------------------------------------

    def add_command(self, cmd_id: str, device_id: str, cmd_type: str,
                    arg: str = "") -> bool:
        """Добавляет команду в журнал со статусом pending.

        Возвращает False, если для пары (device_id, cmd_id) уже есть
        незавершённая команда (pending/sent) — дубликат отклоняется.
        """
        with self._lock, self.conn:
            active = self.conn.execute(
                "SELECT 1 FROM commands "
                "WHERE device_id = ? AND proto_cmd_id = ? "
                "AND status IN ('pending', 'sent')",
                (device_id, cmd_id),
            ).fetchone()
            if active:
                return False
            self.conn.execute(
                "INSERT INTO commands "
                "(proto_cmd_id, device_id, command_type, arg, status, created_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?)",
                (cmd_id, device_id, cmd_type, arg, datetime.now().isoformat()),
            )
            return True

    def update_command_status(self, device_id: str, cmd_id: str,
                              status: str) -> int:
        """Обновляет статус незавершённой команды пары (device_id, cmd_id).

        Возвращает число изменённых строк.
        """
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE commands SET status = ?, updated_at = ? "
                "WHERE device_id = ? AND proto_cmd_id = ? "
                "AND status IN ('pending', 'sent')",
                (status, datetime.now().isoformat(), device_id, cmd_id),
            )
            return cur.rowcount

    # ------------------------------------------------------------
    # Фоновое обслуживание
    # ------------------------------------------------------------

    def set_devices_offline(self, timeout_seconds: int) -> int:
        """Переводит в offline устройства, от которых нет данных дольше таймаута."""
        cutoff = (datetime.now() - timedelta(seconds=timeout_seconds)).isoformat()
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE devices SET status = 'offline' "
                "WHERE status = 'online' AND last_seen_at IS NOT NULL "
                "AND last_seen_at < ?",
                (cutoff,),
            )
            return cur.rowcount

    def fail_stale_commands(self, timeout_seconds: int) -> int:
        """Помечает failed команды, не получившие ACK за время таймаута."""
        cutoff = (datetime.now() - timedelta(seconds=timeout_seconds)).isoformat()
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE commands SET status = 'failed', updated_at = ? "
                "WHERE status IN ('pending', 'sent') AND created_at < ?",
                (datetime.now().isoformat(), cutoff),
            )
            return cur.rowcount

    def audit(self, event: str, detail: str = "") -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO audit_log (event, detail, created_at) VALUES (?, ?, ?)",
                (event, detail, datetime.now().isoformat()),
            )


# ==========================================
# 3. Фабрика (Выбор БД по конфигу)
# ==========================================


def get_repository(db_type="sqlite", **kwargs):
    if db_type == "sqlite":
        return SQLiteRepository(**kwargs)
    elif db_type == "postgres":
        raise NotImplementedError("PostgreSQL adapter not implemented yet")
    else:
        raise ValueError(f"Unknown DB type: {db_type}")

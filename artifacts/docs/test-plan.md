# Тест-план: автоматизированные тесты бэкенда

> Описывает состав, назначение и трассируемость автоматизированных тестов серверной части (`src/backend/`, Python). Прошивки ESP32 автоматическими тестами не покрываются — их проверка описана в [руководстве по развёртыванию](./deployment-guide.md) (полевые испытания, ROADMAP 4.4).

## 1. Назначение

Автотесты защищают серверную часть от регрессий на трёх уровнях: транспортный (UART-фрейминг), логический (валидация сообщений), хранение (репозиторий БД). Прогон **не требует оборудования**: используются синтетические кадры и in-memory SQLite.

## 2. Окружение и запуск

| Параметр | Значение |
|---|---|
| Каталог тестов | `tests/` (корень репозитория) |
| Framework | pytest (`src/backend/requirements-dev.txt`) |
| Конфигурация запуска | `pytest.ini` (корень): `-v --tb=short`, `testpaths = tests` |
| Требования | Python 3.11+ |

```powershell
pip install -r src/backend/requirements-dev.txt
pytest                                          # все тесты (из корня)
pytest tests/test_framing.py                    # один файл
pytest tests/test_framing.py::test_crc16_known_vector   # один тест
```

## 3. Обзор тестов

| Файл | Тестов | Что проверяет |
|---|---|---|
| `test_framing.py` | 13 | CRC-16/CCITT-FALSE (эталонный вектор `0x29B1` для `"123456789"`); структуру кадра `AA\|LEN\|PAYLOAD\|CRC16\|55`; round-trip; мусор перед кадром; разбор потока по одному байту; несколько кадров подряд; ошибки `bad_crc` / `bad_end` / `bad_length` / `bad_encoding`; ограничения длины payload |
| `test_protocol.py` | 19 | Конвейер валидации спеки §4.1: `MALFORMED`, `UNKNOWN_HEADER`, `UNKNOWN_TOPIC`, `UNKNOWN_DEVICE`, `SCHEMA_MISMATCH`, `TYPE_ERROR`; timestamp (`0` → серверное время, Unix → ISO UTC); пустые поля → `NULL`; приём версии схемы при первой посылке; лишние значения; ACK (`OK`/`FAIL`/`BAD_STATUS`/`MALFORMED`); парсинг CMD |
| `test_repository.py` | 13 | Инициализация БД и seed справочников; регистрация устройств; жизненный цикл версии схемы; UPSERT телеметрии (online/last_seen_at); offline-детекция; жизненный цикл команд (`pending→sent→ack`, отказ при активном дубликате CMD_ID, переиспользование завершённых ID, один ID на разных устройствах); таймаут команд (`failed`); audit_log |
| `test_integration.py` | 4 | Сквозной конвейер «UART-кадр → валидация → БД»: сохранение TLM с UPSERT; отказ по неизвестному топику + аудит; ACK → статус команды; CRC-ошибка → `BAD_UART_CRC` + аудит |
| `test_config.py` | 3 | Загрузка `.env`; приоритет переменных окружения над файлом; отсутствие файла — не ошибка |

## 4. Матрица трассируемости «требование → тесты»

| Требование (источник) | Тесты |
|---|---|
| CRC-16/CCITT-FALSE и кадр UART (спека v1.2, §3) | весь `test_framing.py`; `test_integration.py::test_end_to_end_bad_crc_audited` |
| Формат TLM (спека §2.1) | `test_protocol.py::test_tlm_*` |
| Формат ACK, статусы OK/FAIL (спека §2.3) | `test_protocol.py::test_ack_*`; `test_integration.py::test_end_to_end_ack_updates_command` |
| Формат CMD (спека §2.2) | `test_protocol.py::test_cmd_*` |
| Конвейер валидации (спека §4.1) | коды сброса в `test_protocol.py`; `test_integration.py::test_end_to_end_unknown_topic_audited` |
| Хранение, статусы устройств (арх. концепция §4) | `test_repository.py` |
| Журнал команд, таймауты, C1 (ROADMAP 5.2) | `test_repository.py::test_commands_*`, `::test_duplicate_active_command_rejected`, `::test_stale_commands_fail` |
| Конфигурация `.env`, C2 (ROADMAP 5.2) | `test_config.py` |

## 5. Что НЕ покрыто

- **Прошивки ESP32** — автотестов нет; проверка: компиляция PlatformIO + полевые испытания (ROADMAP 4.4); контрактные тесты запланированы (ROADMAP 4.5).
- **Протокол JOIN v1.3** — не реализован; тест-план появится вместе с вехой 4.3.
- **UI (Streamlit)** — не реализован (веха 4.1).

## 6. Результаты прогонов

- Отчёт о прогоне: [report-backend-tests.md](../reports/report-backend-tests.md)
- Логи: [pytest-output-1.txt](../reports/logs/backend-tests/pytest-output-1.txt) (консольный вывод), [pytest-junit-1.xml](../reports/logs/backend-tests/pytest-junit-1.xml) (JUnit)

## 7. Связанные документы

- [Руководство по тестированию](./testing-guide.md) — инструкция по работе с тестами.
- [Руководство по развёртыванию](./deployment-guide.md) — полевые проверки оборудования.
- [Спецификация протокола v1.2](./protocol-specification.md) — проверяемый контракт.

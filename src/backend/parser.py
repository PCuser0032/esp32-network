"""
Основной серверный процесс: чтение UART, валидация, запись в БД, приём команд.

Потоки:
  * основной — чтение UART-фреймов и их обработка;
  * TCP-сервер — приём команд извне (по умолчанию 127.0.0.1:65432);
  * обслуживание — offline-детекция устройств и таймауты CMD/ACK.

Конфигурация задаётся переменными окружения или файлом .env
(см. .env.example): SERIAL_PORT, BAUD_RATE, TCP_PORT, DB_PATH, LOG_FILE,
AUTO_REGISTER_DEVICES, DEVICE_OFFLINE_TIMEOUT, CMD_ACK_TIMEOUT.
"""

import logging
import os
import socket
import sys
import threading
import time

import serial

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db.repository import get_repository              # noqa: E402
from framing import FrameParser, build_frame          # noqa: E402
from protocol import (                                # noqa: E402
    ValidationError,
    parse_ack,
    parse_cmd,
    parse_tlm,
)

logger = logging.getLogger("parser")


# ==========================================
# Конфигурация
# ==========================================


def load_env(path=".env"):
    """Загружает KEY=VALUE из файла (не переопределяя уже заданные переменные)."""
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


def setup_logging(log_file=None):
    handlers = [logging.StreamHandler()]
    if log_file:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )


# ==========================================
# Серийный порт (потокобезопасный, с переподключением)
# ==========================================


class SerialPort:
    """Обёртка над pyserial: лок на операции + авто-переподключение."""

    def __init__(self, port, baud_rate):
        self.port = port
        self.baud_rate = baud_rate
        self._lock = threading.Lock()
        self._ser = None
        self._last_open_attempt = 0.0

    def open(self):
        with self._lock:
            try:
                self._ser = serial.Serial(self.port, self.baud_rate, timeout=1)
                logger.info("Порт %s открыт (%d бод)", self.port, self.baud_rate)
            except (serial.SerialException, OSError) as e:
                logger.error("Не удалось открыть порт %s: %s", self.port, e)
                self._ser = None

    def is_open(self) -> bool:
        with self._lock:
            return self._ser is not None

    def _ensure_open(self):
        # Повторная попытка открытия не чаще раза в 5 секунд
        if self._ser is None and time.monotonic() - self._last_open_attempt >= 5.0:
            self._last_open_attempt = time.monotonic()
            self.open()
        return self._ser

    def read_all(self) -> bytes:
        with self._lock:
            ser = self._ensure_open()
            if ser is None or ser.in_waiting <= 0:
                return b""
            try:
                return ser.read(ser.in_waiting)
            except (serial.SerialException, OSError) as e:
                logger.error("Ошибка чтения порта: %s", e)
                self.close()
                return b""

    def write(self, data: bytes) -> bool:
        with self._lock:
            ser = self._ensure_open()
            if ser is None:
                return False
            try:
                ser.write(data)
                return True
            except (serial.SerialException, OSError) as e:
                logger.error("Ошибка записи в порт: %s", e)
                self.close()
                return False

    def close(self):
        with self._lock:
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception:
                    pass
                self._ser = None


# ==========================================
# Обработка сообщений
# ==========================================


def process_message(repo, payload: str, auto_register: bool = True):
    """Обрабатывает одно декодированное сообщение (TLM или ACK)."""
    header = payload.split(" ", 1)[0] if payload else ""
    if header == "ACK":
        process_ack(repo, payload)
    elif header == "TLM":
        process_tlm(repo, payload, auto_register)
    else:
        logger.warning("[--] UNKNOWN_HEADER: '%s'", header)
        repo.audit("UNKNOWN_HEADER", payload[:200])


def process_tlm(repo, payload: str, auto_register: bool = True):
    try:
        dev_id, topic, schema, data, ts_iso = parse_tlm(repo, payload)
    except ValidationError as e:
        if e.code == "UNKNOWN_DEVICE" and auto_register:
            # Авто-регистрация нового узла (отключается AUTO_REGISTER_DEVICES=0)
            repo.register_device(e.detail)
            logger.info("[AUTO] Устройство %s зарегистрировано автоматически", e.detail)
            repo.audit("DEVICE_AUTO_REGISTERED", e.detail)
            try:
                dev_id, topic, schema, data, ts_iso = parse_tlm(repo, payload)
            except ValidationError as e2:
                logger.warning("[--] Сброс пакета: %s", e2)
                repo.audit(e2.code, e2.detail or payload[:200])
                return
        else:
            logger.warning("[--] Сброс пакета: %s", e)
            repo.audit(e.code, e.detail or payload[:200])
            return

    repo.save_telemetry(dev_id, data, ts=ts_iso, schema=schema, raw=payload)
    logger.info("[+] DB Save OK | %s | %s", dev_id, data)


def process_ack(repo, payload: str):
    try:
        dev_id, cmd_id, status = parse_ack(repo, payload)
    except ValidationError as e:
        logger.warning("[--] Сброс ACK: %s", e)
        repo.audit(e.code, e.detail or payload[:200])
        return

    new_status = "ack" if status == "OK" else "failed"
    n = repo.update_command_status(cmd_id, new_status)
    if n == 0:
        logger.warning("[<<<] ACK на неизвестную/завершённую команду: %s", cmd_id)
    else:
        logger.info("[<<<] Получен ACK: %s %s %s", dev_id, cmd_id, status)


def log_frame_error(repo, result: dict):
    code = result.get("error", "unknown")
    detail = result.get("detail", "")
    if code == "bad_crc":
        logger.warning("[--] BAD_UART_CRC: кадр отброшен")
        repo.audit("BAD_UART_CRC")
    elif code == "bad_end":
        logger.warning("[--] BAD_UART_FRAME: нет стоп-байта 0x55, ресинхронизация")
    elif code == "bad_length":
        logger.warning("[--] BAD_UART_FRAME: некорректная длина %s", detail)
    elif code == "bad_encoding":
        logger.warning("[--] BAD_UART_FRAME: payload не ASCII")
    else:
        logger.warning("[--] BAD_UART_FRAME: %s", code)


# ==========================================
# Отправка команд
# ==========================================


def send_command(port: SerialPort, repo, cmd_str: str):
    """Валидирует команду, фиксирует её в журнале и отправляет в порт."""
    try:
        dev_id, cmd_id, cmd_type, arg = parse_cmd(cmd_str)
    except ValidationError as e:
        logger.warning("[>>>] Команда отклонена: %s", e)
        repo.audit("CMD_REJECTED", str(e))
        return

    if not repo.device_exists(dev_id):
        logger.warning("[>>>] Команда отклонена: UNKNOWN_DEVICE %s", dev_id)
        repo.audit("CMD_UNKNOWN_DEVICE", dev_id)
        return

    repo.add_command(cmd_id, dev_id, cmd_type, arg)

    try:
        frame = build_frame(cmd_str)
    except ValueError as e:
        logger.warning("[>>>] Команда не отправлена: %s", e)
        repo.update_command_status(cmd_id, "failed")
        repo.audit("CMD_TOO_LONG", cmd_str)
        return

    if not port.write(frame):
        logger.warning("[>>>] Порт недоступен, команда останется pending: %s", cmd_str)
        return

    repo.update_command_status(cmd_id, "sent")
    logger.info("[>>>] Отправлено в порт: %s", cmd_str)


# ==========================================
# Фоновые потоки
# ==========================================


def tcp_server_thread(port: SerialPort, repo, tcp_port: int):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(("127.0.0.1", tcp_port))
    except OSError as e:
        logger.error("[TCP] Не удалось занять порт %d: %s", tcp_port, e)
        return
    server.listen(5)
    logger.info("[TCP] Сервер команд запущен на 127.0.0.1:%d", tcp_port)

    while True:
        try:
            conn, addr = server.accept()
        except OSError:
            break
        with conn:
            try:
                data = conn.recv(4096)
            except OSError:
                continue
            if not data:
                continue
            try:
                cmd = data.decode("ascii").strip()
            except UnicodeDecodeError:
                logger.warning("[TCP] Некорректная (не ASCII) команда от %s", addr)
                continue
            if cmd:
                send_command(port, repo, cmd)


def maintenance_thread(repo, offline_timeout: int, cmd_timeout: int,
                       interval: int = 30):
    """Периодически: offline-детекция устройств и таймауты CMD/ACK."""
    while True:
        time.sleep(interval)
        try:
            n = repo.set_devices_offline(offline_timeout)
            if n:
                logger.info("[MAINT] Устройств переведено в offline: %d", n)
            m = repo.fail_stale_commands(cmd_timeout)
            if m:
                logger.info("[MAINT] Команд помечено failed по таймауту: %d", m)
        except Exception:
            logger.exception("[MAINT] Ошибка фонового обслуживания")


# ==========================================
# Главный цикл
# ==========================================


def main():
    load_env()
    setup_logging(log_file=os.environ.get("LOG_FILE", "logs/parser.log"))

    serial_port = os.environ.get("SERIAL_PORT", "COM4")
    baud_rate = int(os.environ.get("BAUD_RATE", "115200"))
    tcp_port = int(os.environ.get("TCP_PORT", "65432"))
    db_path = os.environ.get("DB_PATH", "iot.db")
    auto_register = os.environ.get("AUTO_REGISTER_DEVICES", "1") == "1"
    offline_timeout = int(os.environ.get("DEVICE_OFFLINE_TIMEOUT", "120"))
    cmd_timeout = int(os.environ.get("CMD_ACK_TIMEOUT", "30"))

    repo = get_repository(db_type="sqlite", db_path=db_path)
    repo.init_db()

    port = SerialPort(serial_port, baud_rate)
    port.open()
    if not port.is_open():
        logger.error("Порт %s не открылся — буду пытаться переподключиться в фоне",
                     serial_port)

    threading.Thread(target=tcp_server_thread, args=(port, repo, tcp_port),
                     daemon=True).start()
    threading.Thread(target=maintenance_thread,
                     args=(repo, offline_timeout, cmd_timeout),
                     daemon=True).start()

    frame_parser = FrameParser()
    logger.info("Ожидание данных... (Ctrl+C для выхода)")

    try:
        while True:
            data = port.read_all()
            if not data:
                time.sleep(0.01)
                continue
            try:
                for result in frame_parser.feed(data):
                    if "payload" in result:
                        process_message(repo, result["payload"], auto_register)
                    else:
                        log_frame_error(repo, result)
            except Exception:
                logger.exception("Ошибка обработки данных")
    except KeyboardInterrupt:
        logger.info("Завершение работы...")
    finally:
        port.close()


if __name__ == "__main__":
    main()

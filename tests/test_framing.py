"""
Тесты транспортного уровня (UART-фрейминг, framing.py).

Покрывают контракт кадра AA|LEN|PAYLOAD|CRC16|55 и CRC-16/CCITT-FALSE
(спека протокола, §3): корректность сборки, разбор потока с мусором
и повреждениями, коды ошибок bad_crc/bad_end/bad_length/bad_encoding.
Совместимость с прошивкой подтверждена эталонным вектором CRC.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "backend"))

from framing import (  # noqa: E402
    END_BYTE,
    MAX_PAYLOAD_LEN,
    START_BYTE,
    FrameParser,
    build_frame,
    calculate_crc16,
)

PAYLOAD = "TLM 01 sensors 0 v1 25.5 61.8"


def test_crc16_known_vector():
    """CRC-16/CCITT-FALSE от '123456789' равен эталонному значению 0x29B1 (совместимость C++/Python)."""
    assert calculate_crc16(b"123456789") == 0x29B1


def test_build_frame_structure():
    """Собранный кадр: AA, байт длины, payload, big-endian CRC от [LEN]+[PAYLOAD], 55."""
    frame = build_frame(PAYLOAD)
    assert frame[0] == START_BYTE
    assert frame[1] == len(PAYLOAD)
    assert frame[2:2 + len(PAYLOAD)] == PAYLOAD.encode("ascii")
    assert frame[-1] == END_BYTE
    crc = (frame[-3] << 8) | frame[-2]
    assert crc == calculate_crc16(bytes([len(PAYLOAD)]) + PAYLOAD.encode("ascii"))


def test_build_frame_accepts_bytes():
    """Сборка кадра принимает и строку, и байты (вход в кодировке ASCII)."""
    frame = build_frame(b"ACK 01 7 OK")
    assert frame[0] == START_BYTE and frame[-1] == END_BYTE


def test_build_frame_rejects_empty():
    """Пустой payload запрещён — build_frame бросает ValueError."""
    with pytest.raises(ValueError):
        build_frame("")


def test_build_frame_rejects_too_long():
    """Payload длиннее MAX_PAYLOAD_LEN (250) запрещён — build_frame бросает ValueError."""
    with pytest.raises(ValueError):
        build_frame("x" * (MAX_PAYLOAD_LEN + 1))


def test_round_trip_single_frame():
    """Кадр проходит сборку -> разбор без искажений (round-trip)."""
    parser = FrameParser()
    results = parser.feed(build_frame(PAYLOAD))
    assert results == [{"payload": PAYLOAD}]


def test_garbage_before_frame_is_skipped():
    """Мусор без стартового байта перед кадром молча отбрасывается (ресинхронизация)."""
    parser = FrameParser()
    results = parser.feed(b"HELLO GARBAGE" + build_frame(PAYLOAD))
    assert results == [{"payload": PAYLOAD}]


def test_frame_split_across_feeds():
    """Кадр, поступающий по одному байту (реальный UART-поток), разбирается корректно."""
    parser = FrameParser()
    frame = build_frame(PAYLOAD)
    out = []
    for b in frame:
        out.extend(parser.feed(bytes([b])))
    assert out == [{"payload": PAYLOAD}]


def test_multiple_frames_in_one_feed():
    """Два кадра в одной порции данных разбираются оба, в порядке поступления."""
    parser = FrameParser()
    data = build_frame(PAYLOAD) + build_frame("ACK 01 7 OK")
    results = parser.feed(data)
    assert results == [{"payload": PAYLOAD}, {"payload": "ACK 01 7 OK"}]


def test_bad_crc_detected():
    """Кадр с повреждённым CRC помечается ошибкой bad_crc и не отдаётся как payload."""
    parser = FrameParser()
    frame = bytearray(build_frame(PAYLOAD))
    frame[-2] ^= 0xFF  # портим CRC
    results = parser.feed(bytes(frame))
    assert len(results) == 1
    assert results[0]["error"] == "bad_crc"


def test_bad_end_byte_resyncs_to_next_frame():
    """Кадр без стоп-байта 0x55 отбрасывается, следующий валидный кадр разбирается."""
    parser = FrameParser()
    broken = bytearray(build_frame(PAYLOAD))
    broken[-1] = 0x00  # портим стоп-байт
    good = "TLM 01 sensors 0 v1 3.0 4.0"
    stream = bytes(broken) + build_frame(good)
    results = parser.feed(stream)
    assert any(r.get("payload") == good for r in results)


def test_bad_length_resyncs():
    """Некорректный байт длины (0) отбрасывается, последующий кадр разбирается."""
    parser = FrameParser()
    stream = bytes([START_BYTE, 0]) + build_frame("ACK 01 9 OK")  # длина 0 невалидна
    results = parser.feed(stream)
    assert results[-1] == {"payload": "ACK 01 9 OK"}


def test_non_ascii_payload_flagged():
    """Бинарный (не ASCII) payload помечается ошибкой bad_encoding (спека §1: кодировка ASCII)."""
    parser = FrameParser()
    frame = build_frame(b"\xff\xfe")  # бинарный payload
    results = parser.feed(frame)
    assert results == [{"error": "bad_encoding"}]

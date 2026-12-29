"""LOG V1 frame reference and checked examples; not a device state machine.

Standard library only. Run with --self-test and/or --generate-examples.
"""

from __future__ import annotations

import argparse
import binascii
import json
import math
import re
from pathlib import Path

MAX_FRAME = 256
FIELD_COUNTS = {
    "HELLO": 0, "HELLO_OK": 7, "PING": 0, "PONG": 9,
    "START": 8, "ACK": 2, "STOP": 1, "CLEAR_FAULT": 0,
    "DATA": 11, "DACK": 3, "END": 7, "EACK": 2,
    "ERROR": 4, "BOOT": 2,
}
TOKEN = re.compile(r"[A-Za-z0-9_.+\-]+\Z")
DECIMAL = re.compile(r"(?:0|[1-9][0-9]*|-[1-9][0-9]*)\Z")
STATES = {
    "IDLE", "ARMED", "MOVING", "SETTLING", "MEASURING",
    "WAIT_DATA_ACK", "FINISHING", "FAULT",
}
ERRORS = {
    "BUSY", "BAD_ARG", "UNSUPPORTED", "SCAN_MISMATCH",
    "SENSOR_OFFLINE", "MOTOR_FAULT", "MOTOR_TIMEOUT",
    "STALE_SEQ", "SEQ_CONFLICT", "INTERNAL",
}
END_REASONS = {
    "NONE", "USER_STOP", "LOCAL_STOP", "LINK_LOSS", "SENSOR_OFFLINE",
    "MOTOR_FAULT", "MOTOR_TIMEOUT", "INTERNAL",
}


def crc16(body: bytes) -> int:
    """CCITT-FALSE: polynomial 0x1021, initial 0xffff, no reflection/xorout."""
    return binascii.crc_hqx(body, 0xFFFF)


def integer(token: str, low: int, high: int) -> int:
    if not DECIMAL.fullmatch(token):
        raise ValueError("not decimal integer")
    value = int(token)
    if not low <= value <= high:
        raise ValueError("integer out of range")
    return value


def validate(fields: tuple[str, ...]) -> None:
    """Frame-local checks only; active scan/session semantics belong to the app."""
    if len(fields) < 5 or fields[:2] != ("LOG", "1"):
        raise ValueError("wrong protocol/version")
    if any(not TOKEN.fullmatch(t) for t in fields):
        raise ValueError("illegal/empty token")
    session, seq = fields[2:4]
    kind, payload = fields[4], fields[5:]
    if kind not in FIELD_COUNTS or len(payload) != FIELD_COUNTS[kind]:
        raise ValueError("unknown message or wrong field count")
    integer(session, 0 if kind == "BOOT" else 1, 0xFFFFFFFF)
    integer(seq, 0 if kind == "BOOT" else 1, 0xFFFFFFFF)
    if kind == "BOOT":
        if session != "0" or seq != "0":
            raise ValueError("BOOT requires zero envelope")
        if len(payload[0]) > 32 or len(payload[1]) > 16:
            raise ValueError("ID/version too long")
    elif kind == "HELLO_OK":
        integer(payload[0], 1, 0xFFFFFFFF)
        if len(payload[1]) > 32 or len(payload[2]) > 16:
            raise ValueError("ID/version too long")
        integer(payload[3], 0, 255)
        integer(payload[4], 1, 144)
        integer(payload[5], 1, 5)
        integer(payload[6], 0, 3)
    elif kind == "START":
        integer(payload[0], 1, 0xFFFFFFFF)
        if int(payload[1]) not in (36, 72, 144):
            raise ValueError("unsupported points")
        if int(payload[2]) not in (1, 2, 3, 5):
            raise ValueError("unsupported repeats")
        if int(payload[3]) not in (33, 66, 100, 200):
            raise ValueError("unsupported timing")
        for i in (1, 2, 3):
            integer(payload[i], 1, 1000)
        integer(payload[4], 0, 2000)
        integer(payload[5], 1000, 30000)
        integer(payload[6], 0, 1)
        if payload[7] not in ("NOW", "BUTTON"):
            raise ValueError("unsupported trigger")
    elif kind == "DATA":
        for i in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10):
            integer(payload[i], -10000, 0xFFFFFFFF)
        integer(payload[0], 1, 0xFFFFFFFF)
        integer(payload[1], 0, 5799)
        integer(payload[2], 0, 144)
        integer(payload[3], 0, 7)
        integer(payload[4], 0, 4)
        integer(payload[5], 0, 0xFFFFFFFF)
        integer(payload[6], 0, 360000)
        integer(payload[7], -10000, 370000)
        integer(payload[8], -1, 2000)
        integer(payload[9], 0, 4)
        status = integer(payload[10], 0, 65535)
        if status > 255 and status != 65535:
            raise ValueError("invalid sensor status")
        if payload[9] == "0" and int(payload[8]) < 1:
            raise ValueError("OK requires positive distance")
    elif kind == "PONG":
        integer(payload[0], 1, 0xFFFFFFFF)
        if payload[1] not in STATES:
            raise ValueError("unknown state")
        integer(payload[2], 0, 0xFFFFFFFF)
        integer(payload[3], -1, 144)
        integer(payload[4], -1, 7)
        integer(payload[5], -1, 4)
        integer(payload[6], -1, 5799)
        if payload[7] not in ERRORS | {"NONE", "LINK_LOSS"}:
            raise ValueError("unknown fault")
        integer(payload[8], 0, 0xFFFFFFFF)
    elif kind == "ACK":
        integer(payload[0], 1, 0xFFFFFFFF)
        if payload[1] not in ("START", "STOP", "CLEAR_FAULT"):
            raise ValueError("invalid ACK operation")
    elif kind == "STOP":
        integer(payload[0], 0, 0xFFFFFFFF)
    elif kind in ("DACK", "EACK"):
        integer(payload[0], 1, 0xFFFFFFFF)
        if kind == "DACK":
            integer(payload[1], 0, 5799)
        integer(payload[-1], 1, 0xFFFFFFFF)
    elif kind == "END":
        integer(payload[0], 1, 0xFFFFFFFF)
        result, reason = payload[1], payload[5]
        if result not in ("COMPLETE", "STOPPED", "FAULT") or reason not in END_REASONS:
            raise ValueError("invalid END enum")
        if result == "COMPLETE" and reason != "NONE":
            raise ValueError("COMPLETE must have NONE reason")
        if result == "STOPPED" and reason not in ("USER_STOP", "LOCAL_STOP"):
            raise ValueError("STOPPED requires user/local stop")
        if result == "FAULT" and reason in ("NONE", "USER_STOP", "LOCAL_STOP"):
            raise ValueError("FAULT requires fault reason")
        integer(payload[2], 0, 5800)
        integer(payload[3], 1, 5800)
        if int(payload[2]) > int(payload[3]):
            raise ValueError("too many acknowledged rows")
        if result == "COMPLETE" and payload[2] != payload[3]:
            raise ValueError("incomplete COMPLETE")
        integer(payload[4], 0, 0xFFFFFFFF)
        integer(payload[6], -1, 144)
    elif kind == "ERROR":
        integer(payload[0], 1, 0xFFFFFFFF)
        integer(payload[1], 0, 0xFFFFFFFF)
        if payload[2] not in ERRORS:
            raise ValueError("unknown ERROR code")


def encode(session: int, seq: int, kind: str, *payload: object) -> bytes:
    fields = tuple(map(str, ("LOG", 1, session, seq, kind, *payload)))
    validate(fields)
    body = ",".join(fields).encode("ascii")
    wire = b"@" + body + f"*{crc16(body):04X}\r\n".encode("ascii")
    if len(wire) > MAX_FRAME:
        raise ValueError("frame too long")
    return wire


def decode(wire: bytes) -> tuple[str, ...]:
    if len(wire) > MAX_FRAME or not wire.endswith(b"\n"):
        raise ValueError("overlong/incomplete frame")
    line = wire[:-2] if wire.endswith(b"\r\n") else wire[:-1]
    if not line.startswith(b"@") or line.count(b"*") != 1:
        raise ValueError("bad framing")
    body, check = line[1:].split(b"*")
    if not re.fullmatch(b"[0-9A-F]{4}", check):
        raise ValueError("bad CRC text")
    if crc16(body) != int(check, 16):
        raise ValueError("CRC mismatch")
    try:
        fields = tuple(body.decode("ascii").split(","))
    except UnicodeDecodeError as exc:
        raise ValueError("non-ASCII frame") from exc
    validate(fields)
    return fields


class FrameDecoder:
    """Bounded framing demo. Caller must enforce its own one-second timeout."""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self.error_count = 0

    def feed(self, chunk: bytes) -> list[tuple[str, ...]]:
        # Process bytewise so even an arbitrarily large input keeps a bounded buffer.
        found = []
        for value in chunk:
            if value == ord("@"):
                if self.buffer:
                    self.error_count += 1
                self.buffer = bytearray(b"@")
                continue
            if not self.buffer:
                continue
            self.buffer.append(value)
            if len(self.buffer) > MAX_FRAME:
                self.buffer.clear()
                self.error_count += 1
            elif value == 10:
                try:
                    found.append(decode(bytes(self.buffer)))
                except ValueError:
                    self.error_count += 1
                self.buffer.clear()
        return found


def simulate_capture() -> list[dict[str, str]]:
    """Deterministic valid transcript, NOT an interactive hardware simulator."""
    capture = []
    pc_seq = device_seq = 0
    session = 1001

    def emit(direction: str, kind: str, *payload: object) -> int:
        nonlocal pc_seq, device_seq
        if direction == "pc_to_mcu":
            pc_seq += 1
            seq = pc_seq
        else:
            device_seq += 1
            seq = device_seq
        capture.append({"direction": direction, "wire": encode(session, seq, kind, *payload).decode("ascii")})
        return seq

    hello = emit("pc_to_mcu", "HELLO")
    emit("mcu_to_pc", "HELLO_OK", hello, "LOG_SIM_01", "0.1.0", 255, 144, 5, 1)
    ping = emit("pc_to_mcu", "PING")
    emit("mcu_to_pc", "PONG", ping, "IDLE", 0, -1, -1, -1, -1, "NONE", 100)
    start = emit("pc_to_mcu", "START", 1, 36, 1, 200, 200, 6000, 1, "NOW")
    emit("mcu_to_pc", "ACK", start, "START")
    elapsed = 0
    for k in range(37):
        elapsed += 200
        for ch in range(8):
            row = k * 8 + ch
            elapsed += 200
            seq = emit("mcu_to_pc", "DATA", 1, row, k, ch, 0, elapsed, k * 10000, k * 10000, 50, 0, 0)
            emit("pc_to_mcu", "DACK", 1, row, seq)
    terminal = emit("mcu_to_pc", "END", 1, "COMPLETE", 296, 296, elapsed, "NONE", 36)
    emit("pc_to_mcu", "EACK", 1, terminal)
    return capture


def self_test() -> None:
    assert crc16(b"123456789") == 0x29B1
    hello = encode(1001, 1, "HELLO")
    assert decode(hello) == ("LOG", "1", "1001", "1", "HELLO")
    assert decode(hello[:-2] + b"\n") == decode(hello)
    for invalid in ("01", "+1", "-0", "1.0", "1e1"):
        try:
            integer(invalid, -100, 100)
        except ValueError:
            pass
        else:
            raise AssertionError("noncanonical integer accepted")
    corrupt = hello.replace(b"1001", b"1002", 1)
    try:
        decode(corrupt)
    except ValueError:
        pass
    else:
        raise AssertionError("changed payload accepted with old CRC")
    capture = simulate_capture()
    frames = [row["wire"].encode("ascii") for row in capture]
    expected = [decode(frame) for frame in frames]
    stream = b"startup noise\r\n" + b"".join(frames)
    for chunk_size in (1, 7, 256, 4096):
        decoder, parsed = FrameDecoder(), []
        for start in range(0, len(stream), chunk_size):
            parsed.extend(decoder.feed(stream[start:start + chunk_size]))
        assert parsed == expected and not decoder.buffer
    decoder = FrameDecoder()
    assert decoder.feed(corrupt + b"@" + b"X" * 500 + hello) == [decode(hello)]
    assert decoder.error_count >= 2 and len(decoder.buffer) <= MAX_FRAME
    data = [f for f in expected if f[4] == "DATA"]
    assert len(data) == 296
    assert [int(f[6]) for f in data] == list(range(296))
    for f in data:
        p = f[5:]
        assert int(p[1]) == int(p[2]) * 8 + int(p[3])
        assert int(p[4]) == 0 and int(p[6]) == int(p[2]) * 10000
    dacks = [f for f in expected if f[4] == "DACK"]
    assert len(dacks) == len(data)
    for sample, ack in zip(data, dacks):
        assert ack[5:8] == (sample[5], sample[6], sample[3])
    end = next(f for f in expected if f[4] == "END")
    assert end[6:9] == ("COMPLETE", "296", "296")
    eack = expected[-1]
    assert eack[4:] == ("EACK", "1", end[3])
    # Quantified polygon discretization and the eccentric radial-intersection model.
    n, radius = 72, 20.0
    points = [(radius * math.cos(2 * math.pi * k / n), -radius * math.sin(2 * math.pi * k / n)) for k in range(n)]
    area = abs(sum(x * points[(k + 1) % n][1] - points[(k + 1) % n][0] * y for k, (x, y) in enumerate(points))) / 2
    diameter = math.sqrt(4 * area / math.pi)
    assert abs(diameter - 39.9746) < 0.0001
    cx, cy = 3.0, 2.0
    for k in range(n):
        theta = 2 * math.pi * k / n
        a = cx * math.cos(theta) - cy * math.sin(theta)
        r = a + math.sqrt(radius**2 - cx**2 - cy**2 + a**2)
        x, y = r * math.cos(theta), -r * math.sin(theta)
        assert abs((x - cx)**2 + (y - cy)**2 - radius**2) < 1e-8
    print("PASS: CCITT vector, corruption rejection, LF/CRLF, bounded resync, arbitrary chunks, 296-row session/ACKs, polygon geometry, eccentric intersections")


def generate_examples(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    capture = simulate_capture()
    with (folder / "完整模拟会话.jsonl").open("w", encoding="utf-8", newline="\n") as target:
        for item in capture:
            target.write(json.dumps(item, ensure_ascii=False) + "\n")
    samples = {
        "HELLO": encode(1001, 1, "HELLO"),
        "HELLO_OK": encode(1001, 1, "HELLO_OK", 1, "LOG_SIM_01", "0.1.0", 255, 144, 5, 1),
        "START": encode(1001, 3, "START", 1, 72, 3, 200, 200, 6000, 1, "NOW"),
        "ACK_START": encode(1001, 3, "ACK", 3, "START"),
        "DATA": encode(1001, 4, "DATA", 1, 0, 0, 0, 0, 400, 0, 0, 50, 0, 0),
        "DACK": encode(1001, 4, "DACK", 1, 0, 4),
        "INVALID_DATA": encode(1001, 5, "DATA", 1, 1, 0, 0, 1, 600, 0, 0, -1, 2, 65535),
        "STOP": encode(1001, 5, "STOP", 1),
        "END": encode(1001, 300, "END", 1, "COMPLETE", 1752, 1752, 370000, "NONE", 72),
        "EACK": encode(1001, 1800, "EACK", 1, 300),
    }
    vectors = {"algorithm": "CRC-16/CCITT-FALSE", "check_input_ascii": "123456789", "check_crc_hex": "29B1", "independent_frame_vectors": {key: value.decode("ascii") for key, value in samples.items()}}
    (folder / "protocol_vectors.json").write_text(json.dumps(vectors, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    calibration = {
        "schema_version": 1, "calibration_id": "SIM_ONLY_001", "verified": False,
        "created_utc": "2026-10-15T00:00:00Z",
        "notes": "仅模拟；H、间距及距离范围不是实测值，禁止直接用于真实测量。",
        "channels": [{"ch": ch, "H_mm": 70.0, "offset_mm": 0.0, "axial_offset_mm": ch * 10.0, "validated_min_mm": 20.0, "validated_max_mm": 100.0} for ch in range(8)],
    }
    (folder / "标定示例_仅模拟.json").write_text(json.dumps(calibration, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    expected = {
        "mode": "SIMULATION", "session": 1001, "scan_id": 1,
        "points": 36, "repeats": 1, "closure": 1, "expected_rows": 296,
        "length_mm": 120.0, "board_origin_mm": 25.0,
        "true_circle_diameter_mm": 40.0,
        "expected_fitted_diameter_mm": 40.0,
        "expected_polygon_diameter_mm": 40 * math.sqrt(math.sin(2 * math.pi / 36) / (2 * math.pi / 36)),
        "note": "36点多边形面积有离散误差；无噪声模拟不代表实物精度。",
    }
    (folder / "模拟会话预期结果.json").write_text(json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    doc = folder.parent / "上位机需求与通信协议V1.0.md"
    marker = "<!-- VERIFIED_WIRE_EXAMPLES -->"
    content = doc.read_text(encoding="utf-8")
    if marker in content:
        lines = ["下列为独立帧向量，不是把它们依次发送的完整会话；完整时序见JSONL。", "", "```text"]
        lines.extend(key + ": " + value.decode("ascii").replace("\r", "\\r").replace("\n", "\\n") for key, value in samples.items())
        lines.append("```")
        doc.write_text(content.replace(marker, "\n".join(lines)), encoding="utf-8")
    print(f"Generated {len(capture)} transcript events and checked examples in {folder}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--generate-examples", action="store_true")
    args = parser.parse_args()
    if not (args.self_test or args.generate_examples):
        parser.print_help()
    if args.self_test or args.generate_examples:
        self_test()
    if args.generate_examples:
        generate_examples(Path(__file__).resolve().parent / "examples")

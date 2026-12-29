"""Shared codec with bounded, timed streaming framing; no Qt dependency."""
from dataclasses import dataclass
import time
from .wire_reference import crc16, encode, decode, MAX_FRAME


@dataclass(frozen=True)
class Frame:
    session: int
    seq: int
    kind: str
    payload: tuple[str, ...]
    wire: bytes

    @classmethod
    def parse(cls, wire):
        f = decode(wire)
        return cls(int(f[2]), int(f[3]), f[4], f[5:], wire)


class StreamDecoder:
    def __init__(self, on_error=None):
        self.buffer = bytearray()
        self.started = None
        self.on_error = on_error or (lambda reason, wire: None)
        self.error_count = 0

    def error(self, reason, wire):
        self.error_count += 1
        self.on_error(reason, bytes(wire))

    def expire(self, now=None):
        now = time.monotonic() if now is None else now
        if self.started is not None and now - self.started >= 1:
            self.error("半帧超时", self.buffer)
            self.buffer.clear()
            self.started = None

    def feed(self, chunk, now=None):
        now = time.monotonic() if now is None else now
        self.expire(now)
        found = []
        for value in chunk:
            if value == 64:
                if self.buffer:
                    self.error("新帧头重新同步", self.buffer)
                self.buffer = bytearray(b"@")
                self.started = now
            elif self.buffer:
                self.buffer.append(value)
                if len(self.buffer) > MAX_FRAME:
                    self.error("帧超过256字节", self.buffer)
                    self.buffer.clear()
                    self.started = None
                elif value == 10:
                    wire = bytes(self.buffer)
                    self.buffer.clear()
                    self.started = None
                    try:
                        found.append(Frame.parse(wire))
                    except (ValueError, UnicodeError) as exc:
                        self.error(str(exc), wire)
            elif value not in (10, 13):
                self.error("帧外噪声", bytes([value]))
        return found

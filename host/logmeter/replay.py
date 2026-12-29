"""Strict offline transcript acceptance; never opens a serial port."""
import json
from .protocol import Frame, StreamDecoder


class TranscriptTransport:
    def __init__(self, path):
        self.events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.index = 0
        self.decoder = StreamDecoder()
        # Read and validate the entire attachment, including PC frames, upfront.
        for event in self.events:
            if event["direction"] not in ("pc_to_mcu", "mcu_to_pc"):
                raise ValueError("未知会话方向")
            Frame.parse(event["wire"].encode("ascii"))

    def write(self, wire, now=None):
        if self.index == len(self.events):
            return  # Host may query idle state after final EACK.
        item = self.events[self.index]
        if item["direction"] != "pc_to_mcu" or item["wire"].encode("ascii") != wire:
            raise ValueError(f"离线会话在事件{self.index}与主机状态机输出不一致")
        self.index += 1

    def read(self, now=None):
        if self.index < len(self.events) and self.events[self.index]["direction"] == "mcu_to_pc":
            wire = self.events[self.index]["wire"].encode("ascii")
            self.index += 1
            return wire
        return b""

    def close(self):
        pass

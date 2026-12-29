"""Interactive LOG V1 peer. Every direction is encoded and stream-decoded."""
from collections import OrderedDict
import math
import time
from .protocol import StreamDecoder, Frame, encode
from .wire_reference import crc16, integer
from .config import ScanParameters, example_calibration
from .transport import TransportError

SCENARIOS = {
    "正常": "none", "CRC损坏一次": "crc", "丢DATA一次": "drop_data",
    "丢DACK一次": "drop_dack", "重复DATA": "duplicate", "同row冲突": "conflict",
    "单路无效": "invalid", "闭合超差": "closure", "断线": "disconnect",
    "掉电BOOT": "boot", "丢START应答一次": "drop_start_ack",
    "丢全部START应答": "drop_all_start_ack", "丢全部END": "drop_end",
    "重复END": "duplicate_end", "无心跳响应": "silent",
}


def radial(shape, theta, ch):
    """Positive radial intersection; preserves a common spindle origin."""
    ux, uy = math.cos(theta), -math.sin(theta)
    if shape in ("cylinder", "eccentric"):
        cx, cy = (0., 0.) if shape == "cylinder" else (3. + .12*ch, 2. - .08*ch)
        dot = cx*ux + cy*uy
        return dot + math.sqrt(400. - cx*cx - cy*cy + dot*dot)
    a, b = 21. + .35*ch, 17. + .2*ch
    cx, cy = 1. + .15*ch, 1.5
    qa = ux*ux/a**2 + uy*uy/b**2
    qb = -2*(ux*cx/a**2 + uy*cy/b**2)
    qc = cx*cx/a**2 + cy*cy/b**2 - 1
    return (-qb + math.sqrt(qb*qb - 4*qa*qc))/(2*qa) + .65*math.sin(7*theta + ch*.2)


class DeviceSimulator:
    def __init__(self, shape="cylinder", fault="none", speed=0.002, calibration=None):
        self.shape, self.fault, self.speed = shape, fault, speed
        self.calibration = calibration or example_calibration()
        self.decoder = StreamDecoder(self.bad_request)
        self.out = bytearray()
        self.connected = True
        self.session = 0
        self.seq = 0
        self.state = "IDLE"
        self.cache = OrderedDict()
        self.max_control = 0
        self.scan_history = set()
        self.active = None
        self.pending = None
        self.terminal = None
        self.last_pc = self.started = 0.
        self.fired = set()
        self.row = self.acked = 0
        self.start_count = 0
        self.received = []
        self.now = 0.
        self.injection_row = 5
        self.elapsed_ms = 0

    def frame(self, kind, *payload):
        self.seq += 1
        return encode(self.session, self.seq, kind, *payload)

    def bad_request(self, reason, wire):
        # CRC/encoding/noise errors remain silent. Only a checked V1 command
        # envelope may receive BAD_ARG; schema rejection is not a CRC failure.
        try:
            if len(wire) > 256 or not wire.endswith(b"\n"):
                return
            line = wire.rstrip(b"\r\n")
            body, check = line[1:].split(b"*")
            if not line.startswith(b"@") or len(check) != 4 or crc16(body) != int(check, 16):
                return
            fields = body.decode("ascii").split(",")
            if len(fields) < 5 or fields[:2] != ["LOG", "1"]:
                return
            session, seq = integer(fields[2], 1, 0xffffffff), integer(fields[3], 1, 0xffffffff)
            kind = fields[4]
            if kind not in ("HELLO", "PING", "START", "STOP", "CLEAR_FAULT"):
                return
            if session != self.session:
                if kind == "HELLO":
                    self.emit(encode(session, max(1, self.seq+1), "ERROR", seq, 0, "BAD_ARG", "INVALID_HELLO"))
                return
            f = Frame(session, seq, kind, tuple(fields[5:]), wire)
            if seq in self.cache:
                request, response = self.cache[seq]
                if request == wire:
                    self.emit(response)
                else:
                    self.emit(self.frame("ERROR", seq, self.active[0] if self.active else 0, "SEQ_CONFLICT", "REQUEST_CHANGED"))
            elif seq <= self.max_control:
                self.emit(self.frame("ERROR", seq, 0, "STALE_SEQ", "CACHE_EXPIRED"))
            else:
                self.max_control = seq
                self.reply_control(f, "ERROR", seq, self.active[0] if self.active else 0, "BAD_ARG", "INVALID_FIELDS")
        except (ValueError, UnicodeError):
            return

    def emit(self, wire):
        if self.connected:
            self.out.extend(wire)

    def once(self, name):
        if self.fault == name and name not in self.fired:
            self.fired.add(name)
            return True
        return False

    def receive(self, chunk, now):
        self.now = now
        for f in self.decoder.feed(chunk, now):
            self.received.append(f)
            if f.kind == "HELLO" and f.session != self.session:
                if self.state not in ("IDLE", "FAULT") or self.terminal:
                    self.emit(encode(f.session, max(1, self.seq+1), "ERROR", f.seq, 0, "BUSY", "ACTIVE_SCAN"))
                    continue
                self.session, self.seq = f.session, 0
                self.cache.clear()
                self.scan_history.clear()
                self.max_control = 0
            if f.session != self.session:
                continue
            self.last_pc = now
            self.handle(f)

    def reply_control(self, f, kind, *payload):
        wire = self.frame(kind, *payload)
        self.cache[f.seq] = (f.wire, wire)
        while len(self.cache) > 8:
            self.cache.popitem(last=False)
        if f.kind == "START" and (self.fault == "drop_all_start_ack" or self.once("drop_start_ack")):
            return
        self.emit(wire)

    def handle(self, f):
        p = f.payload
        if f.kind in ("HELLO", "START", "STOP", "CLEAR_FAULT"):
            if f.seq in self.cache:
                request, response = self.cache[f.seq]
                if request != f.wire:
                    self.emit(self.frame("ERROR", f.seq, self.active[0] if self.active else 0, "SEQ_CONFLICT", "REQUEST_CHANGED"))
                elif not (f.kind == "START" and self.fault == "drop_all_start_ack"):
                    self.emit(response)
                return
            if f.seq <= self.max_control:
                self.emit(self.frame("ERROR", f.seq, 0, "STALE_SEQ", "CACHE_EXPIRED"))
                return
            self.max_control = f.seq
        if f.kind == "HELLO":
            self.reply_control(f, "HELLO_OK", f.seq, "LOG_SIM_01", "1.0.0", 255, 144, 5, 3)
        elif f.kind == "PING":
            if self.fault == "silent" and self.active and self.row >= self.injection_row:
                return
            scan_id = self.active[0] if self.active else 0
            if self.active:
                r = max(0, self.row-1)
                repeats = self.active[1].repeats
                k, ch, rep = r//(8*repeats), r//repeats % 8, r % repeats
            else:
                k = ch = rep = -1
            self.emit(self.frame("PONG", f.seq, self.state, scan_id, k, ch, rep,
                                 self.acked-1 if scan_id else -1,
                                 "LINK_LOSS" if self.state == "FAULT" else "NONE",
                                 int(self.now*1000) & 0xffffffff))
        elif f.kind == "START":
            sid = int(p[0])
            if self.state != "IDLE" or sid in self.scan_history:
                self.reply_control(f, "ERROR", f.seq, sid, "BUSY", "NOT_IDLE_OR_REUSED_ID")
                return
            par = ScanParameters(*map(int, p[1:7]), p[7])
            self.active = (sid, par)
            self.scan_history.add(sid)
            self.row = self.acked = 0
            self.elapsed_ms = 0
            self.started = self.now
            self.due = self.now + self.speed
            self.state = "ARMED" if par.trigger == "BUTTON" else "MEASURING"
            self.start_count += 1
            self.reply_control(f, "ACK", f.seq, "START")
        elif f.kind == "STOP":
            sid = int(p[0])
            if sid and (not self.active or sid != self.active[0]):
                self.reply_control(f, "ERROR", f.seq, sid, "SCAN_MISMATCH", "WRONG_SCAN")
            else:
                self.reply_control(f, "ACK", f.seq, "STOP")
                if self.active and not self.terminal:
                    self.end("STOPPED", "USER_STOP")
        elif f.kind == "CLEAR_FAULT":
            if self.active or self.terminal:
                self.reply_control(f, "ERROR", f.seq, 0, "BUSY", "STILL_ACTIVE")
            else:
                self.state = "IDLE"
                self.reply_control(f, "ACK", f.seq, "CLEAR_FAULT")
        elif f.kind == "DACK" and self.pending and self.active:
            data = Frame.parse(self.pending[0])
            if tuple(map(int, p)) == (self.active[0], self.row-1, data.seq):
                if self.once("drop_dack"):
                    return
                self.acked += 1
                self.pending = None
                self.state = "MEASURING"
                self.due = self.now + self.speed
        elif f.kind == "EACK" and self.terminal and self.active:
            end = Frame.parse(self.terminal[0])
            if tuple(map(int, p)) == (self.active[0], end.seq):
                self.state = "FAULT" if end.payload[1] == "FAULT" else "IDLE"
                self.terminal = self.active = None

    def button(self):
        if self.state == "ARMED":
            self.state = "MEASURING"
            self.started = self.now
            self.due = self.now + self.speed

    def end(self, result, reason):
        sid, par = self.active
        elapsed = self.elapsed_ms
        if result == "COMPLETE" and not par.closure:
            elapsed += round(60000000/par.speed_mrpm/par.points)
        wire = self.frame("END", sid, result, self.acked, par.expected_rows,
                          elapsed, reason,
                          (self.row-1)//(8*par.repeats) if self.row else -1)
        self.pending = None
        self.terminal = [wire, self.now, 0]
        self.state = "FINISHING"
        if self.fault != "drop_end":
            self.emit(wire)
            if self.fault == "duplicate_end":
                self.emit(wire)

    def tick(self, now):
        self.now = now
        if not self.connected:
            return
        if self.active and self.fault == "silent" and self.row >= self.injection_row:
            return
        if self.active and now-self.last_pc >= 5 and not self.terminal:
            self.end("FAULT", "LINK_LOSS")
        if self.terminal:
            if now - self.terminal[1] >= 1:
                if self.terminal[2] >= 3:
                    end = Frame.parse(self.terminal[0])
                    self.state = "FAULT" if end.payload[1] == "FAULT" else "IDLE"
                    self.active = self.terminal = None
                else:
                    self.terminal[1] = now
                    self.terminal[2] += 1
                    if self.fault != "drop_end":
                        self.emit(self.terminal[0])
            return
        if self.pending:
            if now-self.pending[1] >= .5:
                if self.pending[2] >= 3:
                    self.end("FAULT", "LINK_LOSS")
                else:
                    self.pending[1] = now
                    self.pending[2] += 1
                    self.emit(self.pending[0])
            return
        if not self.active or self.state == "ARMED" or now < self.due:
            return
        sid, par = self.active
        if self.row >= par.expected_rows:
            self.end("COMPLETE", "NONE")
            return
        if self.row >= self.injection_row:
            if self.once("disconnect"):
                self.connected = False
                return
            if self.once("boot"):
                self.emit(encode(0, 0, "BOOT", "LOG_SIM_01", "1.0.0"))
                self.active = None
                self.session = self.seq = 0
                self.state = "IDLE"
                return
        k, ch, rep = self.row//(8*par.repeats), self.row//par.repeats % 8, self.row % par.repeats
        target = k*360000//par.points
        radius = radial(self.shape, target*math.pi/180000, ch)
        cal = self.calibration["channels"][ch]
        distance = round(cal["H_mm"] + cal["offset_mm"] - radius)
        disabled = self.calibration.get("simulation_disabled_channels", []) if self.calibration.get("test_only") else []
        if self.calibration.get("trial_profile") == "REAL_7CH_CH1_DISABLED_V1":
            disabled = [1]
        quality = 1 if ch in disabled or (self.fault == "invalid" and ch == 3) else 0
        if self.fault == "closure" and k == par.points and ch == 2:
            distance += 4
        self.elapsed_ms = round((self.row+1)*par.timing_ms + (k+1)*par.settle_ms + k*60000000/par.speed_mrpm/par.points)
        wire = self.frame("DATA", sid, self.row, k, ch, rep,
                          self.elapsed_ms,
                          target, target, distance if not quality else -1, quality, 0 if not quality else 4)
        self.pending = [wire, now, 0]
        self.row += 1
        self.state = "WAIT_DATA_ACK"
        if self.row-1 >= self.injection_row and self.once("drop_data"):
            return
        if self.row-1 >= self.injection_row and self.once("crc"):
            self.emit(wire[:-6] + b"0000\r\n")
        else:
            self.emit(wire)
        if self.row-1 >= self.injection_row and self.once("duplicate"):
            self.emit(wire)
        if self.row-1 >= self.injection_row and self.once("conflict"):
            f = Frame.parse(wire)
            vals = list(f.payload)
            vals[8] = str(distance+1)
            self.emit(self.frame("DATA", *vals))


class SimTransport:
    def __init__(self, **kwargs):
        self.device = DeviceSimulator(**kwargs)

    def write(self, wire, now=None):
        if not self.device.connected:
            raise TransportError("模拟断线")
        self.device.receive(wire, time.monotonic() if now is None else now)

    def read(self, now=None):
        self.device.tick(time.monotonic() if now is None else now)
        if not self.device.connected:
            raise TransportError("模拟断线")
        # Deliberately fragment frames, including repeated/stuck frames.
        data = bytes(self.device.out[:113])
        del self.device.out[:113]
        return data

    def close(self):
        self.device.connected = False

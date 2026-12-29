"""Qt-independent host state machine. Call only from one IO worker."""
from collections import deque
import copy
import secrets
import time
from .protocol import Frame, StreamDecoder, encode
from .config import ScanParameters
from .storage import RAW_COLUMNS, SessionStore, utc
from .transport import TransportError

ERROR_TEXT = dict(BUSY="设备忙或扫描ID已使用", BAD_ARG="参数格式或范围错误", UNSUPPORTED="固件不支持所选参数或功能",
                  SCAN_MISMATCH="扫描ID与设备当前任务不符", SENSOR_OFFLINE="传感器离线", MOTOR_FAULT="电机故障",
                  MOTOR_TIMEOUT="电机到位超时", STALE_SEQ="控制序号已过期", SEQ_CONFLICT="相同序号对应不同命令", INTERNAL="设备内部错误")
STATE_TEXT = dict(IDLE="空闲", ARMED="等待实体开始键", MOVING="正在转动", SETTLING="等待停稳", MEASURING="正在测距",
                  WAIT_DATA_ACK="等待数据确认", FINISHING="等待终结确认", FAULT="故障")
END_TEXT = dict(COMPLETE="完整采集", STOPPED="已停止", FAULT="设备故障", TRANSFER_INCOMPLETE="传输不完整")


class Acquisition:
    def __init__(self, transport, emit=None, session=None, store_factory=SessionStore):
        self.transport = transport
        self.emit = emit or (lambda name, value: None)
        self.session = session or secrets.randbelow(0xffffffff-1)+1
        self.seq = 0
        self.scan_id = 0
        self.store_factory = store_factory
        self.store = None
        self.pending = None
        self.handshaken = False
        self.device = {}
        self.device_state = "UNKNOWN"
        self.state = "DISCONNECTED"
        self.active = False
        self.connected = True
        self.records = {}
        self.record_payload = {}
        self.seen_seq = {}
        self.end_seen = None
        self.local_fault = None
        self.now = time.monotonic()
        self.last_rx = self.last_ping = self.now
        self.uptime = None
        self.idle_pongs = 0
        self.start_seen = False
        self.history = deque(maxlen=200)
        self.pings = deque(maxlen=16)
        self.decoder = StreamDecoder(self.decode_error)

    @property
    def ready(self):
        return self.connected and self.handshaken and not self.active and self.pending is None and self.device_state == "IDLE"

    def status(self, state, text=None):
        self.state = state
        self.emit("status", dict(state=state, text=text or state, ready=self.ready))

    def log(self, direction, wire, error=None):
        self.history.append((direction, wire, error))
        if self.store and not self.store.closed:
            self.store.log(direction, wire, error)
        self.emit("log", dict(direction=direction, wire=wire.decode("ascii", errors="backslashreplace").rstrip(), error=error))

    def decode_error(self, reason, wire):
        self.log("mcu_to_pc", wire, reason)

    def make(self, kind, *payload):
        if self.seq >= 0xffffff00:
            raise ValueError("会话序号接近耗尽，请停止并重新连接")
        self.seq += 1
        return encode(self.session, self.seq, kind, *payload)

    def transmit(self, wire, durable_log=True):
        if durable_log:
            self.log("pc_to_mcu", wire)
        self.transport.write(wire, self.now)

    def send(self, kind, *payload):
        wire = self.make(kind, *payload)
        self.transmit(wire)
        return self.seq

    def control(self, kind, *payload):
        if self.pending:
            raise ValueError("已有控制命令等待确认")
        wire = self.make(kind, *payload)
        self.pending = dict(kind=kind, wire=wire, seq=self.seq, sent=self.now, retries=0)
        self.transmit(wire)

    def connect(self, now=None):
        self.now = time.monotonic() if now is None else now
        self.last_rx = self.last_ping = self.now
        self.control("HELLO")
        self.status("HANDSHAKE", "正在握手 LOG V1")

    def start(self, root, config):
        if not self.ready:
            raise ValueError("须握手并确认设备IDLE后开始；未知状态请先停止/重新连接")
        p = ScanParameters(**config["parameters"])
        p.validate()
        if self.seq + p.expected_rows*4 + 20000 >= 0xffffff00 or self.scan_id >= 0xffffff00:
            raise ValueError("会话序号接近耗尽，请重新连接握手后开始")
        from .config import validate_calibration, with_manual_offset_provenance
        validate_calibration(config["calibration"], config["length_mm"], config["board_origin_mm"], config["mode"] == "REAL")
        from .config import is_real_trial, is_partial_trial, REAL_TRIAL_FIRMWARE, PARTIAL_TRIAL_FIRMWARE, R2_FIRMWARE
        if config['mode'] == 'REAL' and p.repeats == 2 and self.device['firmware'] not in R2_FIRMWARE:
            raise ValueError('每路2次须先烧录配套1.1.3固件；旧固件可暂选1、3、5次')
        if is_partial_trial(config["calibration"]):
            if self.device["firmware"] not in (PARTIAL_TRIAL_FIRMWARE, '1.1.3-PARTIAL') or not self.device["caps"] & 1:
                raise ValueError("实物可用通道重建须配套1.1.2/1.1.3-PARTIAL固件及有效实际角度反馈")
        elif is_real_trial(config["calibration"]):
            if (self.device["firmware"] not in (REAL_TRIAL_FIRMWARE, '1.1.3-7CH-TRIAL') or
                    self.device["channel_mask"] != 253 or not self.device["caps"] & 1):
                raise ValueError("七路实物联调须烧录1.1.1-7CH-TRIAL固件，仅CH1禁用，其余七路在线且实际角度反馈有效")
        elif self.device["channel_mask"] != 255 or not self.device["caps"] & 1:
            raise ValueError("设备须八路在线且支持实际角度")
        if p.points > self.device["max_points"] or p.repeats > self.device["max_repeats"]:
            raise ValueError("采样参数超过设备声明的能力")
        if p.trigger == "BUTTON" and not self.device["caps"] & 2:
            raise ValueError("设备未声明支持实体开始键")
        if self.store:
            self.store.close()
        self.scan_id += 1
        metadata = copy.deepcopy(config)
        metadata["calibration"] = with_manual_offset_provenance(metadata["calibration"])
        metadata.update(session=self.session, scan_id=self.scan_id, device=copy.deepcopy(self.device))
        self.store = self.store_factory(root, metadata)  # Must succeed before START.
        for direction, wire, error in self.history:
            self.store.log(direction, wire, error)
        self.config = metadata
        self.parameters = p
        self.records = {}
        self.record_payload = {}
        self.end_seen = None
        self.local_fault = None
        self.idle_pongs = 0
        self.start_seen = False
        self.active = True
        self.emit("session", dict(path=str(self.store.path), expected_rows=p.expected_rows, mode=config["mode"]))
        self.status("STARTING", "准备完成，等待START确认")
        self.control("START", *p.payload(self.scan_id))

    def stop(self):
        if not self.connected or not self.handshaken:
            return
        if self.pending and self.pending["kind"] == "STOP":
            return
        self.pending = None  # STOP preempts an uncertain START and all its retries.
        self.status("STOPPING", "正在请求停止；以END和设备状态为准")
        self.control("STOP", 0)

    def clear_fault(self):
        if self.active or not self.handshaken:
            raise ValueError("须停止并完成收尾后清故障")
        self.control("CLEAR_FAULT")

    def protocol_fault(self, text):
        if not self.local_fault:
            self.local_fault = text
            self.emit("error", "协议错误：" + text)
        self.stop()

    def interrupt(self, status, reason, try_stop=True):
        if try_stop and self.connected and self.handshaken:
            try:
                self.transmit(self.make("STOP", 0), durable_log=False)
            except Exception:
                pass
        if self.active and self.store:
            try:
                self.store.finish(status, error=reason, transfer_complete=False, unique_rows=len(self.records))
            except OSError as exc:
                reason += "；本地收尾失败：" + str(exc)
            self.active = False
            self.emit("finished", dict(path=str(self.store.path), complete=False, status=status))
        self.pending = None
        self.device_state = "UNKNOWN"
        self.emit("error", reason)
        self.status(status, reason)

    def disk_failure(self, exc):
        path = str(self.store.path) if self.store else "尚未创建目录"
        # A failed append/log/metadata write must never be followed by its ACK.
        self.interrupt("STORAGE_ERROR", f"保存失败：{path}；{exc}。未确认失败记录，已尝试STOP，请核查设备。")
        self.connected = self.handshaken = False
        try:
            self.transport.close()
        except OSError:
            pass

    def receive(self, f):
        if f.kind == "BOOT":
            self.interrupt("INTERRUPTED", "设备BOOT：本轮中断，请重新连接握手，不会自动续扫", try_stop=False)
            self.handshaken = False
            return
        if f.session != self.session:
            return
        if f.kind not in ("HELLO_OK", "ACK", "ERROR", "PONG", "DATA", "END"):
            return
        content = (f.kind, f.payload)
        if f.seq in self.seen_seq and self.seen_seq[f.seq] != content:
            self.protocol_fault("设备seq重复但内容改变")
            return
        self.seen_seq[f.seq] = content
        self.last_rx = self.now
        p = f.payload
        if f.kind == "HELLO_OK":
            if not self.pending or self.pending["kind"] != "HELLO" or int(p[0]) != self.pending["seq"]:
                return
            self.pending = None
            self.handshaken = True
            self.device = dict(device_id=p[1], firmware=p[2], channel_mask=int(p[3]),
                               max_points=int(p[4]), max_repeats=int(p[5]), caps=int(p[6]))
            self.emit("device", self.device)
            self.status("CONNECTED", "LOG V1握手成功，正在查询设备状态")
            self.ping()
        elif f.kind == "ACK":
            if self.pending and int(p[0]) == self.pending["seq"] and p[1] == self.pending["kind"]:
                self.pending = None
                if p[1] == "START" and self.state != "STOPPING":
                    self.start_seen = True
                    self.status("ARMED" if self.parameters.trigger == "BUTTON" else "SCANNING", "待实体键触发" if self.parameters.trigger == "BUTTON" else "正在采集，结束后重建")
                elif p[1] == "CLEAR_FAULT":
                    self.ping()
                elif p[1] == "STOP" and not self.active:
                    self.ping()
        elif f.kind == "ERROR":
            self.emit("error", f"设备错误：{ERROR_TEXT[p[2]]}（{p[2]}；{p[3]}）")
            if self.pending and int(p[0]) == self.pending["seq"]:
                operation = self.pending["kind"]
                self.pending = None
                if operation == "START" and self.active:
                    self.interrupt("REJECTED", "开始请求被设备拒绝：" + ERROR_TEXT[p[2]], try_stop=False)
        elif f.kind == "PONG":
            if int(p[0]) not in self.pings:
                return
            uptime = int(p[8])
            if self.uptime is not None and ((uptime-self.uptime) & 0xffffffff) > 0x80000000:
                self.interrupt("INTERRUPTED", "设备uptime回退，请重新握手", try_stop=False)
                self.handshaken = False
                return
            self.uptime = uptime
            self.device_state = p[1]
            self.emit("device_state", dict(state=p[1], scan_id=int(p[2]), fault=p[7]))
            if self.active and self.start_seen and p[1] in ("IDLE", "FAULT") and p[2] == "0":
                self.idle_pongs += 1
                if self.idle_pongs >= 2:
                    self.interrupt("TERMINATION_UNKNOWN", "连续两次设备已空闲/故障但未收到END，保留为中断扫描", try_stop=False)
            else:
                self.idle_pongs = 0
            if not self.active and not self.pending:
                self.status("READY" if p[1] == "IDLE" else "DEVICE_FAULT", "设备空闲，可开始" if p[1] == "IDLE" else "设备状态：" + STATE_TEXT[p[1]])
        elif f.kind == "DATA":
            if not self.active or int(p[0]) != self.scan_id:
                self.emit("error", "忽略非本轮DATA，未确认，查询设备状态")
                self.ping()
                return
            self.start_seen = True
            row, k, ch, rep = map(int, p[1:5])
            par = self.parameters
            if (k >= par.points+par.closure or rep >= par.repeats or
                    row != (k*8+ch)*par.repeats+rep or int(p[6]) != k*360000//par.points):
                self.protocol_fault("DATA索引/目标角不符合本轮参数")
                return
            if row in self.records:
                if self.record_payload[row] != p:
                    self.protocol_fault("同row出现不同内容，原记录未覆盖")
                    return
                is_new = False
            else:
                if row != len(self.records):
                    self.protocol_fault("DATA未按row连续递增")
                    return
                values = [self.session, *map(int, p)]
                record = dict(zip(RAW_COLUMNS[:-1], values), rx_utc=utc())
                self.store.append(record)
                self.records[row] = record
                self.record_payload[row] = p
                is_new = True
            self.send("DACK", self.scan_id, row, f.seq)
            if is_new:
                self.emit("data", dict(record=record, count=len(self.records), expected=par.expected_rows))
            if len(self.records) == par.expected_rows and self.state != "STOPPING":
                self.status("FINISHING", "记录已收齐，正在完成一圈，等待END")
        elif f.kind == "END":
            if int(p[0]) != self.scan_id or self.store is None:
                return
            if self.end_seen:
                if self.end_seen != content:
                    self.emit("error", "终结帧冲突，未确认改变的END")
                    return
                self.send("EACK", self.scan_id, f.seq)
                return
            if not self.active:
                return
            expected = self.parameters.expected_rows
            complete = (p[1] == "COMPLETE" and int(p[2]) == int(p[3]) == expected
                        and set(self.records) == set(range(expected)) and not self.local_fault
                        and int(p[6]) == self.parameters.points-1+self.parameters.closure)
            status = "COMPLETE" if complete else ("TRANSFER_INCOMPLETE" if p[1] == "COMPLETE" else p[1])
            self.store.finish(status, transfer_complete=bool(complete), unique_rows=len(self.records),
                              end=dict(zip("scan_id result rows_acked expected_rows elapsed_ms reason last_k".split(), p)),
                              protocol_error=self.local_fault)
            self.end_seen = content
            self.active = False
            if self.pending and self.pending["kind"] == "START":
                self.pending = None
            self.send("EACK", self.scan_id, f.seq)  # Durable terminal metadata precedes EACK; compute follows it.
            self.status(status, "传输完整，后台重建中" if complete else "已保留部分扫描：" + END_TEXT[status])
            self.emit("finished", dict(path=str(self.store.path), complete=bool(complete), status=status))
            self.ping()

    def ping(self):
        if self.handshaken:
            ref = self.send("PING")
            self.pings.append(ref)
            self.last_ping = self.now

    def step(self, now=None):
        if not self.connected:
            return
        self.now = time.monotonic() if now is None else now
        try:
            chunk = self.transport.read(self.now)
            for f in self.decoder.feed(chunk, self.now):
                self.log("mcu_to_pc", f.wire)
                self.receive(f)
            self.decoder.expire(self.now)
            if self.pending and self.now-self.pending["sent"] >= .5:
                if self.pending["retries"] < 3:
                    self.pending["retries"] += 1
                    self.pending["sent"] = self.now
                    self.transmit(self.pending["wire"])
                else:
                    operation = self.pending["kind"]
                    self.pending = None
                    if operation == "START":
                        self.emit("error", "START确认超时，设备接受状态未知；优先STOP,0")
                        self.stop()
                    elif operation == "STOP":
                        self.interrupt("INTERRUPTED", "STOP未确认，无法证明设备停稳，请使用实体停止/电源开关", try_stop=False)
                    else:
                        self.emit("error", operation + "应答超时，请重新连接或确认设备状态")
                        if operation == "HELLO":
                            self.connected = False
                            self.status("HANDSHAKE_FAILED", "握手失败，不允许扫描")
            if self.handshaken and self.now-self.last_ping >= 1:
                self.ping()
            if self.now-self.last_rx >= 5:
                self.interrupt("INTERRUPTED", "5秒未收到设备合法帧；已尝试STOP，停稳未知，请使用实体停止/电源开关")
                self.connected = self.handshaken = False
        except TransportError as exc:
            self.interrupt("INTERRUPTED", f"通信断线：{exc}；无法证明停稳，请使用实体停止/电源开关", try_stop=False)
            self.connected = self.handshaken = False
        except OSError as exc:
            self.disk_failure(exc)

    def close(self):
        if self.active:
            self.interrupt("INTERRUPTED", "窗口/连接关闭，已尝试停止；请核查设备停稳")
        if self.store:
            self.store.close()
        self.transport.close()
        self.connected = self.handshaken = False

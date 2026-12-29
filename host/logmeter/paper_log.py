"""Stationary paper samples using the shipped LOG firmware's first-angle barrier.

Never DACK the final row at k=0: that ACK would authorize movement to k=1.
Each batch ends with STOPPED/USER_STOP, not a fictitious complete scan.
"""
import secrets
from .protocol import StreamDecoder, encode


class LogPaperSession:
    FIRMWARE = {'1.1.0-MOTOR', '1.1.1-7CH-TRIAL', '1.1.2-PARTIAL',
                '1.1.3-MOTOR', '1.1.3-7CH-TRIAL', '1.1.3-PARTIAL'}
    TIMING_MS = 200  # Match the production scan's default measurement budget.

    def __init__(self, target, send, persist, session=None):
        self.target, self.send_wire, self.persist = target, send, persist
        self.session = session or secrets.randbelow(0xfffffffe)+1
        self.seq = self.scan_id = 0
        self.samples = [[] for _ in range(8)]
        self.missing, self.sites = set(), {}
        self.device, self.ends, self.seen = {}, [], {}
        self.decoder = StreamDecoder()
        self.pending = None
        self.pings = set()
        self.phase = 'NEW'
        self.active = self.done = self.cancelled = False
        self.error = None
        self.now = self.phase_at = self.last_ping = 0.
        self.rows = {}

    def send(self, kind, *payload, control=False):
        self.seq += 1
        wire = encode(self.session, self.seq, kind, *payload)
        if control:
            self.pending = dict(kind=kind, seq=self.seq, wire=wire, at=self.now, retries=0)
        if kind == 'PING':
            self.pings.add(self.seq)
        self.send_wire(wire)
        return self.seq

    def begin(self, now):
        self.now = self.phase_at = self.last_ping = now
        self.phase = 'HELLO'
        self.send('HELLO', control=True)

    def make_emergency_stop(self):
        self.seq += 1
        return encode(self.session, self.seq, 'STOP', self.scan_id)

    def stop(self, error=None, cancelled=False):
        self.error = self.error or error
        self.cancelled |= cancelled
        if self.active:
            if self.phase != 'STOPPING':
                self.phase, self.phase_at = 'STOPPING', self.now
                self.send('STOP', self.scan_id, control=True)
        else:
            self.done = True

    def start_batch(self):
        remaining = max(self.target-len(v) for ch, v in enumerate(self.samples) if ch not in self.missing)
        self.repeats = min((1, 3, 5), key=lambda n: (abs(n-min(5, remaining)), n))
        if self.repeats > self.device['max_repeats']:
            self.repeats = 1
        self.scan_id += 1
        self.rows = {}
        self.phase, self.phase_at = 'SAMPLING', self.now
        self.active = True  # START may reach the MCU even if its ACK is lost.
        self.send('START', self.scan_id, 36, self.repeats, self.TIMING_MS, 200, 1000, 0, 'NOW', control=True)

    def feed(self, chunk, now):
        self.now = now
        for frame in self.decoder.feed(chunk, now):
            if frame.kind == 'BOOT':
                if self.device:
                    self.stop('采样期间单片机重启，本位置数据不可使用。')
                continue
            if frame.session != self.session or self.done:
                continue
            previous = self.seen.get(frame.seq)
            if previous is not None and previous != frame.wire:
                self.stop('设备序号冲突，已停止本次标定。')
                continue
            self.seen[frame.seq] = frame.wire
            self.handle(frame)

    def handle(self, frame):
        p = frame.payload
        if frame.kind == 'HELLO_OK' and self.phase == 'HELLO':
            if not self.pending or int(p[0]) != self.pending['seq']:
                return
            if p[1] != 'LOG_F103_8CH' or p[2] not in self.FIRMWARE:
                self.stop('该固件尚未核实起始角度停等行为，未发送START。')
                return
            if not int(p[6]) & 1:
                self.stop('电机实际角度反馈不可用，请检查PB10/PB11接线、电机供电及串口菜单；标定未启动。')
                return
            if int(p[4]) < 36 or not int(p[3]):
                self.stop('固件未报告可用测距通道或必要能力。')
                return
            self.device = dict(device_id=p[1], firmware=p[2], channel_mask=int(p[3]), max_repeats=int(p[5]))
            self.missing = {ch for ch in range(8) if not int(p[3]) & (1 << ch)}
            self.pending = None
            self.phase, self.phase_at = 'WAIT_IDLE', self.now
            self.ping()
        elif frame.kind == 'PONG' and int(p[0]) in self.pings:
            self.pings.discard(int(p[0]))
            if self.phase == 'WAIT_IDLE':
                if p[1] == 'FAULT':
                    self.stop('设备处于故障状态：'+p[7]+'；请先在主窗口排查并清除故障。')
                elif p[1] == 'IDLE' and int(p[2]) == 0:
                    if self.complete:
                        self.done = True
                    elif self.cancelled or self.error:
                        self.done = True
                    else:
                        self.start_batch()
                elif not self.scan_id:
                    self.stop('设备正在执行其他任务，请先在主窗口停止后重新标定。')
        elif frame.kind == 'ACK':
            if self.pending and int(p[0]) == self.pending['seq'] and p[1] == self.pending['kind']:
                self.pending = None
        elif frame.kind == 'ERROR':
            if self.pending and int(p[0]) == self.pending['seq']:
                if self.pending['kind'] == 'START':
                    self.active = False  # Definitive rejection, no scan was accepted.
                self.pending = None
                self.stop('固件拒绝标定请求：'+p[2]+' / '+p[3])
        elif frame.kind == 'DATA' and self.active and int(p[0]) == self.scan_id:
            if self.phase == 'STOPPING':
                return  # In particular, never ACK the final first-angle row.
            row, k, ch, rep = map(int, p[1:5])
            if k != 0 or int(p[6]) != 0 or abs(int(p[7])) > 500:
                self.stop('收到非起始角度数据，已停止；本位置不得用于纸面标定。')
                return
            if row != ch*self.repeats+rep or rep >= self.repeats:
                self.stop('标定DATA行索引与首角度顺序不符。')
                return
            if row in self.rows:
                if self.rows[row] != p:
                    self.stop('同一标定行内容冲突。')
                    return
            else:
                if row != len(self.rows):
                    self.stop('标定首角度数据缺行。')
                    return
                self.rows[row] = p
                if int(p[9]) == 0 and 1 <= int(p[8]) <= 2000:
                    self.missing.discard(ch)
                    if len(self.samples[ch]) < self.target:
                        self.samples[ch].append(int(p[8]))
            if self.pending and self.pending['kind'] == 'START':
                self.pending = None
            # Persist received data BEFORE acknowledging, including duplicate rows.
            self.persist(self)
            if row == 8*self.repeats-1:
                for channel in range(8):
                    if not self.samples[channel]:
                        self.missing.add(channel)
                self.stop()
            else:
                self.send('DACK', self.scan_id, row, frame.seq)
        elif frame.kind == 'END':
            scan = int(p[0])
            if any(e['scan_id'] == scan and e['payload'] == list(p) and e['seq'] == frame.seq for e in self.ends):
                self.send('EACK', scan, frame.seq)
                return
            if not self.active or scan != self.scan_id:
                return
            expected_ack = max(0, len(self.rows)-1)
            ack_valid = (0 <= int(p[2]) <= len(self.rows)) if self.cancelled or self.error else int(p[2]) == expected_ack
            if (self.phase != 'STOPPING' or p[1] != 'STOPPED' or p[5] != 'USER_STOP'
                    or not ack_valid or int(p[3]) != 36*8*self.repeats or int(p[6]) != (0 if self.rows else -1)):
                self.error = self.error or '标定未正常停止：'+p[1]+' / '+p[5]
            self.ends.append(dict(scan_id=scan, seq=frame.seq, payload=list(p)))
            self.persist(self)  # Terminal record is durable before EACK.
            self.send('EACK', scan, frame.seq)
            self.active = False
            self.pending = None
            if not any(self.samples):
                self.error = self.error or '本位置没有有效距离；请检查纸面位置及传感器。'
            self.phase, self.phase_at = 'WAIT_IDLE', self.now
            self.ping()

    @property
    def complete(self):
        return any(self.samples) and all(len(v) >= self.target or ch in self.missing
                                         for ch, v in enumerate(self.samples))

    def ping(self):
        self.last_ping = self.now
        self.send('PING')

    def tick(self, now, cancel=False):
        self.now = now
        self.decoder.expire(now)
        if self.done:
            return
        if cancel:
            self.stop(cancelled=True)
        if self.done:
            return
        if self.pending and now-self.pending['at'] >= .5:
            if self.pending['retries'] < 3:
                self.pending['at'] = now
                self.pending['retries'] += 1
                self.send_wire(self.pending['wire'])
            else:
                kind = self.pending['kind']
                self.pending = None
                if kind == 'STOP':
                    self.error = self.error or 'STOP无应答，未确认停机；请检查连接并现场确认电机状态。'
                    self.done = True
                else:
                    self.stop('LOG '+kind+'超时；当前固件请使用115200并关闭其他串口程序。')
        if self.done:
            return
        if now-self.last_ping >= 1.:
            self.ping()
        if self.phase == 'STOPPING' and now-self.phase_at >= 6.:
            self.error = self.error or '未收到停止END，无法确认停机；本位置数据不可使用。'
            self.done = True
        elif self.phase in ('WAIT_IDLE', 'SAMPLING') and now-self.phase_at >= 20.:
            self.stop('等待设备空闲或首角度测距超时。')

"""Execute production log_v1.c as Cortex-M3 instructions against the host codec/state machine."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'/'.deps'))
parser = argparse.ArgumentParser()
parser.add_argument('--host', type=Path, required=True, help='Existing 上位机 directory, not another implementation')
parser.add_argument('--partial', action='store_true', help='Available-channel trial profile')
parser.add_argument('--seven', action='store_true', help='Build and check dedicated seven-channel real trial profile')
parser.add_argument('--tools', type=Path, default=Path(r'D:\Program Files\CubeCLT\STM32CubeCLT_1.18.0\GNU-tools-for-STM32\bin'))
args, rest = parser.parse_known_args()
sys.path.insert(0, str(args.host.resolve()))
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_XPSR, UC_ARM_REG_PC
from logmeter.protocol import encode, Frame, crc16
from logmeter.acquisition import Acquisition


def build():
    out = ROOT/'tests'/'build'
    out.mkdir(exist_ok=True)
    subprocess.run([str(args.tools/'arm-none-eabi-gcc.exe'), '-mcpu=cortex-m3', '-mthumb', '-Os',
                    '-ffreestanding', '-fno-builtin', '-nostdlib', '-Wall', '-Wextra', '-Werror',
                    *(['-DLOG_REAL_TRIAL_PARTIAL=1'] if args.partial else (['-DLOG_REAL_TRIAL_7CH=1'] if args.seven else [])), '-I'+str(ROOT/'Source'), str(ROOT/'Source'/'log_v1.c'), str(ROOT/'Source'/'motor_emm.c'), str(ROOT/'tests'/'protocol_harness.c'),
                    '-T'+str(ROOT/'tests'/'protocol_test.ld'), '-lgcc', '-o', str(out/'protocol.elf')], check=True)
    subprocess.run([str(args.tools/'arm-none-eabi-objcopy.exe'), '-O', 'binary', str(out/'protocol.elf'), str(out/'protocol.bin')], check=True)
    symbols = subprocess.check_output([str(args.tools/'arm-none-eabi-nm.exe'), str(out/'protocol.elf')], text=True)
    return (out/'protocol.bin').read_bytes(), {p[2]:int(p[0],16) for line in symbols.splitlines() if len(p:=line.split())==3}



class Peer:
    def __init__(self, mask=255, fault=0, attached=False):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.mem_map(0x10000, 0x10000)
        self.uc.mem_write(0x10000, IMAGE)
        self.uc.mem_map(0x20000000, 0x5000)
        self.uc.mem_write(0x1fff0, b'\x00\xbe')
        self.now = 0
        self.attached = attached
        self.options, self.flags, self.velocity, self.motor_position = 6, 3, 0, 0
        self.options_high = 0
        self.auto_move = self.auto_stop = True
        self.drop_motor = set()
        self.drop_once_pc = set()
        self.drop_start_ack = False
        self.output_history = []
        self.input_history = []
        self.reverse_position = False
        self.motor_commands = []
        self.last_pulses = 0
        self.call('test_init', mask, fault)

    def call(self, name, *values):
        for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2), values):
            self.uc.reg_write(reg, value & 0xffffffff)
        self.uc.reg_write(UC_ARM_REG_SP, 0x20005000)
        self.uc.reg_write(UC_ARM_REG_LR, 0x1fff1)
        self.uc.reg_write(UC_ARM_REG_XPSR, 0x01000000)
        self.uc.emu_start(SYMBOLS[name] | 1, 0x1fff0, count=300000)
        assert self.uc.reg_read(UC_ARM_REG_PC) == 0x1fff0, 'Firmware did not return'

    def global_value(self,name):
        return int.from_bytes(self.uc.mem_read(SYMBOLS[name],4),'little')

    def set_global(self,name,value):
        self.uc.mem_write(SYMBOLS[name],(value & 0xffffffff).to_bytes(4,'little'))

    def pump_motor(self):
        for _ in range(20):
            size=self.global_value('test_motor_count')
            if not size: return
            data=bytes(self.uc.mem_read(SYMBOLS['test_motor_output'],size))
            self.call('test_clear_motor_output')
            while data:
                code=data[1]
                n={0xfd:13,0xf3:6,0xfe:5,0x0a:4,0x50:4}.get(code,3)
                command,data=data[:n],data[n:]
                assert len(command)==n and command[0]==1 and command[-1]==0x6b
                self.motor_commands.append((self.now,command))
                if not self.attached or code in self.drop_motor: continue
                if code==0x1a: reply=bytes([1,code,self.options_high,self.options,0x6b])
                elif code==0x3a: reply=bytes([1,code,self.flags,0x6b])
                elif code==0x35: reply=bytes([1,code,0])+self.velocity.to_bytes(2,'big')+b'\x6b'
                elif code==0x36:
                    pos=-self.motor_position if self.reverse_position else self.motor_position
                    reply=bytes([1,code,int(pos<0)])+abs(pos).to_bytes(4,'big')+b'\x6b'
                else:
                    if code==0xfd:
                        self.last_pulses=int.from_bytes(command[6:10],'big')
                        if self.auto_move:
                            self.motor_position=round(self.last_pulses*65536/3200)*(-1 if command[2] else 1)
                            self.velocity=0
                            self.flags|=3
                        else:
                            self.velocity=1
                            self.flags=(self.flags|1)&~2
                    elif code==0xfe and self.auto_stop:
                        self.velocity=0
                        self.flags|=2
                    elif code==0xf3: self.flags|=1
                    elif code==0x0a: self.motor_position=0
                    elif code==0x50: self.flags|=0x80
                    reply=bytes([1,code,2,0x6b])
                for byte in reply: self.call('motor_feed',byte,self.now)
        raise AssertionError('Unbounded motor request chain')

    def read(self, now=None):
        if now is not None: self.tick(int(now*1000)&0xffffffff)
        size=self.global_value('test_output_count')
        data=bytes(self.uc.mem_read(SYMBOLS['test_output'],size)) if size else b''
        self.call('test_clear_output')
        emitted=[]
        for wire in data.splitlines(keepends=True):
            frame=Frame.parse(wire)
            self.output_history.append(frame)
            if self.drop_start_ack and frame.kind=='ACK' and frame.payload[1]=='START':
                self.drop_start_ack=False
            else: emitted.append(wire)
        return b''.join(emitted)

    def write(self, wire, now=None):
        try: self.input_history.append(Frame.parse(wire))
        except ValueError: pass
        if self.drop_once_pc:
            try:
                kind=Frame.parse(wire).kind
                if kind in self.drop_once_pc:
                    self.drop_once_pc.remove(kind)
                    return
            except ValueError: pass
        if now is not None: self.now=int(now*1000)&0xffffffff
        for byte in wire:
            self.call('log_v1_feed',byte,self.now)
            self.pump_motor()

    def exchange(self,wire,ms=None):
        self.write(wire,None if ms is None else ms/1000)
        return self.read()

    def tick(self,ms):
        self.now=ms&0xffffffff
        self.call('log_v1_tick',self.now)
        self.pump_motor()

    def warm(self,duration=300):
        start=self.now
        for ms in range(10,duration+1,10): self.tick(start+ms)

    def close(self): pass


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.peer=Peer()

    def frame(self, seq, kind, *payload, session=1001):
        return encode(session,seq,kind,*payload)

    def reply(self, seq, kind, *payload, ms=None, session=1001):
        return Frame.parse(self.peer.exchange(self.frame(seq,kind,*payload,session=session),ms))

    def test_handshake_mask_caps_crc_and_directional_sequence(self):
        p=Peer(mask=253)
        first=p.exchange(self.frame(1,'HELLO'))
        f=Frame.parse(first)
        self.assertEqual((f.session,f.seq,f.kind,f.payload), (1001,1,'HELLO_OK',('1','LOG_F103_8CH','1.1.3-MOTOR','253','144','5','2')))
        self.assertEqual(p.exchange(self.frame(1,'HELLO')),first)
        pong=Frame.parse(p.exchange(self.frame(99,'PING'), 1234))
        self.assertEqual(pong.seq,2)
        self.assertEqual(pong.payload,('99','IDLE','0','-1','-1','-1','-1','NONE','1234'))
        raw=b'123456789'
        self.peer.uc.mem_write(0x20004f00,raw)
        self.peer.call('log_v1_crc',0x20004f00,len(raw))
        self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0)&0xffff,0x29b1)
        self.assertTrue(first.endswith(b'\r\n'))

    def test_split_noise_crc_length_timeout_and_wrap(self):
        wire=self.frame(1,'HELLO')
        bad=wire.replace(b'HELLO',b'HELLX')
        self.assertEqual(self.peer.exchange(bad),b'')
        self.assertEqual(self.peer.exchange(b'noise\xff\x00@'+b'A'*300+b'\n'),b'')
        self.peer.exchange(wire[:10],100)
        self.peer.tick(1100)
        self.assertEqual(self.peer.exchange(wire[10:],1100),b'')
        for byte in wire[:-1]:
            self.assertEqual(self.peer.exchange(bytes([byte]),1200),b'')
        self.assertEqual(Frame.parse(self.peer.exchange(wire[-1:],1200)).kind,'HELLO_OK')
        self.assertEqual(Frame.parse(self.peer.exchange(self.frame(2,'HELLO').replace(b'\r\n',b'\n'),1200)).seq,2)
        self.peer=Peer()
        self.reply(1,'HELLO',ms=0xfffffff0)
        self.assertEqual(self.reply(2,'PING',ms=0x20).payload[1],'IDLE')

    def test_control_cache_stale_conflict_and_new_session(self):
        initial=self.peer.exchange(self.frame(1,'HELLO'))
        self.assertEqual(self.reply(1,'STOP',0).payload[2],'SEQ_CONFLICT')
        self.assertEqual(self.peer.exchange(self.frame(1,'HELLO')),initial)
        for seq in range(2,11):
            self.assertEqual(self.reply(seq,'STOP',0).payload, (str(seq),'STOP'))
        self.assertEqual(self.reply(1,'HELLO').payload[2],'STALE_SEQ')
        self.assertEqual(self.peer.exchange(self.frame(99,'PING',session=777)),b'')
        new=self.reply(1,'HELLO',session=777)
        self.assertEqual((new.session,new.seq),(777,1))

    def test_start_never_claims_motion_or_completion(self):
        self.reply(1,'HELLO')
        f=self.reply(2,'START',1,72,3,200,200,6000,1,'NOW')
        self.assertEqual(f.payload[2: ],('MOTOR_TIMEOUT','FEEDBACK_REQUIRED'))
        self.assertEqual(self.reply(3,'STOP',1).payload[2],'SCAN_MISMATCH')
        self.assertEqual(self.reply(4,'STOP',0).kind,'ACK')
        self.assertEqual(self.peer.read(),b'')
        self.assertEqual(self.reply(5,'START',1,72,3,200,200,6000,1,'BUTTON').payload[2],'MOTOR_TIMEOUT')
        self.peer=Peer(mask=253)
        self.reply(1,'HELLO')
        self.assertEqual(self.reply(2,'START',1,72,3,200,200,6000,1,'NOW').payload[2],'SENSOR_OFFLINE')

    def test_argument_validation_ack_silence_and_link_fault(self):
        self.assertEqual(self.peer.exchange(self.frame(2,'PING')),b'')
        self.reply(1,'HELLO')
        bad=b'LOG,1,1001,2,START,1,35,3,200,200,6000,1,NOW'
        wire=b'@'+bad+b'*'+f'{crc16(bad):04X}'.encode()+b'\r\n'
        response=self.peer.exchange(wire)
        self.assertEqual(Frame.parse(response).payload[2],'BAD_ARG')
        self.assertEqual(self.peer.exchange(wire),response)
        self.assertEqual(self.peer.exchange(self.frame(3,'DACK',1,0,10)),b'')
        self.assertEqual(self.peer.exchange(self.frame(4,'EACK',1,11)),b'')
        self.assertEqual(self.reply(5,'PING').kind,'PONG')
        self.peer.tick(5000)
        self.assertEqual(self.reply(6,'PING',ms=5000).payload[1:8],('FAULT','0','-1','-1','-1','-1','LINK_LOSS'))
        self.peer.attached=True
        self.peer.drop_motor.clear()
        self.peer.warm(600)
        self.assertEqual(self.reply(7,'CLEAR_FAULT').kind,'ACK')
        self.assertEqual(self.reply(8,'PING').payload[1],'IDLE')
        self.peer=Peer(mask=0,fault=1)
        self.reply(1,'HELLO')
        self.assertEqual(self.reply(2,'CLEAR_FAULT').payload[2],'INTERNAL')

    def test_existing_host_state_machine_connects_and_keeps_scans_gated(self):
        peer=Peer(mask=253)
        host=Acquisition(peer,session=1001)
        host.connect(0)
        for i in range(10): host.step(i*.01)
        self.assertTrue(host.ready)
        self.assertEqual(host.device['channel_mask'],253)
        self.assertEqual(host.device['caps'],2)
        from logmeter.config import example_calibration,snapshot,ScanParameters
        config=snapshot(example_calibration(),ScanParameters(),120,25,'TEST','SIMULATION')
        with tempfile.TemporaryDirectory() as path:
            with self.assertRaisesRegex(ValueError,'八路在线且支持实际角度'):
                host.start(path,config)
            self.assertFalse(list(Path(path).iterdir()))
        host.close()

    def test_invalid_syntax_and_noise_cannot_refresh_heartbeat(self):
        self.reply(1,'HELLO')
        bodies=[b'LOG,2,1001,2,PING', b'LOG,1,01001,2,PING', b'LOG,1,1001,0,PING',
                b'LOG,1,1001,4294967296,PING', b'LOG,1,1001,2,PING,',
                b'LOG,1,1001,2,HELLO,WITH SPACE', b'LOG,1,1001,2,PING'+b',X'*30]
        for body in bodies:
            wire=b'@'+body+b'*'+f'{crc16(body):04X}'.encode()+b'\r\n'
            self.assertEqual(self.peer.exchange(wire,4000),b'')
        self.assertEqual(self.reply(1,'STOP',0,ms=4000).payload[2],'SEQ_CONFLICT')
        self.peer.tick(5000)
        self.assertEqual(self.reply(3,'PING',ms=5000).payload[7],'LINK_LOSS')
        self.peer=Peer()
        self.peer.exchange(self.frame(1,'HELLO')[:12])
        self.peer.call('log_v1_reset_stream')
        self.assertEqual(self.peer.exchange(self.frame(1,'HELLO')[12:]),b'')
        self.assertEqual(self.reply(1,'HELLO').kind,'HELLO_OK')




class MotorTests(unittest.TestCase):
    def setUp(self):
        self.peer=Peer(attached=True)
        self.peer.warm()

    frame=ProtocolTests.frame
    reply=ProtocolTests.reply

    def drive_until(self,kind,limit=10000):
        frames=[]
        for _ in range(limit//10):
            self.peer.tick(self.peer.now+10)
            data=self.peer.read()
            frames.extend(Frame.parse(w) for w in data.splitlines(keepends=True))
            if any(f.kind==kind for f in frames): return frames
        self.fail('Expected '+kind)

    def start(self,closure=1,repeats=1,speed=6000):
        self.reply(1,'HELLO')
        return self.reply(2,'START',1,36,repeats,33,0,speed,closure,'NOW')

    def run_host(self,points=36,repeats=1,closure=1,inject=None,timing=33,settle=0):
        from logmeter.config import example_calibration,snapshot,ScanParameters
        from logmeter.export import analyze_session
        host=Acquisition(self.peer,session=1001)
        clock=self.peer.now/1000
        with tempfile.TemporaryDirectory() as folder:
            try:
                host.connect(clock)
                for _ in range(20):
                    clock+=.02;host.step(clock)
                    if host.ready:break
                self.assertTrue(host.ready)
                self.assertEqual(host.device['caps'],3)
                calibration = (json.loads((args.host/'calibrations/REAL_TRIAL_实物可用通道重建.json').read_text(encoding='utf-8')) if args.partial else
                               json.loads((args.host/"calibrations/REAL_TRIAL_七路实物联调_CH1禁用.json").read_text(encoding="utf-8")) if args.seven else example_calibration())
                config=snapshot(calibration,ScanParameters(points=points,repeats=repeats,
                    timing_ms=timing,settle_ms=settle,closure=closure),120,25,'CORTEX_M3_EMULATION','SIMULATION')
                host.start(folder,config)
                for _ in range(30000):
                    clock+=.02;host.step(clock)
                    if inject:inject(host)
                    if not host.active:break
                self.assertFalse(host.active)
                meta=json.loads((host.store.path/'metadata.json').read_text(encoding='utf-8'))
                with (host.store.path/'raw.csv').open(encoding='utf-8-sig',newline='') as f:
                    rows=list(csv.DictReader(f))
                analysis,_=analyze_session(host.store.path)
                return rows,meta,analysis['summary']
            finally:host.close()

    def test_real_five_byte_options_and_payload_6b(self):
        self.peer.call('motor_available',self.peer.now);self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0),1)
        self.peer.options_high=2;self.peer.options=0x86;self.peer.warm()
        self.peer.call('motor_available',self.peer.now);self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0),1)
        self.peer.call('motor_speed_supported',6500);self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0),1)
        self.peer.options=0x6b;self.peer.warm()
        self.assertEqual(bytes(self.peer.uc.mem_read(SYMBOLS['pending'],1)),b'\x00')
        self.peer.call('motor_available',self.peer.now);self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0),0)
        self.peer.options_high=0;self.peer.options=6;self.peer.warm()
        self.peer.call('motor_available',self.peer.now);self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0),1)

    def test_read_only_startup_and_feedback_capability(self):
        self.assertTrue(all(command[1] in (0x1a,0x3a,0x35,0x36) for _,command in self.peer.motor_commands))
        f=self.reply(1,'HELLO')
        self.assertEqual(f.payload[-1],'3')
        self.peer.options=4  # Closed-loop X, not Emm.
        self.peer.warm()
        self.assertEqual(self.reply(2,'HELLO').payload[-1],'2')
        self.assertEqual(self.reply(3,'START',1,36,1,33,0,6000,1,'NOW').payload[2],'MOTOR_TIMEOUT')

    def test_complete_real_c_firmware_to_existing_host_and_geometry(self):
        rows,meta,summary=self.run_host()
        self.assertEqual(meta['status'],'COMPLETE')
        self.assertTrue(summary['result_valid'])
        self.assertEqual(len(rows),296)
        self.assertEqual(len({r['row'] for r in rows}),296)
        self.assertTrue(any(r['target_mdeg']!=r['actual_mdeg'] for r in rows))
        self.assertTrue(all(int(r['sensor_status'])==65535 for r in rows))
        self.assertEqual(int(rows[-1]['actual_mdeg']),360000)
        moves=[command for _,command in self.peer.motor_commands if command[1]==0xfd]
        self.assertEqual(moves[-1],bytes.fromhex('01 FD 01 00 06 64 00 00 0C 80 01 00 6B'))
        self.assertTrue(all(c[10:]==bytes.fromhex('01 00 6B') for c in moves))

    def test_default_1752_rows(self):
        rows,meta,summary=self.run_host(points=72,repeats=3,timing=200,settle=200)
        self.assertEqual(len(rows),1752)
        self.assertEqual(meta['status'],'COMPLETE')
        self.assertTrue(summary['result_valid'])

    def test_no_closure_still_moves_to_actual_360(self):
        rows,meta,summary=self.run_host(closure=0)
        self.assertEqual(len(rows),288)
        self.assertEqual(meta['status'],'COMPLETE')
        self.assertEqual(self.peer.last_pulses,3200)
        self.assertEqual([f for f in self.peer.output_history if f.kind=='END'][-1].payload[-1],'35')

    def test_data_stopwait_original_bytes_and_start_idempotence(self):
        self.peer.drop_once_pc.add('DACK')
        self.peer.drop_start_ack=True
        rows,meta,_=self.run_host()
        self.assertEqual(len(rows),296)
        self.assertEqual(meta['status'],'COMPLETE')
        first=[f for f in self.peer.output_history if f.kind=='DATA' and f.payload[1]=='0']
        self.assertGreaterEqual(len(first),2)
        self.assertEqual(first[0].wire,first[1].wire)
        self.assertEqual(sum(c[1]==0xf3 for _,c in self.peer.motor_commands),1)

    def test_stop_preempts_measurement_and_no_fake_rows(self):
        self.assertEqual(self.start().kind,'ACK')
        for _ in range(500):
            self.peer.tick(self.peer.now+10)
            self.peer.read()
            if self.peer.global_value('test_sensor_active'):break
        self.assertTrue(self.peer.global_value('test_sensor_active'))
        now=self.peer.now
        self.assertEqual(self.reply(3,'STOP',0).kind,'ACK')
        self.assertIn((now,bytes.fromhex('01 FE 98 00 6B')),self.peer.motor_commands)
        frames=self.drive_until('END')
        end=next(f for f in frames if f.kind=='END')
        self.assertEqual(end.payload[1:4],('STOPPED','0','296'))
        self.assertFalse(any(f.kind=='DATA' for f in frames))
        self.assertFalse(self.peer.global_value('test_sensor_active'))

    def test_stop_preempts_unacked_data_and_foreign_hello_busy(self):
        self.assertEqual(self.start().kind,'ACK')
        frames=self.drive_until('DATA')
        first=next(f for f in frames if f.kind=='DATA')
        foreign=self.reply(1,'HELLO',session=777)
        self.assertEqual((foreign.session,foreign.payload[2]),(777,'BUSY'))
        self.assertEqual(self.reply(3,'STOP',0).kind,'ACK')
        ending=self.drive_until('END')
        end=next(f for f in ending if f.kind=='END')
        self.assertEqual(end.payload[1:3],('STOPPED','0'))
        self.assertFalse(any(f.kind=='DATA' for f in ending))
        self.assertEqual(self.peer.exchange(self.frame(4,'EACK',1,end.seq)),b'')
        self.assertEqual(self.reply(5,'PING').payload[1],'IDLE')
        self.assertEqual(self.reply(6,'START',1,36,1,33,0,6000,1,'NOW').payload[2],'BUSY')

    def test_data_retry_exhaustion_end_retry_and_eack_identity(self):
        self.start()
        first=self.drive_until('DATA')
        data=next(f for f in first if f.kind=='DATA')
        frames=self.drive_until('END',limit=5000)
        repeats=[f for f in frames if f.kind=='DATA']
        self.assertEqual(len(repeats),3)
        self.assertTrue(all(f.wire==data.wire for f in repeats))
        end=next(f for f in frames if f.kind=='END')
        self.assertEqual(end.payload[1],'FAULT')
        self.assertEqual(end.payload[5],'LINK_LOSS')
        self.peer.exchange(self.frame(3,'EACK',1,end.seq+1))
        self.peer.tick(self.peer.now+1000)
        self.assertIn(end.wire,self.peer.read())
        self.peer.exchange(self.frame(4,'EACK',1,end.seq))
        self.assertEqual(self.reply(5,'PING').payload[1],'FAULT')

    def test_sensor_five_consecutive_failures(self):
        self.peer.set_global('test_fault_channel',0)
        self.peer.set_global('test_quality',2)
        rows,meta,summary=self.run_host(repeats=5)
        self.assertEqual(len(rows),5)
        self.assertEqual(meta['status'],'FAULT')
        self.assertFalse(summary['result_valid'])
        self.assertEqual([f for f in self.peer.output_history if f.kind=='END'][-1].payload[5],'SENSOR_OFFLINE')

    def test_feedback_loss_and_stall_never_complete(self):
        for mode in ('loss','stall','reboot'):
            self.peer=Peer(attached=True);self.peer.warm()
            fired=[]
            def inject(host):
                if len(host.records)>=5 and not fired:
                    fired.append(True)
                    if mode=='loss':self.peer.drop_motor.add(0x36)
                    elif mode=='stall':self.peer.flags|=12
                    else:self.peer.flags=3;self.peer.motor_position=0
            rows,meta,summary=self.run_host(inject=inject)
            self.assertEqual(meta['status'],'FAULT')
            self.assertFalse(summary['result_valid'])
            reason=[f for f in self.peer.output_history if f.kind=='END'][-1].payload[5]
            self.assertEqual(reason,'MOTOR_TIMEOUT' if mode in ('loss','reboot') else 'MOTOR_FAULT')
            enables=sum(c[1]==0xf3 for _,c in self.peer.motor_commands)
            self.peer.drop_motor.clear()
            self.peer.flags&=~12
            self.peer.warm(600)
            self.peer.read()  # Drain the asynchronous PONG queued after the host received END.
            self.assertEqual(self.reply(100000,'CLEAR_FAULT').kind,'ACK')
            self.peer.warm(100)
            self.assertEqual(self.reply(100001,'PING').payload[1],'IDLE')
            self.assertEqual(sum(c[1]==0xf3 for _,c in self.peer.motor_commands),enables)


    def test_stop_while_motor_is_moving(self):
        self.peer.auto_move=False
        self.assertEqual(self.start().kind,'ACK')
        for _ in range(300):
            self.peer.tick(self.peer.now+10);self.peer.read()
            if any(c[1]==0xfd for _,c in self.peer.motor_commands):break
        self.assertEqual(self.peer.velocity,1)
        now=self.peer.now
        self.assertEqual(self.reply(3,'STOP',0).kind,'ACK')
        self.assertIn((now,bytes.fromhex('01 FE 98 00 6B')),self.peer.motor_commands)
        end=next(f for f in self.drive_until('END') if f.kind=='END')
        self.assertEqual(end.payload[1:3],('STOPPED','0'))

    def test_five_second_heartbeat_loss_requests_stop(self):
        self.peer.auto_move=False
        start=self.peer.now
        self.assertEqual(self.start().kind,'ACK')
        end=next(f for f in self.drive_until('END',limit=9000) if f.kind=='END')
        self.assertEqual(end.payload[1],'FAULT')
        self.assertEqual(end.payload[5],'LINK_LOSS')
        stops=[t for t,c in self.peer.motor_commands if c==bytes.fromhex('01 FE 98 00 6B')]
        self.assertTrue(any(5000<=t-start<=5010 for t in stops))

    def test_speed_resolution_and_binary_6b_inside_position(self):
        self.reply(1,'HELLO')
        self.assertEqual(self.reply(2,'START',1,36,1,33,0,6500,1,'NOW').payload[2],'UNSUPPORTED')
        self.peer.motor_position=-0x16b
        self.peer.warm()
        self.peer.call('motor_actual_mdeg')
        self.assertEqual(self.peer.uc.reg_read(UC_ARM_REG_R0),0x16b*360000//65536)
        self.peer.motor_position=0;self.peer.options=0x86;self.peer.warm()
        self.assertEqual(self.reply(3,'START',1,36,1,33,0,6500,1,'NOW').kind,'ACK')



class ButtonTests(unittest.TestCase):
    setUp = MotorTests.setUp
    frame = ProtocolTests.frame
    reply = ProtocolTests.reply
    drive_until = MotorTests.drive_until
    run_host = MotorTests.run_host

    def keys(self, mask, duration=30):
        self.peer.set_global('test_buttons', mask)
        self.peer.tick(self.peer.now+1)
        for _ in range(duration//5):
            self.peer.tick(self.peer.now+5)

    def arm(self):
        self.assertEqual(self.reply(1,'HELLO').payload[-1], '3')
        self.assertEqual(self.reply(2,'START',1,36,2,33,0,6000,1,'BUTTON').kind, 'ACK')
        self.assertEqual(self.reply(3,'PING').payload[1], 'ARMED')

    def test_armed_bounce_start_and_local_stop_waiting_dack(self):
        self.arm()
        self.assertTrue(all(c[1] in (0x1a,0x3a,0x35,0x36) for _,c in self.peer.motor_commands))
        self.keys(1,10)
        self.keys(0,30)
        self.assertEqual(self.reply(4,'PING').payload[1], 'ARMED')
        self.keys(1)
        frames=self.drive_until('DATA')
        data=next(f for f in frames if f.kind=='DATA')
        self.assertEqual(data.payload[4], '0')
        self.keys(2)
        wire=self.peer.read()
        frames=[Frame.parse(w) for w in wire.splitlines(keepends=True)]
        if not any(f.kind=='END' for f in frames): frames+=self.drive_until('END')
        end=next(f for f in frames if f.kind=='END')
        self.assertEqual(end.payload[1:4],('STOPPED','0','592'))
        self.assertEqual(end.payload[5], 'LOCAL_STOP')
        self.assertTrue(any(c[1]==0xfe for _,c in self.peer.motor_commands))

    def test_held_start_requires_release_and_simultaneous_stop_wins(self):
        self.reply(1,'HELLO')
        self.keys(1)
        self.assertEqual(self.reply(2,'START',1,36,2,33,0,6000,1,'BUTTON').kind,'ACK')
        self.peer.warm(100)
        self.assertEqual(self.reply(3,'PING').payload[1], 'ARMED')
        self.keys(0)
        self.keys(3)
        frames=[Frame.parse(w) for w in self.peer.read().splitlines(keepends=True)]
        if not any(f.kind=='END' for f in frames): frames+=self.drive_until('END')
        end=next(f for f in frames if f.kind=='END')
        self.assertEqual(end.payload[1], 'STOPPED')
        self.assertEqual(end.payload[5:], ('LOCAL_STOP','-1'))
        self.assertEqual(end.payload[4], '0')
        self.assertFalse(any(c[1] in (0xfd,0xf3,0x0a) for _,c in self.peer.motor_commands))
        self.peer.exchange(self.frame(4,'EACK',1,end.seq))
        self.assertEqual(self.reply(5,'START',2,36,2,33,0,6000,1,'NOW').payload[3], 'LOCAL_STOP_HELD')

    def test_r2_production_firmware_end_to_end(self):
        rows,meta,summary=self.run_host(repeats=2)
        self.assertEqual(meta['status'],'COMPLETE')
        self.assertEqual(len(rows),592)
        self.assertEqual({int(r['rep']) for r in rows},{0,1})
        self.assertEqual(len({r['row'] for r in rows}),592)
        self.assertTrue(summary['transfer_complete'])


class SevenRealTrialTests(MotorTests):
    def test_real_seven_end_to_end_and_required_sensor_fault(self):
        from logmeter.config import snapshot, ScanParameters, REAL_TRIAL_FIRMWARE
        from logmeter.export import analyze_session
        from logmeter.storage import read_session
        cal=json.loads((args.host/'calibrations/REAL_TRIAL_七路实物联调_CH1禁用.json').read_text(encoding='utf-8'))
        for fault_channel in (None,2):
            self.peer=Peer(mask=253,attached=True);self.peer.warm()
            if fault_channel is not None:
                self.peer.set_global('test_fault_channel',fault_channel)
                self.peer.set_global('test_quality',3)
            with tempfile.TemporaryDirectory() as folder:
                host=Acquisition(self.peer,session=1001);clock=self.peer.now/1000
                try:
                    host.connect(clock)
                    for _ in range(100):
                        clock+=.01;host.step(clock)
                        if host.ready:break
                    self.assertEqual(host.device['firmware'],'1.1.3-7CH-TRIAL')
                    self.assertEqual(host.device['channel_mask'],253)
                    host.start(folder,snapshot(cal,ScanParameters(points=36,repeats=1,timing_ms=33,settle_ms=0),120,25,'REAL7_EMULATED_NOT_HARDWARE','REAL'))
                    for _ in range(30000):
                        clock+=.02;host.step(clock)
                        if not host.active:break
                    self.assertFalse(host.active)
                    m,rows=read_session(host.store.path);result,_=analyze_session(host.store.path)
                    summary=result['summary']
                    self.assertEqual(m['mode'],'REAL')
                    self.assertFalse(summary['result_valid']);self.assertIsNone(summary['d_eq_mm'])
                    self.assertTrue(all(r['d_raw_mm']==-1 and r['quality']==3 for r in rows if r['ch']==1))
                    if fault_channel is None:
                        self.assertEqual(m['status'],'COMPLETE');self.assertEqual(len(rows),296)
                        self.assertTrue(summary['trial_flow_passed'])
                        self.assertEqual({p['ch'] for p in result['points']},{0,2,3,4,5,6,7})
                        self.assertEqual(self.peer.global_value('test_sensor_count'),259)
                        self.assertTrue(any(f.kind=='EACK' for f in self.peer.input_history))
                        again,_=analyze_session(host.store.path,history=True);self.assertEqual(result,again)
                    else:
                        self.assertEqual(m['status'],'FAULT');self.assertFalse(summary['trial_flow_passed'])
                finally:host.close()

    def test_other_missing_sensor_blocks_start(self):
        self.peer=Peer(mask=249,attached=True);self.peer.warm();self.reply(1,'HELLO')
        self.assertEqual(self.reply(2,'START',1,36,1,33,0,6000,1,'NOW').payload[2],'SENSOR_OFFLINE')


class PartialTrialTests(MotorTests):
    def test_available_channel_counts_and_runtime_failure(self):
        from logmeter.config import snapshot, ScanParameters, PARTIAL_TRIAL_FIRMWARE
        from logmeter.export import analyze_session
        from logmeter.storage import read_session
        cal=json.loads((args.host/'calibrations/REAL_TRIAL_实物可用通道重建.json').read_text(encoding='utf-8'))
        for mask,fail in ((249,None),(5,None),(1,None),(0,None),(249,2)):
            self.peer=Peer(mask=mask,attached=True);self.peer.warm()
            if fail is not None:
                self.peer.set_global('test_fault_channel',fail);self.peer.set_global('test_quality',3)
            with tempfile.TemporaryDirectory() as folder:
                host=Acquisition(self.peer,session=1001);clock=self.peer.now/1000
                try:
                    host.connect(clock)
                    for _ in range(100):
                        clock+=.01;host.step(clock)
                        if host.ready:break
                    self.assertEqual(host.device['firmware'],'1.1.3-PARTIAL')
                    self.assertEqual(host.device['channel_mask'],mask)
                    host.start(folder,snapshot(cal,ScanParameters(points=36,repeats=1,timing_ms=33,settle_ms=0),120,25,'PARTIAL_CPU_NOT_HARDWARE','REAL'))
                    for _ in range(30000):
                        clock+=.02;host.step(clock)
                        if not host.active:break
                    m,rows=read_session(host.store.path);result,_=analyze_session(host.store.path);summary=result['summary']
                    self.assertEqual(m['status'],'COMPLETE');self.assertEqual(len(rows),296)
                    expected={ch for ch in range(8) if mask & (1<<ch)} - ({fail} if fail is not None else set())
                    self.assertEqual(set(summary['available_channels']),expected)
                    self.assertEqual(len(result['points']),36*len(expected))
                    self.assertFalse(summary['result_valid'])
                    self.assertEqual(summary['trial_reconstruction_available'],bool(expected))
                    self.assertTrue(any(f.kind=='EACK' for f in self.peer.input_history))
                    if len(expected)<2:self.assertIsNone(summary['trial_d_eq_mm'])
                    if fail is not None:
                        self.assertEqual(sum(r['ch']==fail and r['quality']==3 for r in rows),37)
                finally:host.close()

if __name__=='__main__':
    IMAGE,SYMBOLS=build()
    if args.partial:
        suite=unittest.TestSuite([PartialTrialTests("test_available_channel_counts_and_runtime_failure"), PartialTrialTests("test_stop_preempts_measurement_and_no_fake_rows")])
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ButtonTests))
        result=unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)
    del PartialTrialTests
    if args.seven:
        suite=unittest.TestSuite(SevenRealTrialTests(name) for name in ('test_real_seven_end_to_end_and_required_sensor_fault','test_other_missing_sensor_blocks_start','test_data_stopwait_original_bytes_and_start_idempotence','test_stop_preempts_measurement_and_no_fake_rows','test_no_closure_still_moves_to_actual_360'))
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ButtonTests))
        result=unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)
    del SevenRealTrialTests
    unittest.main(argv=[sys.argv[0],*rest],verbosity=2)

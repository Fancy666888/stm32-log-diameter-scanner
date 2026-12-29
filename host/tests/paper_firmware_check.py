"""Optional integration check against unchanged production STM32 C, no serial hardware.

Requires the existing STM32 test toolchain/Unicorn environment. Run from 上位机:
    .venv/Scripts/python tests/paper_firmware_check.py
"""
import argparse
import importlib.util
import json
from pathlib import Path
import sys

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
parser = argparse.ArgumentParser()
parser.add_argument('--firmware', type=Path, default=APP.parents[2]/'STM32F103_VL53L0X_8CH_Test'/'STM32F103_VL53L0X_8CH_Test')
args = parser.parse_args()
sys.argv = ['firmware-check', '--host', str(APP), '--partial']
spec = importlib.util.spec_from_file_location('fw_check', args.firmware/'tests/test_log_v1.py')
fw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fw)
fw.IMAGE, fw.SYMBOLS = fw.build()
from logmeter.paper_log import LogPaperSession

reports = []
for case in ('six_channels', 'lost_dack_and_start_ack', 'cancel', 'missing_end', 'no_motor_feedback'):
    peer = fw.Peer(mask=0xBD, attached=case != 'no_motor_feedback')
    peer.warm()
    if case == 'lost_dack_and_start_ack':
        peer.drop_once_pc = {'DACK'}
        peer.drop_start_ack = True
    clock = [peer.now/1000]

    def send(wire):
        peer.write(wire, clock[0])

    pc = LogPaperSession(10, send, lambda session: None)
    pc.begin(clock[0])
    for ms in range(peer.now, 60000, 10):
        clock[0] = ms/1000
        pc.tick(clock[0], case == 'cancel' and len(pc.rows) >= 4)
        raw = peer.read(clock[0])
        if case == 'missing_end':
            raw = b''.join(line for line in raw.splitlines(keepends=True) if fw.Frame.parse(line).kind != 'END')
        pc.feed(raw, clock[0])
        if pc.done:
            break
    moves = [int.from_bytes(c[6:10], 'big') for _, c in peer.motor_commands if c[1] == 0xfd]
    assert pc.done
    assert all(pulses == 0 for pulses in moves), moves
    assert all(f.kind != 'DATA' or int(f.payload[2]) == 0 for f in peer.output_history)
    assert all(f.kind != 'DACK' or int(f.payload[1]) < 39 for f in peer.input_history)
    if case in ('six_channels', 'lost_dack_and_start_ack'):
        assert not pc.error, pc.error
        assert list(map(len, pc.samples)) == [10,0,10,10,10,10,0,10]
        assert len(pc.ends) == 2 and all(e['payload'][1] == 'STOPPED' for e in pc.ends)
    elif case == 'cancel':
        assert pc.cancelled and len(pc.ends) == 1
    else:
        assert pc.error
    if case == 'no_motor_feedback':
        assert not any(f.kind == 'START' for f in peer.input_history)
    reports.append(dict(case=case, passed=True, counts=list(map(len, pc.samples)),
                        motor_pulses=moves, error=pc.error, physical_test=False))

print(json.dumps(reports, ensure_ascii=False, indent=2))

"""Validate Intel HEX checksum, C8 flash bounds, initial stack and RX IRQ vector."""
import hashlib
import json
from pathlib import Path
import struct
import sys

path = Path(sys.argv[1])
memory = {}
base = 0
eof = False
for line in path.read_text(encoding='ascii').splitlines():
    assert line.startswith(':') and not eof, 'Invalid HEX record/record after EOF'
    row = bytes.fromhex(line[1:])
    assert len(row) == row[0] + 5 and sum(row) % 256 == 0, 'HEX checksum/length'
    offset, kind, data = int.from_bytes(row[1:3], 'big'), row[3], row[4:-1]
    if kind == 0:
        for i, byte in enumerate(data):
            address = base + offset + i
            assert 0x08000000 <= address < 0x08010000, 'Outside 64KB flash'
            assert address not in memory or memory[address] == byte, 'Conflicting overlap'
            memory[address] = byte
    elif kind == 1:
        assert not data
        eof = True
    elif kind in (2, 4):
        assert len(data) == 2
        base = int.from_bytes(data, 'big') << (4 if kind == 2 else 16)
    else:
        assert kind in (3, 5), 'Unexpected record'
assert eof and memory
def word(offset):
    return struct.unpack('<I', bytes(memory[0x08000000+offset+i] for i in range(4)))[0]
sp, reset, rx_irq, motor_irq = word(0), word(4), word((16+37)*4), word((16+39)*4)
assert motor_irq not in (rx_irq, word((16+38)*4)), 'IRQ39 must have a dedicated USART3 handler'
assert 0x20000000 < sp <= 0x20005000 and sp % 8 == 0, 'Invalid stack'
for address in (reset, rx_irq, motor_irq):
    assert address & 1 and (address & ~1) in memory, 'Invalid Thumb vector'
print(json.dumps(dict(path=str(path.resolve()), flash_bytes=len(memory),
                      initial_sp=hex(sp), reset_vector=hex(reset), usart1_irq_vector=hex(rx_irq), usart3_irq_vector=hex(motor_irq),
                      sha256=hashlib.sha256(path.read_bytes()).hexdigest()), indent=2))

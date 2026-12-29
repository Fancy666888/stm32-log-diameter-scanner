class TransportError(OSError):
    pass


class SerialTransport:
    def __init__(self, port, baudrate=115200):
        import serial
        self.serial = serial.Serial(port=None, baudrate=baudrate, bytesize=8,
                                    parity="N", stopbits=1, timeout=.1,
                                    write_timeout=.5, xonxoff=False, rtscts=False, dsrdtr=False)
        self.serial.dtr = False
        self.serial.rts = False
        self.serial.port = port
        self.serial.open()

    def read(self, now=None):
        try:
            return self.serial.read(min(max(1, self.serial.in_waiting), 4096))
        except OSError as exc:
            raise TransportError(str(exc)) from exc

    def write(self, wire, now=None):
        try:
            if self.serial.write(wire) != len(wire):
                raise TransportError("串口未完整写入")
        except OSError as exc:
            raise TransportError(str(exc)) from exc

    def close(self):
        self.serial.close()

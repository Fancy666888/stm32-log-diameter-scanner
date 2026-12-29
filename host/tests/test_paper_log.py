"""Paper calibration must stop at the first-angle ACK barrier, including retries."""
import json
from pathlib import Path
import tempfile
import time
import unittest

from PySide6.QtWidgets import QApplication
from logmeter.calibration_capture import PaperCapture
from logmeter.calibration_wizard import CalibrationWizard
from logmeter.paper_log import LogPaperSession
from logmeter.protocol import Frame, encode
from logmeter.simulator import DeviceSimulator


class PaperPeer(DeviceSimulator):
    """Use existing stop-and-wait peer; announce the firmware profile being tested."""
    def __init__(self, **kwargs):
        super().__init__(speed=.00001, **kwargs)
        self.firmware = '1.1.2-PARTIAL'
        self.caps = 1
        self.writes = []
        self.serial = self

    def frame(self, kind, *payload):
        if kind == 'HELLO_OK':
            payload = (payload[0], 'LOG_F103_8CH', self.firmware, 255, 144, 5, self.caps)
        return super().frame(kind, *payload)

    def write(self, wire, now=None):
        self.writes.append(Frame.parse(wire))
        self.receive(wire, time.monotonic() if now is None else now)

    def read(self, now=None):
        self.tick(time.monotonic() if now is None else now)
        data = bytes(self.out)
        self.out.clear()
        return data

    def close(self):
        self.connected = False

    def reset_input_buffer(self):
        self.out.clear()


class PaperLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def run_session(self, peer=None, target=10, cancel_at=None, mutate=None):
        peer = peer or PaperPeer()
        saved = []
        clock = [0.]

        def persist(session):
            saved.append((sum(map(len, session.samples)), len(session.ends)))

        session = LogPaperSession(target, lambda w: peer.write(w, clock[0]), persist)
        session.begin(0.)
        for step in range(10000):
            clock[0] = step*.01
            session.tick(clock[0], cancel_at is not None and len(session.rows) >= cancel_at)
            chunk = peer.read(clock[0])
            if mutate:
                chunk = mutate(chunk)
            session.feed(chunk, clock[0])
            if session.done:
                break
        self.assertTrue(session.done, session.phase)
        return session, peer, saved

    def test_multiple_batches_stop_before_last_dack_and_keep_terminal(self):
        session, peer, saved = self.run_session()
        self.assertIsNone(session.error)
        self.assertEqual(list(map(len, session.samples)), [10]*8)
        self.assertEqual(len(session.ends), 2)
        self.assertTrue(all(e['payload'][1] == 'STOPPED' for e in session.ends))
        self.assertTrue(all(int(e['payload'][6]) == 0 for e in session.ends))
        self.assertTrue(all(f.kind != 'DACK' or int(f.payload[1]) < 39 for f in peer.writes))
        self.assertEqual(sum(f.kind == 'STOP' for f in peer.writes), 2)
        self.assertTrue(all(int(f.payload[3]) == 200 for f in peer.writes if f.kind == 'START'))
        self.assertEqual(saved[-1], (80, 2))

    def test_retries_and_corrupt_duplicate_data_do_not_count_twice(self):
        for fault in ('drop_data', 'drop_dack', 'duplicate', 'crc', 'drop_start_ack', 'duplicate_end'):
            with self.subTest(fault=fault):
                session, peer, _ = self.run_session(PaperPeer(fault=fault), target=3)
                self.assertIsNone(session.error)
                self.assertEqual(list(map(len, session.samples)), [3]*8)
                self.assertTrue(all(f.kind != 'DACK' or int(f.payload[1]) < 23 for f in peer.writes))

    def test_cancel_and_missing_end_never_complete_a_position(self):
        session, peer, _ = self.run_session(cancel_at=4)
        self.assertTrue(session.cancelled)
        self.assertTrue(any(f.kind == 'STOP' for f in peer.writes))
        self.assertFalse(session.complete)
        session, _, _ = self.run_session(PaperPeer(fault='drop_end'), target=3)
        self.assertIsNotNone(session.error)

    def test_unknown_firmware_and_no_motor_feedback_never_start(self):
        for field, value in (('firmware', 'UNKNOWN'), ('caps', 0)):
            peer = PaperPeer()
            setattr(peer, field, value)
            session, peer, _ = self.run_session(peer)
            self.assertIsNotNone(session.error)
            self.assertFalse(any(f.kind == 'START' for f in peer.writes))

    def test_wrong_angle_stops_without_acknowledging_that_row(self):
        def mutate(chunk):
            changed = []
            for line in chunk.splitlines(keepends=True):
                f = Frame.parse(line)
                if f.kind == 'DATA':
                    p = list(f.payload)
                    p[7] = '10000'
                    line = encode(f.session, f.seq, f.kind, *p)
                changed.append(line)
            return b''.join(changed)
        session, peer, _ = self.run_session(mutate=mutate)
        self.assertIsNotNone(session.error)
        self.assertFalse(any(f.kind == 'DACK' for f in peer.writes))

    def test_worker_releases_port_and_saves_real_protocol_provenance(self):
        peer = PaperPeer()
        with tempfile.TemporaryDirectory() as folder:
            worker = PaperCapture('COM_TEST', 115200, 237, 3, folder,
                                  transport_factory=lambda *a, **k: peer, settle=0)
            received, errors = [], []
            worker.completed.connect(received.append)
            worker.failed.connect(errors.append)
            worker.run()
            self.assertFalse(errors, errors)
            self.assertEqual(len(received), 1)
            record = received[0]
            self.assertEqual(record['source_mode'], 'REAL')
            self.assertEqual(record['capture_protocol'], 'LOG_V1_FIRST_ANGLE_STOP')
            self.assertTrue(record['commands_sent'])
            self.assertFalse(peer.connected)
            path = Path(record['capture_path'])
            self.assertTrue((path/'serial_capture.bin').stat().st_size)
            saved = json.loads((path/'capture.json').read_text(encoding='utf-8'))
            self.assertEqual(saved['samples_mm'], record['samples_mm'])
            log = [json.loads(s) for s in (path/'wire.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertTrue(any('EACK' in row['wire'] for row in log))

    def test_wizard_defaults_current_firmware_and_switches_legacy_baud(self):
        w = CalibrationWizard(120, 25)
        self.assertEqual(w.firmware.currentData(), 'LOG_V1')
        self.assertEqual(w.baud.currentText(), '115200')
        w.firmware.setCurrentIndex(1)
        self.assertEqual(w.baud.currentText(), '9600')
        w.close()


if __name__ == '__main__':
    unittest.main()

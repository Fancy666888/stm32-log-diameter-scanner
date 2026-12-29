import copy
import json
from pathlib import Path
import tempfile
import unittest
from logmeter.acquisition import Acquisition
from logmeter.config import APP_ROOT, OFFSET_DEFINITION, example_calibration
from logmeter.export import analyze_session
from logmeter.protocol import Frame, encode, crc16
from logmeter.simulator import DeviceSimulator, SimTransport
from logmeter.storage import SessionStore, read_session
from tests.test_system import Harness, config


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        root = APP_ROOT/"tests"/".tmp"
        root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.h = []

    def tearDown(self):
        for h in self.h:
            h.close()
        self.tmp.cleanup()

    def harness(self, **kwargs):
        h = Harness(self.tmp.name, **kwargs)
        self.h.append(h)
        return h

    def test_dack_flush_and_eack_durable_terminal_order(self):
        h = self.harness()
        original = h.transport.write
        observed = []
        def write(wire, now=None):
            f = Frame.parse(wire)
            if f.kind == "DACK":
                m, records = read_session(h.host.store.path)
                self.assertIn(int(f.payload[1]), [r["row"] for r in records])
                self.assertNotEqual(m["status"], "COMPLETE")
            elif f.kind == "EACK":
                m, records = read_session(h.host.store.path)
                self.assertEqual(m["status"], "COMPLETE")
                self.assertTrue(m["transfer_complete"])
                self.assertFalse((h.host.store.path/"summary.json").exists())
                observed.append(f)
            original(wire, now)
        h.transport.write = write
        h.finish()
        self.assertTrue(observed)

    def test_end_metadata_failure_no_eack(self):
        class FailEnd(SessionStore):
            def finish(self, status, **details):
                if status == "COMPLETE":
                    raise OSError("终结元数据无法替换")
                super().finish(status, **details)
        h = self.harness(store=FailEnd)
        m, raw = h.finish()
        self.assertEqual(m["status"], "STORAGE_ERROR")
        self.assertEqual(len(raw), 296)
        self.assertFalse(any(f.kind == "EACK" for f in h.transport.device.received))

    def test_incomplete_complete_end_not_promoted(self):
        h = self.harness()
        h.until(lambda: len(h.host.records) == 5)
        # Locally valid COMPLETE frame but its expected set contradicts START.
        h.host.receive(Frame.parse(encode(h.host.session, 10000, "END", 1, "COMPLETE", 5, 5, 1000, "NONE", 36)))
        m, raw = read_session(h.host.store.path)
        self.assertEqual(m["status"], "TRANSFER_INCOMPLETE")
        self.assertFalse(m["transfer_complete"])
        self.assertTrue(any(f.kind == "EACK" for f in h.transport.device.received))

    def test_sequence_conflict_stops(self):
        h = self.harness()
        h.until(lambda: len(h.host.records) > 1)
        data = next(v for v in h.host.seen_seq.items() if v[1][0] == "DATA")
        seq, (_, payload) = data
        changed = list(payload)
        changed[8] = "49"
        h.host.receive(Frame.parse(encode(h.host.session, seq, "DATA", *changed)))
        m, raw = h.finish()
        self.assertIn("seq重复", m["protocol_error"])
        self.assertFalse(m["transfer_complete"])

    def test_multiple_scans_unique_directories_and_scan_ids(self):
        h = self.harness()
        h.finish()
        first = h.host.store.path
        h.until(lambda: h.host.ready)
        h.host.start(self.tmp.name, config())
        second_meta, second_raw = h.finish()
        self.assertEqual(second_meta["scan_id"], 2)
        self.assertNotEqual(first, h.host.store.path)
        self.assertEqual(len(second_raw), 296)

    def test_alternative_calibration_separate_analysis_and_reopen(self):
        h = self.harness()
        h.finish()
        original_path = h.host.store.path
        original_metadata = (original_path/"metadata.json").read_bytes()
        original_raw = (original_path/"raw.csv").read_bytes()
        cal = example_calibration()
        cal["channels"][0]["offset_mm"] = 1
        result, folder = analyze_session(original_path, cal)
        self.assertTrue(folder.name.startswith("analysis_"))
        self.assertEqual((original_path/"metadata.json").read_bytes(), original_metadata)
        self.assertEqual((original_path/"raw.csv").read_bytes(), original_raw)
        again, _ = analyze_session(folder, history=True)
        self.assertEqual(result, again)

    def test_eccentric_and_bark_simulators_full_byte_path(self):
        for shape in ("eccentric", "bark"):
            h = self.harness(shape=shape)
            h.finish()
            result, _ = analyze_session(h.host.store.path)
            self.assertTrue(result["summary"]["result_valid"])
            if shape == "eccentric":
                s = result["summary"]["sections"][0]
                self.assertAlmostEqual(s["cx_mm"], 3, delta=.15)
                self.assertAlmostEqual(s["d_fit_mm"], 40, delta=.3)

    def test_no_closure_still_requires_end(self):
        h = self.harness(conf=config(36,1,0))
        m, raw = h.finish()
        self.assertEqual(len(raw), 288)
        self.assertEqual(m["end"]["last_k"], "35")
        result, _ = analyze_session(h.host.store.path)
        self.assertTrue(result["summary"]["result_valid"])

    def test_runtime_crc_injection_after_initial_rows(self):
        h = self.harness()
        h.until(lambda: len(h.host.records) > 20)
        dev = h.transport.device
        dev.fault = "crc"
        dev.injection_row = dev.row
        h.finish()
        self.assertEqual(h.host.decoder.error_count, 1)


class PeerTests(unittest.TestCase):
    def test_bad_arguments_reply_only_after_crc_validation(self):
        dev = DeviceSimulator()
        dev.receive(encode(1,1,"HELLO"),0)
        dev.out.clear()
        body = b"LOG,1,1,2,START,1,37,1,200,200,6000,1,NOW"
        bad = b"@"+body+f"*{crc16(body):04X}\r\n".encode()
        dev.receive(bad, .1)
        error = Frame.parse(bytes(dev.out))
        self.assertEqual(error.payload[2], "BAD_ARG")
        self.assertIsNone(dev.active)
        dev.out.clear()
        dev.receive(bad.replace(b",37,",b",38,"),.2)
        self.assertFalse(dev.out)

    def test_control_cache_and_data_retry_exhaustion(self):
        dev = DeviceSimulator(speed=0)
        hello = encode(1001,1,"HELLO")
        dev.receive(hello,0)
        original = bytes(dev.out)
        dev.out.clear()
        dev.receive(hello,.1)
        self.assertEqual(bytes(dev.out), original)
        dev.out.clear()
        start = encode(1001,2,"START",1,36,1,200,200,6000,1,"NOW")
        dev.receive(start,.2)
        dev.receive(start,.3)
        self.assertEqual(dev.start_count,1)
        dev.out.clear()
        dev.tick(.4)
        data = bytes(dev.out)
        dev.out.clear()
        for t in (1.,1.6,2.2):
            dev.tick(t)
            self.assertEqual(bytes(dev.out), data)
            dev.out.clear()
        dev.tick(2.8)
        end = Frame.parse(bytes(dev.out))
        self.assertEqual(end.kind,"END")
        self.assertEqual(end.payload[1],"FAULT")
        self.assertEqual(end.payload[5],"LINK_LOSS")
        self.assertEqual(end.payload[2],"0")

    def test_stop_while_waiting_ack_and_clear_fault(self):
        dev = DeviceSimulator(speed=0)
        dev.receive(encode(1,1,"HELLO"),0)
        dev.out.clear()
        dev.receive(encode(1,2,"START",1,36,1,200,200,6000,1,"NOW"),0)
        dev.tick(.1)
        dev.out.clear()
        dev.receive(encode(1,3,"STOP",0),.11)
        frames = []
        from logmeter.protocol import StreamDecoder
        frames = StreamDecoder().feed(bytes(dev.out))
        self.assertEqual([f.kind for f in frames], ["ACK","END"])
        self.assertIsNone(dev.pending)
        self.assertEqual(frames[1].payload[1],"STOPPED")
        dev.receive(encode(1,4,"EACK",1,frames[1].seq),.12)
        self.assertEqual(dev.state,"IDLE")
        dev.state = "FAULT"
        dev.receive(encode(1,5,"CLEAR_FAULT"),.13)
        self.assertEqual(dev.state,"IDLE")


if __name__ == "__main__":
    unittest.main(verbosity=2)

import copy
import csv
import json
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np
from logmeter.acquisition import Acquisition
from logmeter.config import EXAMPLES, OFFSET_DEFINITION, ScanParameters, example_calibration, snapshot, validate_calibration
from logmeter.export import analyze_session
from logmeter.geometry import area_polygon, circle_fit, reconstruct, self_intersects
from logmeter.protocol import Frame, StreamDecoder, crc16, encode
from logmeter.replay import TranscriptTransport
from logmeter.simulator import SimTransport, radial
from logmeter.storage import SessionStore, read_session


def config(points=36, repeats=1, closure=1, trigger="NOW"):
    return snapshot(example_calibration(), ScanParameters(points=points, repeats=repeats, closure=closure, trigger=trigger), 120, 25, "测试/中文..编号", "SIMULATION")


class Harness:
    def __init__(self, root, fault="none", shape="cylinder", conf=None, store=SessionStore):
        self.root = root
        self.events = []
        self.transport = SimTransport(fault=fault, shape=shape, speed=0)
        self.host = Acquisition(self.transport, lambda name, value: self.events.append((name, value)), session=1001, store_factory=store)
        self.t = 0.
        self.host.connect(self.t)
        self.until(lambda: self.host.ready)
        self.host.start(root, conf or config())

    def step(self, dt=.01):
        self.t += dt
        self.host.step(self.t)

    def until(self, pred, limit=15000):
        for _ in range(limit):
            if pred():
                return
            self.step()
        raise AssertionError("state timeout: " + self.host.state)

    def finish(self):
        self.until(lambda: not self.host.active)
        return read_session(self.host.store.path)

    def close(self):
        self.host.close()


class ProtocolTests(unittest.TestCase):
    def test_reference_vectors_and_entire_transcript(self):
        vectors = json.loads((EXAMPLES / "protocol_vectors.json").read_text(encoding="utf-8"))
        self.assertEqual(crc16(b"123456789"), 0x29b1)
        for wire in vectors["independent_frame_vectors"].values():
            frame = Frame.parse(wire.encode("ascii"))
            self.assertEqual(encode(frame.session, frame.seq, frame.kind, *frame.payload), frame.wire)
        items = [json.loads(x) for x in (EXAMPLES / "完整模拟会话.jsonl").read_text(encoding="utf-8").splitlines()]
        wires = [x["wire"].encode("ascii") for x in items]
        self.assertEqual(len(wires), 600)
        for size in (1, 7, 256, 4096):
            decoder = StreamDecoder()
            stream = b"".join(wires)
            output = []
            for i in range(0, len(stream), size):
                output.extend(decoder.feed(stream[i:i+size], 0))
            self.assertEqual([f.wire for f in output], wires)

    def test_errors_resync_timeout(self):
        good = encode(1, 1, "HELLO")
        bad = good.replace(b"HELLO", b"HELLP")
        decoder = StreamDecoder()
        self.assertEqual([f.wire for f in decoder.feed(b"noise"+bad+b"@"+b"a"*1000+good)], [good])
        decoder.feed(b"@LOG", 0)
        decoder.expire(1)
        self.assertFalse(decoder.buffer)
        self.assertGreaterEqual(decoder.error_count, 3)
        self.assertEqual(Frame.parse(good[:-2]+b"\n").kind, "HELLO")

    def test_noncanonical_and_bad_ranges(self):
        for bad in ("01", "+1", "-0", "1.0", "1e1"):
            with self.assertRaises(ValueError):
                encode(1, 1, "STOP", bad)
        with self.assertRaises(ValueError):
            encode(1, 1, "DATA", 1, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0)


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        temp_root = Path(__file__).resolve().parent / ".tmp"
        temp_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="原木验收_", dir=temp_root)
        self.harnesses = []

    def tearDown(self):
        for h in self.harnesses:
            h.close()
        self.temp.cleanup()

    def run_case(self, **kwargs):
        h = Harness(self.temp.name, **kwargs)
        self.harnesses.append(h)
        return h

    def test_normal_end_ack_before_reconstruction_and_history(self):
        h = self.run_case(conf=config(72, 3))
        self.assertFalse(any(n == "finished" for n, _ in h.events))
        m, raw = h.finish()
        self.assertEqual(len(raw), 1752)
        self.assertEqual(m["status"], "COMPLETE")
        self.assertEqual(m["z_mm"], [25,35,45,55,65,75,85,95])
        self.assertTrue(any(f.kind == "EACK" for f in h.transport.device.received))
        result, folder = analyze_session(h.host.store.path)
        self.assertAlmostEqual(result["summary"]["d_eq_mm"], 39.9746, places=4)
        self.assertAlmostEqual(result["summary"]["sections"][0]["d_fit_mm"], 40, places=8)
        again, target = analyze_session(folder, history=True)
        self.assertEqual(result, again)
        self.assertNotEqual(folder, target)
        self.assertTrue((folder / "model.ply").exists())
        self.assertFalse((folder / "preview.png").exists())  # Headless path states a reason instead.

    def test_retries_dedup_and_faults(self):
        for fault in ("crc", "drop_data", "drop_dack", "duplicate", "drop_start_ack", "duplicate_end"):
            with self.subTest(fault=fault):
                h = self.run_case(fault=fault)
                m, raw = h.finish()
                self.assertTrue(m["transfer_complete"])
                self.assertEqual(len(raw), 296)
                self.assertEqual(h.transport.device.start_count, 1)
                self.assertEqual(sum(n == "finished" for n, _ in h.events), 1)

    def test_start_ack_all_lost_stop_unknown(self):
        h = self.run_case(fault="drop_all_start_ack", conf=config(144, 5))
        m, raw = h.finish()
        self.assertEqual(m["status"], "STOPPED")
        self.assertEqual(h.transport.device.start_count, 1)
        starts = [f for f in h.transport.device.received if f.kind == "START"]
        self.assertEqual(len(starts), 4)
        self.assertEqual(len({f.wire for f in starts}), 1)
        self.assertTrue(any(f.kind == "STOP" and f.payload == ("0",) for f in h.transport.device.received))

    def test_same_row_conflict_stops_and_preserves(self):
        h = self.run_case(fault="conflict")
        m, raw = h.finish()
        self.assertFalse(m["transfer_complete"])
        self.assertIn("同row", m["protocol_error"])
        self.assertEqual(raw[5]["d_raw_mm"], 50)

    def test_stop_preempts_and_button_armed(self):
        h = self.run_case(conf=config(trigger="BUTTON"))
        h.until(lambda: h.host.state == "ARMED")
        for _ in range(5):
            h.step()
        self.assertFalse(h.host.records)
        h.transport.device.button()
        h.until(lambda: len(h.host.records) >= 1)
        before = h.t
        h.host.stop()
        m, raw = h.finish()
        self.assertLess(h.t-before, .2)
        self.assertEqual(m["status"], "STOPPED")
        self.assertFalse(reconstruct(m, raw)["summary"]["result_valid"])

    def test_invalid_and_closure_keep_rows_but_no_whole_result(self):
        for fault, channel in (("invalid", 3), ("closure", 2)):
            h = self.run_case(fault=fault)
            m, raw = h.finish()
            result = reconstruct(m, raw)
            self.assertTrue(m["transfer_complete"])
            self.assertEqual(len(raw), 296)
            self.assertEqual(result["summary"]["sections"][channel]["quality"], "INVALID")
            self.assertIsNone(result["summary"]["d_eq_mm"])

    def test_disconnect_boot_heartbeat_and_missing_end(self):
        for fault, status in (("disconnect", "INTERRUPTED"), ("boot", "INTERRUPTED"),
                              ("silent", "INTERRUPTED"), ("drop_end", "TERMINATION_UNKNOWN")):
            h = self.run_case(fault=fault)
            m, raw = h.finish()
            self.assertEqual(m["status"], status)
            self.assertFalse(m["transfer_complete"])
            self.assertIsNone(reconstruct(m, raw)["summary"]["d_eq_mm"])

    def test_disk_failure_does_not_ack_failed_row(self):
        class FailingStore(SessionStore):
            def append(self, row):
                if row["row"] == 2:
                    raise OSError("模拟磁盘已满")
                super().append(row)
        h = self.run_case(store=FailingStore)
        m, raw = h.finish()
        self.assertEqual(m["status"], "STORAGE_ERROR")
        self.assertEqual(len(raw), 2)
        acks = [f for f in h.transport.device.received if f.kind == "DACK"]
        self.assertEqual([int(f.payload[1]) for f in acks], [0, 1])
        self.assertTrue(any(f.kind == "STOP" for f in h.transport.device.received))

    def test_metadata_creation_failure_never_starts(self):
        class Broken(SessionStore):
            def __init__(self, *args):
                raise PermissionError("无法创建目录")
        with self.assertRaises(PermissionError):
            self.run_case(store=Broken)

    def test_strict_uploaded_transcript(self):
        transport = TranscriptTransport(EXAMPLES / "完整模拟会话.jsonl")
        host = Acquisition(transport, session=1001)
        host.connect(0)
        host.step(.00001)
        host.step(.00002)
        self.assertTrue(host.ready)
        historical = config()
        historical['parameters']['settle_ms'] = 200
        host.start(self.temp.name, historical)
        for step in range(1000):
            host.step(.00003+step*.00001)
            if not host.active:
                break
        self.assertFalse(host.active)
        self.assertEqual(transport.index, 600)
        m, raw = read_session(host.store.path)
        result = reconstruct(m, raw)
        expected = json.loads((EXAMPLES / "模拟会话预期结果.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(result["summary"]["d_eq_mm"], expected["expected_polygon_diameter_mm"], places=9)
        host.close()

    def test_other_session_not_acked_and_uptime_wrap(self):
        h = self.run_case()
        count = h.host.seq
        frame = Frame.parse(encode(999, 12, "DATA", 1, 0, 0, 0, 0, 200, 0, 0, 50, 0, 0))
        h.host.receive(frame)
        self.assertEqual(h.host.seq, count)
        h.host.uptime = 0xfffffff0
        h.host.pings.append(999)
        h.host.receive(Frame.parse(encode(1001, 5000, "PONG", 999, "MEASURING", 1, 0, 0, 0, -1, "NONE", 10)))
        self.assertTrue(h.host.active)


class GeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = config(72, 3)
        cls.meta.update(status="COMPLETE", transfer_complete=True)
        cls.raw = []
        for k in range(73):
            for ch in range(8):
                for rep in range(3):
                    row = ((k*8+ch)*3+rep)
                    cls.raw.append(dict(session=1, scan_id=1, row=row, k=k, ch=ch, rep=rep, device_ms=row*200,
                                        target_mdeg=k*5000, actual_mdeg=k*5000, d_raw_mm=50, quality=0, sensor_status=0, rx_utc=""))

    def test_eccentric_radial_intersections_and_preserved_centers(self):
        points = []
        for k in range(72):
            theta = 2*math.pi*k/72
            r = radial("eccentric", theta, 0)
            points.append((r*math.cos(theta), -r*math.sin(theta)))
        fit = circle_fit(points)
        self.assertAlmostEqual(fit["cx_mm"], 3, places=9)
        self.assertAlmostEqual(fit["cy_mm"], 2, places=9)
        self.assertAlmostEqual(fit["d_fit_mm"], 40, places=9)
        raw = copy.deepcopy(self.raw)
        for row in raw:
            row["d_raw_mm"] = 70-radial("eccentric", row["actual_mdeg"]*math.pi/180000, row["ch"])
        result = reconstruct(self.meta, raw)
        self.assertAlmostEqual(result["summary"]["sections"][7]["cx_mm"], 3.84, places=8)
        self.assertEqual(min(p["z_mm"] for p in result["points"]), 25)
        self.assertEqual(max(p["z_mm"] for p in result["points"]), 95)

    def test_isolated_interpolation_and_adjacent_invalid(self):
        raw = copy.deepcopy(self.raw)
        for row in raw:
            if row["ch"] == 0 and row["k"] == 5:
                row["quality"] = 1
        result = reconstruct(self.meta, raw)
        self.assertEqual(result["summary"]["sections"][0]["quality"], "INTERPOLATED")
        self.assertEqual(len(result["summary"]["interpolation_sources"]), 1)
        self.assertTrue(any(p["point_source"] == "INTERPOLATED" for p in result["points"]))
        for row in raw:
            if row["ch"] == 0 and row["k"] == 6:
                row["quality"] = 1
        self.assertEqual(reconstruct(self.meta, raw)["summary"]["sections"][0]["quality"], "INVALID")

    def test_actual_angle_repeat_spread_and_offset_sign(self):
        raw = copy.deepcopy(self.raw)
        meta = copy.deepcopy(self.meta)
        for c in meta["calibration"]["channels"]:
            c["offset_mm"] = 2
        result = reconstruct(meta, raw)
        self.assertAlmostEqual(result["summary"]["sections"][0]["d_fit_mm"], 44, places=9)
        for row in raw:
            if row["ch"] == 1 and row["k"] in (5, 6):
                row["actual_mdeg"] += row["rep"]*200
        self.assertEqual(reconstruct(meta, raw)["summary"]["sections"][1]["quality"], "INVALID")

    def test_insufficient_repeats_and_angle_bias(self):
        raw = copy.deepcopy(self.raw)
        for row in raw:
            if row["ch"] == 0 and row["k"] in (10, 11) and row["rep"] < 2:
                row["quality"] = 1
            if row["ch"] == 1 and row["k"] in (10, 11):
                row["actual_mdeg"] += 600
        s = reconstruct(self.meta, raw)["summary"]
        self.assertEqual(s["sections"][0]["quality"], "INVALID")
        self.assertEqual(s["sections"][1]["quality"], "INVALID")
        self.assertIsNone(s["d_eq_mm"])

    def test_axial_integration_and_no_completion_without_end(self):
        result = reconstruct(self.meta, self.raw)
        s = result["summary"]
        area = s["sections"][0]["area_mm2"]
        self.assertAlmostEqual(s["v_sample_mm3"], area*70)
        self.assertAlmostEqual(s["v_est_mm3"], area*120)
        self.assertEqual((s["left_estimated_mm"], s["right_estimated_mm"]), (25, 25))
        meta = dict(self.meta, status="INTERRUPTED", transfer_complete=False)
        result = reconstruct(meta, self.raw)
        self.assertIsNone(result["summary"]["d_eq_mm"])
        self.assertFalse(result["faces"])

    def test_polygon_and_degenerate_fit(self):
        self.assertTrue(self_intersects([(0,0),(1,1),(0,1),(1,0)]))
        self.assertIsNone(circle_fit([(0,0),(1,0),(2,0)])["d_fit_mm"])
        self.assertEqual(area_polygon([(0,0),(1,0),(1,1),(0,1)]), 1)

    def test_real_calibration_gate_and_axial_range(self):
        cal = example_calibration()
        with self.assertRaises(ValueError):
            validate_calibration(cal, real=True)
        cal["verified"] = True
        with self.assertRaises(ValueError):
            validate_calibration(cal, real=True)
        cal["calibration_id"] = "MEASURED_TEST"
        cal["offset_definition"] = OFFSET_DEFINITION
        self.assertEqual(len(validate_calibration(cal, real=True)), 8)
        with self.assertRaises(ValueError):
            validate_calibration(cal, origin=60)
        cal["channels"][1]["H_mm"] = float("nan")
        with self.assertRaises(ValueError):
            validate_calibration(cal)


if __name__ == "__main__":
    unittest.main(verbosity=2)

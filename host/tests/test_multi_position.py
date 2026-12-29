import copy
import json
from pathlib import Path
import tempfile
import unittest
import numpy as np
from test_system import Harness, config
from logmeter.config import ScanParameters
from logmeter.geometry import reconstruct, smooth_display_mesh
from logmeter.multi_position import merge_sessions
from logmeter.export import analyze_session
from logmeter.storage import atomic_json


class MultiPositionTests(unittest.TestCase):
    def scan(self, root, origin=25):
        conf = config(repeats=2)
        conf['board_origin_mm'] = origin
        h = Harness(root, conf=conf)
        meta, rows = h.finish()
        path = h.host.store.path
        h.close()
        return path, reconstruct(meta, rows)

    def test_two_samples_mean_and_original_byte_path(self):
        self.assertEqual(ScanParameters().repeats, 2)
        with tempfile.TemporaryDirectory() as root:
            h = Harness(root, conf=config(repeats=2))
            meta, rows = h.finish()
            self.assertEqual(len(rows), 592)
            for row in rows:
                row['d_raw_mm'] = 48 if row['rep'] == 0 else 52
            result = reconstruct(meta, rows)
            self.assertTrue(result['summary']['result_valid'])
            self.assertAlmostEqual(result['points'][0]['radius_mm'], 20)
            h.close()

    def test_two_positions_save_reopen_and_keep_raw(self):
        with tempfile.TemporaryDirectory() as root:
            a, ra = self.scan(root)
            b, rb = self.scan(root, 30)
            before = [(p/'raw.csv').read_bytes() for p in (a,b)]
            merged, folder = merge_sessions([a,b], root)
            self.assertEqual(len(merged['points']), 576)
            self.assertEqual(len(merged['summary']['sections']), 16)
            self.assertEqual(merged['summary']['source_origins_mm'], [25,30])
            self.assertTrue(merged['summary']['result_valid'])
            self.assertAlmostEqual(merged['summary']['d_eq_mm'], ra['summary']['d_eq_mm'])
            self.assertEqual({p['z_mm'] for p in merged['points']}, {p['z_mm'] for p in ra['points']+rb['points']})
            reopened, _ = analyze_session(folder, history=True)
            self.assertEqual(reopened, merged)
            for i,p in enumerate((a,b)):
                self.assertEqual((folder/'sources'/str(i)/'raw.csv').read_bytes(),before[i])
                self.assertEqual((p/'raw.csv').read_bytes(),before[i])

    def test_reject_mixed_or_interrupted_sources_and_duplicate(self):
        with tempfile.TemporaryDirectory() as root:
            a, _ = self.scan(root)
            b, _ = self.scan(root,30)
            with self.assertRaises(ValueError): merge_sessions([a,a],root)
            meta = json.loads((b/'metadata.json').read_text(encoding='utf-8'))
            meta['status'] = 'STOPPED'
            atomic_json(b/'metadata.json',meta)
            with self.assertRaises(ValueError): merge_sessions([a,b],root)
            meta.update(status='COMPLETE',identifier='另一根')
            atomic_json(b/'metadata.json',meta)
            with self.assertRaises(ValueError): merge_sessions([a,b],root)

    def test_display_smoothing_keeps_metrics_and_missing_bands(self):
        with tempfile.TemporaryDirectory() as root:
            _, result = self.scan(root)
            # Remove one entire ring and the faces that touch it.
            result['faces'] = [f for f in result['faces'] if all(result['points'][i]['ch'] != 1 for i in f)]
            for p in result['points']:
                r = 18 if p['k'] % 2 else 22
                theta = -p['actual_mdeg']*np.pi/180000
                p.update(x_mm=float(r*np.cos(theta)),y_mm=float(r*np.sin(theta)))
            original = copy.deepcopy(result)
            vertices, faces = smooth_display_mesh(result)
            self.assertEqual(result, original)
            self.assertEqual(len(faces), len(result['faces'])*16)
            self.assertTrue(np.isfinite(vertices).all())
            for face in faces:
                z = vertices[face,2]
                self.assertFalse(z.min() < 35 < z.max())
            self.assertLess(np.std(np.linalg.norm(vertices[:36,:2],axis=1)), 2)


if __name__ == '__main__':
    unittest.main()

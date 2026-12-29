import copy
import csv
import json
from pathlib import Path
import tempfile
import unittest
from test_system import Harness, config
from logmeter.geometry import neighbor_channel_preview, reconstruct
from logmeter.export import export_result
from logmeter.multi_position import merge_sessions
from logmeter.storage import atomic_json


class NeighborPreviewTests(unittest.TestCase):
    def result(self, root):
        h = Harness(root, conf=config(repeats=2))
        meta, rows = h.finish()
        path = h.host.store.path
        h.close()
        # Independent fixture: CH0 radius 18, CH3 radius 22; unstable CH2 is not a source, CH1 unavailable.
        for row in rows:
            if row['ch'] == 0:
                row['d_raw_mm'] = 52
            elif row['ch'] == 3:
                row['d_raw_mm'] = 48
            elif row['ch'] == 2:
                row['d_raw_mm'] = 40 + (row['k'] % 2)*20
            elif row['ch'] == 1:
                row.update(d_raw_mm=-1, quality=3)
        return reconstruct(meta, rows), path

    def test_mean_preview_and_provenance_do_not_modify_measurements(self):
        with tempfile.TemporaryDirectory() as root:
            result, _ = self.result(root)
            before = copy.deepcopy(result)
            preview = neighbor_channel_preview(result)
            virtual = [p for p in preview['points'] if p['ch'] == 1]
            self.assertEqual(len(virtual), 36)
            self.assertTrue(all(p['radius_mm'] == 20 for p in virtual))
            self.assertTrue(all(p['point_source'] == 'NEIGHBOR_ESTIMATED' and p['estimated_from_channels'] == [0,3] for p in virtual))
            self.assertEqual(preview['summary']['sections'][1]['quality'], 'NEIGHBOR_ESTIMATED')
            self.assertEqual(preview['summary']['sections'][1]['valid_bins'], 0)
            self.assertEqual(result, before)
            self.assertFalse(preview['summary']['result_valid'])

    def test_missing_neighbors_and_real_ch1_priority(self):
        with tempfile.TemporaryDirectory() as root:
            result, _ = self.result(root)
            result['points'] = [p for p in result['points'] if p['ch'] != 3 or p['k'] != 0]
            preview = neighbor_channel_preview(result)
            self.assertEqual(len([p for p in preview['points'] if p['ch'] == 1]),35)
            self.assertFalse(any(p['ch']==1 and p['k']==0 for p in preview['points']))
            real = copy.deepcopy(result['points'][0])
            real.update(ch=1, z_mm=35, radius_mm=19)
            result['points'].append(real)
            preview = neighbor_channel_preview(result)
            self.assertEqual([p for p in preview['points'] if p['ch']==1], [real])

    def test_separate_preview_export_flags_estimates(self):
        with tempfile.TemporaryDirectory() as root:
            result, _ = self.result(root)
            result['summary']['display_neighbor_interpolation'] = dict(enabled=True)
            export_result(root,result)
            actual = json.loads((Path(root)/'analysis.json').read_text(encoding='utf-8'))
            preview = json.loads((Path(root)/'neighbor_preview.json').read_text(encoding='utf-8'))
            self.assertFalse(any(p['ch']==1 for p in actual['points']))
            self.assertEqual(len([p for p in preview['points'] if p['ch']==1]),36)
            with (Path(root)/'neighbor_preview_points.csv').open(encoding='utf-8-sig') as f:
                rows=list(csv.DictReader(f))
            self.assertTrue(all(r['point_source']=='NEIGHBOR_ESTIMATED' for r in rows if r['ch']=='1'))
            self.assertTrue(all(line.endswith(' 1') for line in (Path(root)/'neighbor_preview.ply').read_text().splitlines() if line.startswith('20.000000000 0.000000000 35.000000000')))

    def test_multi_position_never_mixes_neighbor_scans(self):
        with tempfile.TemporaryDirectory() as root:
            h1 = Harness(root); m1,r1 = h1.finish(); a=h1.host.store.path; h1.close()
            conf=config();conf['board_origin_mm']=30
            h2 = Harness(root,conf=conf); m2,r2=h2.finish(); b=h2.host.store.path;h2.close()
            merged,_=merge_sessions([a,b],root)
            merged['points']=[p for p in merged['points'] if p['source_channel'] != 1]
            preview=neighbor_channel_preview(merged)
            virtual=[p for p in preview['points'] if p['point_source']=='NEIGHBOR_ESTIMATED']
            self.assertEqual(len(virtual),72)
            self.assertEqual({p['source_scan'] for p in virtual},{0,1})
            self.assertTrue(all(p['source_channel']==1 for p in virtual))


if __name__=='__main__':
    unittest.main()

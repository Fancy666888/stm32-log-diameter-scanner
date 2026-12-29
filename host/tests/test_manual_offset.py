import copy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from logmeter.config import APP_ROOT, ScanParameters, snapshot, validate_calibration, with_manual_offset_provenance
from logmeter.geometry import reconstruct, neighbor_channel_preview


class ManualOffsetTests(unittest.TestCase):
    def setUp(self):
        self.cal = json.loads((APP_ROOT/'标定11.23.json').read_text(encoding='utf-8'))

    def test_manual_values_load_without_updating_paper_or_placeholder(self):
        paper = copy.deepcopy(self.cal['calibration_procedure'])
        for filename in ('标定11.23.json', 'calibrations/REAL_TRIAL_七路实物联调_CH1禁用.json'):
            cal = json.loads((APP_ROOT/filename).read_text(encoding='utf-8'))
            cal['channels'][0]['offset_mm'] += 2
            cal['channels'][1]['offset_mm'] = 0
            validate_calibration(cal, real=True)
        self.assertEqual(self.cal['calibration_procedure'], paper)

    def test_invalid_numbers_are_rejected(self):
        for offset in (float('nan'), float('inf'), -float('inf'), True, '25', None, 2001, -2001):
            with self.subTest(offset=offset):
                cal = copy.deepcopy(self.cal)
                cal['channels'][0]['offset_mm'] = offset
                with self.assertRaises(ValueError):
                    validate_calibration(cal, real=True)

    def test_snapshot_records_override_without_mutating_input(self):
        self.cal['channels'][0]['offset_mm'] += 1.25
        before = copy.deepcopy(self.cal)
        conf = snapshot(self.cal, ScanParameters(), 120, 25, 'MANUAL', 'REAL')
        cal = conf['calibration']
        self.assertEqual(self.cal, before)
        self.assertEqual(cal['calibration_procedure'], before['calibration_procedure'])
        self.assertEqual(cal['manual_offset_adjustments'][0]['delta_mm'], 1.25)
        self.assertEqual(cal['channels'][0]['offset_source'], 'MANUAL_OVERRIDE')
        self.assertFalse(cal['verified'])
        self.assertEqual(cal['disabled_channels'], [1])
        cal['channels'][0]['offset_mm'] -= 1.25
        reverted = with_manual_offset_provenance(cal)
        self.assertNotIn('manual_offset_adjustments', reverted)
        self.assertNotIn('offset_source', reverted['channels'][0])

    def test_fixed_measurements_and_neighbor_preview_use_new_offset(self):
        conf = snapshot(self.cal, ScanParameters(points=36, repeats=1), 120, 25, 'MANUAL', 'REAL')
        conf.update(status='STOPPED', transfer_complete=False)
        rows = []
        for k in range(36):
            for ch in (0, 3):
                c = self.cal['channels'][ch]
                rows.append(dict(row=k*8+ch, k=k, ch=ch, rep=0, target_mdeg=k*10000,
                                 actual_mdeg=k*10000, d_raw_mm=round(c['H_mm']+c['offset_mm']-20),
                                 quality=0, sensor_status=65535))
        before_rows = copy.deepcopy(rows)
        before_conf = copy.deepcopy(conf)
        initial = reconstruct(conf, rows)
        conf['calibration']['channels'][0]['offset_mm'] += 2
        adjusted = reconstruct(conf, rows)
        radius = lambda p: math.hypot(p['x_mm'], p['y_mm'])
        self.assertAlmostEqual(radius(adjusted['points'][0])-radius(initial['points'][0]), 2)
        original_preview = neighbor_channel_preview(initial, [0, 3])
        changed_preview = neighbor_channel_preview(adjusted, [0, 3])
        a = next(p for p in original_preview['points'] if p['ch']==1)
        b = next(p for p in changed_preview['points'] if p['ch']==1)
        self.assertAlmostEqual(radius(b)-radius(a), 1)
        self.assertEqual(adjusted['summary']['manual_offset_adjustments'][0]['delta_mm'], 2)
        self.assertEqual(rows, before_rows)
        self.assertEqual(conf['calibration']['calibration_procedure'], before_conf['calibration']['calibration_procedure'])

    def test_editor_save_keeps_trial_configuration_and_original_records(self):
        from PySide6 import QtWidgets as W
        from logmeter.gui import CalibrationEditor
        app = W.QApplication.instance() or W.QApplication([])
        dialog = CalibrationEditor(self.cal, 120, 25)
        dialog.table.item(0, 2).setText(str(self.cal['channels'][0]['offset_mm']+1))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'manual.json'
            with patch.object(W.QFileDialog, 'getSaveFileName', return_value=(str(path), 'JSON')), patch.object(W.QMessageBox, 'warning') as warning:
                dialog.save()
                warning.assert_not_called()
            saved = json.loads(path.read_text(encoding='utf-8'))
        validate_calibration(saved, real=True)
        self.assertEqual(saved['trial_profile'], self.cal['trial_profile'])
        self.assertEqual(saved['calibration_procedure'], self.cal['calibration_procedure'])
        self.assertTrue(saved['channels'][1]['disabled'])
        self.assertEqual(saved['manual_offset_adjustments'][0]['delta_mm'], 1)
        self.assertEqual(dialog.result(), W.QDialog.DialogCode.Accepted)
        dialog.close()


if __name__ == '__main__':
    unittest.main()

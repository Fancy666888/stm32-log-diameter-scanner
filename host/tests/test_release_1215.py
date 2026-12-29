import copy
import json
import unittest
from logmeter.config import APP_ROOT,ScanParameters,validate_calibration
from logmeter.protocol import Frame,encode


class Release1215Tests(unittest.TestCase):
    def test_default100ms_and_H94_real_calibration(self):
        par=ScanParameters()
        self.assertEqual(par.settle_ms,100)
        self.assertEqual(int(Frame.parse(encode(1,1,'START',*par.payload(1))).payload[4]),100)
        cal=json.loads((APP_ROOT/'标定11.23.json').read_text(encoding='utf-8'))
        validate_calibration(cal,real=True)
        self.assertTrue(all(c['H_mm']==94 for c in cal['channels']))
        self.assertEqual(cal['channels'][1]['estimated_from_channels'],[0,3])
        self.assertFalse(cal['verified'])
        for c in cal['channels']:
            if c['ch']!=1:
                measured=cal['calibration_procedure']['channels'][c['ch']]['offset_mm']
                self.assertAlmostEqual(c['offset_mm'],measured)

    def test_old_neighbor_placeholder_and_manual_offset_load(self):
        cal=json.loads((APP_ROOT/'标定11.23.json').read_text(encoding='utf-8'))
        old=copy.deepcopy(cal)
        old['channels'][1]['estimated_from_channels']=[0,2]
        old['channels'][1]['offset_mm']=(old['channels'][0]['offset_mm']+old['channels'][2]['offset_mm'])/2
        validate_calibration(old,real=True)
        old['channels'][0]['offset_mm']+=1
        validate_calibration(old,real=True)
        old['channels'][0]['offset_mm']=float('nan')
        with self.assertRaises(ValueError):validate_calibration(old,real=True)


if __name__=='__main__':unittest.main()

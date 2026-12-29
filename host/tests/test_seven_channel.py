"""Seven-channel simulation regression; actual LOG transport and reconstruction."""
import json
import tempfile
import unittest
from pathlib import Path
from logmeter.config import APP_ROOT, ScanParameters, snapshot, validate_calibration
from logmeter.acquisition import Acquisition
from logmeter.simulator import SimTransport
from logmeter.export import analyze_session
from logmeter.storage import read_session

class SevenChannelTests(unittest.TestCase):
    def test_complete_missing_ch1_and_real_gate(self):
        cal=json.loads((APP_ROOT/'calibrations/TEST_ONLY_七路模拟_CH1禁用.json').read_text(encoding='utf-8'))
        with self.assertRaises(ValueError): validate_calibration(cal,real=True)
        forged=dict(cal,verified=True,test_only=False)
        forged['calibration_procedure']=dict(cal['calibration_procedure'],test_only=False)
        with self.assertRaises(ValueError): validate_calibration(forged,real=True)
        temp_root=APP_ROOT/'tests/.tmp'; temp_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temp_root) as root:
            host=Acquisition(SimTransport(calibration=cal,speed=0),session=1001)
            try:
                clock=0.; host.connect(clock)
                for _ in range(100):
                    clock+=.01; host.step(clock)
                    if host.ready: break
                host.start(root,snapshot(cal,ScanParameters(),120,25,'7CH','SIMULATION'))
                for _ in range(20000):
                    clock+=.01; host.step(clock)
                    if not host.active: break
                meta,rows=read_session(host.store.path)
                result,folder=analyze_session(host.store.path)
                s=result['summary']
                self.assertEqual(len(rows),1168)  # 73 angles x 8 channels x default R=2.
                self.assertEqual(meta['status'],'COMPLETE')
                self.assertTrue(s['test_flow_passed'])
                self.assertFalse(s['result_valid'])
                self.assertEqual(s['sections'][1]['valid_bins'],0)
                self.assertTrue(all(r['quality']!=0 and r['d_raw_mm']==-1 for r in rows if r['ch']==1))
                self.assertEqual({p['ch'] for p in result['points']},{0,2,3,4,5,6,7})
                self.assertEqual(len(result['points']),72*7)
                self.assertTrue(any(f.kind=='EACK' for f in host.transport.device.received))
                again,_=analyze_session(folder,history=True)
                self.assertEqual(result,again)
            finally: host.close()

if __name__=='__main__': unittest.main()

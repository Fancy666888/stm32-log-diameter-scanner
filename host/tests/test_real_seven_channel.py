"""Host gates for real seven-channel trial; all peers here are software models."""
import copy,json,tempfile,unittest
from pathlib import Path
from logmeter.config import APP_ROOT,REAL_TRIAL_FIRMWARE,ScanParameters,snapshot,validate_calibration
from logmeter.acquisition import Acquisition
from logmeter.simulator import SimTransport
from logmeter.export import analyze_session
class RealSevenTests(unittest.TestCase):
    def setUp(self):
        self.cal=json.loads((APP_ROOT/'calibrations/REAL_TRIAL_七路实物联调_CH1禁用.json').read_text(encoding='utf-8'))
    def test_source_and_unverified_gates(self):
        validate_calibration(self.cal,real=True)
        for mutate in (
            lambda c:c.update(verified=True),
            lambda c:c.update(test_only=True),
            lambda c:c['calibration_procedure'].update(source_mode='SIMULATION'),
            lambda c:c['calibration_procedure'].update(estimated_channels=[1]),
            lambda c:c['channels'][2].update(axial_offset_mm=17),
            lambda c:c.update(disabled_channels=[1,2]),
        ):
            cal=copy.deepcopy(self.cal);mutate(cal)
            with self.assertRaises(ValueError):validate_calibration(cal,real=True)
        sim=json.loads((APP_ROOT/'calibrations/TEST_ONLY_七路模拟_CH1禁用.json').read_text(encoding='utf-8'))
        with self.assertRaises(ValueError):validate_calibration(sim,real=True)
    def test_specific_firmware_mask_angle_and_nontrial_gates(self):
        host=Acquisition(SimTransport(calibration=self.cal,speed=0),session=1001)
        host.connect(0)
        for i in range(100):
            host.step(i*.01)
            if host.ready:break
        conf=snapshot(self.cal,ScanParameters(points=36,repeats=1),120,25,'HOST_GATE_SOFTWARE_ONLY','REAL')
        temp_root=APP_ROOT/'tests/.tmp';temp_root.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(dir=temp_root) as root:
                base=dict(host.device,firmware=REAL_TRIAL_FIRMWARE,channel_mask=253,caps=1)
                for changes in ({'firmware':'1.1.0-MOTOR'},{'channel_mask':249},{'caps':0}):
                    host.device=dict(base,**changes)
                    with self.assertRaises(ValueError):host.start(root,conf)
                    self.assertFalse(list(Path(root).iterdir()))
                host.device=base
                host.start(root,conf)
                for i in range(20000):
                    host.step(1+i*.01)
                    if not host.active:break
                result,_=analyze_session(host.store.path)
                self.assertTrue(result['summary']['trial_flow_passed'])
                self.assertFalse(result['summary']['result_valid'])
                self.assertIsNone(result['summary']['d_eq_mm'])
                self.assertFalse(any(p['ch']==1 for p in result['points']))
                host.close()
        finally:host.close()
if __name__=='__main__':unittest.main()

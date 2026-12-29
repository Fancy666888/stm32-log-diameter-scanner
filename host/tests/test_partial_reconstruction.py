from pathlib import Path
import copy,json,unittest
from logmeter.config import APP_ROOT,ScanParameters,snapshot,validate_calibration
from logmeter.geometry import reconstruct,estimated_end_meshes
class PartialReconstructionTests(unittest.TestCase):
    def test_trial_end_preview_uses_last_available_channel_and_preserves_measured_geometry(self):
        conf=self.config();conf.update(status='STOPPED',transfer_complete=False,length_mm=100)
        result=reconstruct(conf,self.rows(conf,[0,2,3,4,5,6],range(36)))
        before=copy.deepcopy(result)
        ends=estimated_end_meshes(result)
        self.assertEqual([(e['source_channel'],e['endpoint_mm']) for e in ends],[(0,0),(6,100)])
        self.assertTrue(all(e['capped'] for e in ends))
        self.assertEqual(ends[0]['vertexes'][:,2].min(),0)
        self.assertEqual(ends[1]['vertexes'][:,2].max(),100)
        self.assertAlmostEqual(ends[1]['vertexes'][0,2],75.7)
        self.assertEqual(result,before)
        self.assertFalse(result['summary']['result_valid'])

    def test_end_preview_does_not_close_missing_angular_arcs(self):
        conf=self.config();conf.update(status='STOPPED',transfer_complete=False)
        result=reconstruct(conf,self.rows(conf,[0,6],[0,1,3,4]))
        for end in estimated_end_meshes(result):
            self.assertFalse(end['capped'])
            self.assertEqual(len(end['faces']),4)
            self.assertNotIn(8,end['faces'])  # No cap center used for an incomplete ring.
        result['summary'].pop('trial_only')
        self.assertEqual(estimated_end_meshes(result),[])

    def test_disabled_neighbor_offset_is_labelled_and_not_used_as_measured_data(self):
        conf=self.config()
        cal=conf['calibration']
        self.assertEqual(cal['calibration_procedure']['estimated_channels'],[1])
        self.assertEqual(cal['channels'][1]['estimated_from_channels'],[0,3])
        self.assertAlmostEqual(cal['channels'][1]['offset_mm'],(cal['channels'][0]['offset_mm']+cal['channels'][3]['offset_mm'])/2)
        self.assertEqual(cal['calibration_procedure']['channels'][1]['sample_count'],0)
        for mutate in (
            lambda c:c['channels'][1].update(disabled=False),
            lambda c:c['calibration_procedure'].update(estimated_channels=[1,2]),
        ):
            invalid=copy.deepcopy(cal);mutate(invalid)
            with self.assertRaises(ValueError):validate_calibration(invalid,real=True)
        conf.update(status='STOPPED',transfer_complete=False)
        r=reconstruct(conf,self.rows(conf,[0,1,2],[0,1,2]))
        self.assertFalse(any(p['ch']==1 for p in r['points']))
        self.assertEqual(r['summary']['estimated_calibration_channels'],[1])
        self.assertFalse(r['summary']['result_valid'])

    def config(self,repeats=3):
        cal=json.loads((APP_ROOT/'calibrations/REAL_TRIAL_实物可用通道重建.json').read_text(encoding='utf-8'))
        return snapshot(cal,ScanParameters(points=36,repeats=repeats),120,25,'PARTIAL_TEST','REAL')
    def rows(self,conf,channels,ks):
        result=[];p=conf['parameters']
        for k in ks:
            for ch in channels:
                c=conf['calibration']['channels'][ch]
                result.append(dict(row=(k*8+ch)*p['repeats'],k=k,ch=ch,rep=0,target_mdeg=k*10000,
                    actual_mdeg=k*10000+2000,d_raw_mm=round(c['H_mm']+c['offset_mm']-20),quality=0,sensor_status=65535))
        return result
    def test_one_repeat_of_three_sparse_angles_and_incomplete_transfer_still_show_points(self):
        conf=self.config();conf.update(status='STOPPED',transfer_complete=False)
        r=reconstruct(conf,self.rows(conf,[0,2,3,4,5,7],[0,1,12,24]))
        self.assertEqual(len(r['points']),24)
        self.assertEqual(r['summary']['available_channels'],[0,2,3,4,5,7])
        self.assertTrue(r['summary']['trial_reconstruction_available'])
        self.assertFalse(r['summary']['trial_flow_passed'])
        self.assertFalse(r['summary']['result_valid'])
        self.assertTrue(r['faces'])
        self.assertTrue(all(s['quality']=='PARTIAL' for s in r['summary']['sections'] if s['valid_bins']))
        self.assertTrue(all(p['point_source']=='MEASURED' for p in r['points']))
        self.assertTrue(all(p['ch']!=1 for p in r['points']))
    def test_one_channel_one_point_and_empty_are_displayable(self):
        conf=self.config();conf.update(status='FAULT',transfer_complete=False)
        r=reconstruct(conf,self.rows(conf,[4],[0]))
        self.assertEqual(len(r['points']),1);self.assertEqual(r['faces'],[])
        self.assertIsNone(r['summary']['trial_d_eq_mm'])
        self.assertTrue(r['summary']['trial_reconstruction_available'])
        empty=reconstruct(conf,[])
        self.assertEqual(empty['points'],[]);self.assertFalse(empty['summary']['trial_reconstruction_available'])
    def test_bad_measurements_are_not_turned_into_points(self):
        conf=self.config();conf.update(status='STOPPED',transfer_complete=False)
        rows=self.rows(conf,[0,2,3],[0]);rows[0].update(quality=3,d_raw_mm=-1)
        rows[1].update(d_raw_mm=2000)
        r=reconstruct(conf,rows)
        self.assertEqual({p['ch'] for p in r['points']},{3})
if __name__=='__main__':unittest.main()

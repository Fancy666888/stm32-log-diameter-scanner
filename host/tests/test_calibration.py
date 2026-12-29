import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PySide6 import QtWidgets as W
from logmeter.calibration import PaperStream, paper_results, AXIAL_OFFSETS_MM, test_calibration_channels
from logmeter.calibration_capture import PaperCapture
from logmeter.calibration_wizard import CalibrationWizard
from logmeter.config import validate_calibration
from logmeter.workers import IoWorker


def batch(reference, mode='SIMULATION', missing=None):
    samples = [[reference+ch-3+delta for delta in (-1, 0, 1)] for ch in range(8)]
    if missing is not None:
        samples[missing] = []
    return dict(source_mode=mode, reference_mm=reference, samples_mm=samples,
                missing_channels=[] if missing is None else [missing])


def transcript(count=3, missing=None):
    return ''.join(''.join(f'CH{ch} (U{ch+2}) EMPTY / NO_ACK\r\n' if ch == missing else
                           f'CH{ch} (U{ch+2}) distance={60+ch} mm  HW_OK hw_status=11\r\n'
                           for ch in range(8)) for _ in range(count)).encode('ascii')


class FakeSerial:
    def __init__(self, data, fail=False):
        self.data, self.fail = data, fail
        self.serial = self
        self.closed = False
        self.reset = False

    def reset_input_buffer(self):
        self.reset = True

    def read(self):
        if self.fail and not self.data:
            raise OSError('injected cable disconnect')
        value, self.data = self.data[:7], self.data[7:]
        return value

    def write(self, *args):
        raise AssertionError('Calibration must not send commands')

    def close(self):
        self.closed = True


class CalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])

    def pump_until(self, predicate, timeout=3):
        deadline = time.monotonic()+timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(predicate())
        self.app.processEvents()

    def test_text_stream_chunks_noise_invalid_and_missing(self):
        raw = b'x'*600+b'\nCH0 (U2) INVALID raw_mm=60 hw_status=2\r\n'+transcript(3, missing=1)
        parser = PaperStream(3)
        for i in range(0, len(raw), 7):
            parser.feed(raw[i:i+7])
        self.assertTrue(parser.complete)
        self.assertEqual(parser.missing, {1})
        self.assertEqual(parser.samples[0], [60]*3)
        self.assertEqual(parser.samples[1], [])
        self.assertEqual(parser.samples[7], [67]*3)
        parser.feed(b'CH1 (U4) distance=70 mm  HW_OK hw_status=11\n')
        self.assertNotIn(1, parser.missing)
        self.assertFalse(parser.complete)
        other = PaperStream(3)
        other.feed(b'CH0 (U2) distance=0 mm  HW_OK hw_status=11\n'
                   b'CH0 (U2) distance=8190 mm  HW_OK hw_status=11\n'
                   b'CH8 (U2) distance=60 mm  HW_OK hw_status=11\n')
        self.assertFalse(any(other.samples))
        other.feed(b'CH1 (U4) RANGE_TIMEOUT / DISABLED\n')
        self.assertIn(1, other.missing)

    def test_mean_bias_equal_weight_per_position_and_fixed_pitch(self):
        a, b = batch(50), batch(80)
        a['samples_mm'][0] = [52, 54, 56]
        b['samples_mm'][0] = [80]*30
        results = paper_results([a,b])
        self.assertEqual(results[0]['offset_mm'], 2)
        self.assertEqual(results[0]['max_mean_error_mm'], 2)
        self.assertTrue(results[0]['passed'])
        self.assertEqual([r['axial_offset_mm'] for r in results],
                         [0,8.45,16.9,25.35,33.8,42.25,50.7,59.15])
        self.assertEqual(results[1]['offset_mm'], -2)
        self.assertEqual(results[7]['offset_mm'], 4)
        self.assertFalse(paper_results([a])[0]['passed'])
        self.assertFalse(paper_results([a,a])[0]['passed'])
        for batches in ([a,batch(80,'REAL')], [dict(a,reference_mm=float('nan'))]):
            with self.assertRaises(ValueError):
                paper_results(batches)

    def test_missing_channel_and_distance_dependent_error(self):
        results = paper_results([batch(50,missing=1),batch(80,missing=1)])
        self.assertIsNone(results[1]['offset_mm'])
        self.assertEqual(results[1]['sample_count'],0)
        self.assertTrue(results[0]['passed'])
        a,b = batch(50),batch(80)
        b['samples_mm'][0]=[100,100,100]
        self.assertFalse(paper_results([a,b])[0]['passed'])

    def test_capture_readonly_persistence_and_port_release(self):
        with tempfile.TemporaryDirectory() as folder:
            fake=FakeSerial(transcript(missing=1))
            factory=lambda port,baudrate: fake
            w=PaperCapture('COM_TEST',9600,60,3,folder,transport_factory=factory,settle=0)
            received=[]
            w.completed.connect(lambda value: received.append((value,fake.closed)))
            w.run()
            self.assertTrue(fake.reset)
            self.assertTrue(fake.closed)
            self.assertEqual(len(received),1)
            record,closed=received[0]
            self.assertTrue(closed)
            self.assertEqual(record['source_mode'],'REAL')
            self.assertFalse(record['commands_sent'])
            self.assertEqual(record['missing_channels'],[1])
            path=Path(record['capture_path'])
            self.assertEqual((path/'serial_capture.bin').read_bytes(),transcript(missing=1))
            self.assertEqual(json.loads((path/'capture.json').read_text())['samples_mm'][7],[67]*3)

    def test_disconnect_and_cancel_keep_logs_without_adding_position(self):
        with tempfile.TemporaryDirectory() as folder:
            fake=FakeSerial(b'CH0 (U2) distance=60 mm  HW_OK hw_status=11\n',fail=True)
            w=PaperCapture('COM_TEST',9600,60,3,folder,
                           transport_factory=lambda port,baudrate:fake,settle=0)
            errors,received=[],[]
            w.failed.connect(errors.append)
            w.completed.connect(received.append)
            w.run()
            self.assertTrue(errors)
            self.assertFalse(received)
            self.assertTrue(fake.closed)
            record=json.loads(next(Path(folder).glob('*/capture.json')).read_text())
            self.assertEqual(record['status'],'ERROR')
            self.assertEqual(record['samples_mm'][0],[60])

    def test_wizard_capture_multiple_distances_and_cancel_close(self):
        with tempfile.TemporaryDirectory() as folder:
            w=CalibrationWizard(120,25,practice=True,results=folder)
            w.show()
            self.app.processEvents()
            for ref in (50,80):
                w.reference.setValue(ref)
                w.count.setValue(3)
                w.start_capture()
                self.pump_until(lambda:w.worker is None)
            self.assertEqual(len(w.batches),2)
            self.assertEqual(w.positions.rowCount(),2)
            w.next()
            self.assertEqual(w.currentId(),1)
            self.assertEqual(w.review.item(0,4).text(),'-3.000')
            w.make_complete.setChecked(True)
            value=w.build_record()
            self.assertFalse(value['verified'])
            self.assertEqual(value['channels'][7]['axial_offset_mm'],59.15)
            with patch.object(W.QFileDialog,'getSaveFileName',return_value=(str(Path(folder)/'练习.json'),'JSON')):
                w.button(W.QWizard.WizardButton.FinishButton).click()
            saved=json.loads((Path(folder)/'练习.json').read_text(encoding='utf-8'))
            self.assertEqual(saved,w.calibration)
            saved.update(calibration_id='RENAMED',verified=True)
            with self.assertRaisesRegex(ValueError,'模拟向导'):
                validate_calibration(saved,real=True)
            w.close()
            w=CalibrationWizard(120,25,practice=True,results=folder)
            w.count.setValue(100)
            w.start_capture()
            w.reject()
            self.pump_until(lambda:w.worker is None)
            self.assertFalse(w.batches)
            cancelled=[json.loads(p.read_text()) for p in Path(folder).glob('*/capture.json')]
            self.assertIn('CANCELLED',[v['status'] for v in cancelled])

    def test_full_calibration_confirmation_and_partial_record(self):
        w=CalibrationWizard(120,25)
        for ref in (50,80):
            w.capture_completed(batch(ref,'REAL',missing=1))
        value=w.build_record()
        self.assertNotIn('channels',value)
        self.assertIsNone(value['calibration_procedure']['channels'][1]['offset_mm'])
        w.make_complete.setChecked(True)
        with self.assertRaisesRegex(ValueError,'八路'):
            w.build_record()
        w.batches=[batch(50,'REAL'),batch(80,'REAL')]
        self.assertFalse(w.build_record()['verified'])
        w.confirm.setChecked(True)
        w.notes.setText('TEST FIXTURE; not physical calibration')
        value=w.build_record()
        self.assertTrue(value['verified'])
        validate_calibration(value,real=True)
        w.source.setCurrentIndex(1)
        with self.assertRaisesRegex(ValueError,'来源'):
            w.build_record()
        w.close()

    def test_failed_handshake_worker_releases_port(self):
        class Silent:
            closed=False
            def read(self,now=None): return b''
            def write(self,wire,now=None): pass
            def close(self): self.closed=True
        port=Silent()
        worker=IoWorker()
        with patch('logmeter.workers.SerialTransport',return_value=port):
            worker.start()
            try:
                worker.submit('connect',mode='REAL',port='COM_TEST')
                self.pump_until(lambda:port.closed,timeout=4)
                self.assertTrue(port.closed)
            finally:
                worker.submit('exit')
                self.assertTrue(worker.wait(2000))

    def test_test_only_save_estimation_and_real_gate(self):
        w=CalibrationWizard(120,25)
        w.batches=[batch(50,'REAL',missing=1),batch(80,'REAL',missing=1)]
        w.make_complete.setChecked(True)
        w.confirm.setChecked(True)
        w.test_only.setChecked(True)
        self.assertFalse(w.confirm.isChecked())
        value=w.build_record()
        self.assertFalse(value['verified'])
        self.assertTrue(value['test_only'])
        self.assertEqual(value['channels'][1]['estimated_from_channels'],[0,2])
        self.assertEqual(value['channels'][1]['offset_mm'],-2)
        self.assertEqual(value['calibration_procedure']['estimated_channels'],[1])
        validate_calibration(value)
        value.update(verified=True,calibration_id='RENAMED')
        with self.assertRaisesRegex(ValueError,'程序联调'):
            validate_calibration(value,real=True)
        value.pop('test_only')
        with self.assertRaisesRegex(ValueError,'程序联调'):
            validate_calibration(value,real=True)
        with self.assertRaises(ValueError):
            test_calibration_channels(paper_results([dict(batch(50),samples_mm=[[] for _ in range(8)])]),80)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'test.json'
            with patch.object(W.QFileDialog,'getSaveFileName',return_value=(str(path),'JSON')):
                w.accept()
            self.assertTrue(path.exists())
            self.assertFalse(json.loads(path.read_text(encoding='utf-8'))['verified'])
        w.close()


if __name__=='__main__':
    unittest.main()

"""Run two axial scans through the real Qt widgets, export and reopen the merge."""
import json
from pathlib import Path
import sys
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6 import QtCore, QtWidgets as W
from logmeter.config import APP_ROOT
from logmeter.gui import MainWindow

app = W.QApplication([])
target = APP_ROOT/'acceptance/multi_position_20261213'
target.mkdir(parents=True, exist_ok=True)
w = MainWindow(results=target)
w.points.setCurrentText('36')
w.measurement_mode.setCurrentIndex(1)
w.show()
state = dict(phase='connect', passed=False)
started = time.monotonic()
timer = QtCore.QTimer()

def poll():
    try:
        if time.monotonic()-started > 60:
            raise AssertionError('Timeout: '+str(state)+' '+w.error_label.text())
        phase = state['phase']
        if phase == 'connect' and w.start_btn.isEnabled():
            w.start_btn.click()
            state['phase'] = 'first'
        elif phase == 'first' and w.result and not w.reconstructing:
            assert len(w.multi_paths) == 1
            assert w.result['summary']['position_count'] == 1
            state['first'] = w.output_path
            w.axial_shift.setValue(5)
            w.start_btn.click()
            state['phase'] = 'second'
        elif phase == 'second' and w.result and not w.reconstructing:
            assert len(w.multi_paths) == 2
            assert w.result['summary']['position_count'] == 2
            assert w.result['summary']['source_origins_mm'] == [25,30]
            assert w.sections.rowCount() == w.selected.count() == 16
            w.selected.setCurrentIndex(15)
            assert not w.gl_error.text(), w.gl_error.text()
            state['merged'] = w.output_path
            state['phase'] = 'render'
            state['render_at'] = time.monotonic()
        elif phase == 'render' and time.monotonic()-state['render_at'] > .6:
            assert w.capture_preview().save(str(target/'多点界面.png'))
            w.smooth_toggle.setChecked(False)
            w.smooth_toggle.setChecked(True)
            w.analysis.export(w.output_path, target/'export', w.result, w.capture_preview(), w.session_path)
            state['phase'] = 'export'
        elif phase == 'export' and (target/'export/analysis.json').exists():
            assert (target/'export/sources/1/raw.csv').exists()
            w.pending_multi = False
            w.reconstructing = True
            w.result = None
            w.analysis.analyze(target/'export', history=True)
            state['phase'] = 'reopen'
        elif phase == 'reopen' and w.result and not w.reconstructing:
            assert w.result['summary']['position_count'] == 2
            assert len(w.result['points']) == 576
            assert not w.gl_error.text()
            state.update(passed=True, phase='done', points=576, rows_per_position=592)
            timer.stop()
            w.close()
    except Exception as exc:
        state.update(error=repr(exc), phase='failed')
        timer.stop()
        w.close()

timer.timeout.connect(poll)
timer.start(40)
w.connect_device()
app.exec()
state['worker_stopped'] = not w.io.isRunning()
(target/'report.json').write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(state, ensure_ascii=False, indent=2))
sys.exit(0 if state['passed'] else 1)

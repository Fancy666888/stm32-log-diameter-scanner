from pathlib import Path
import json, sys, time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6 import QtCore, QtWidgets
from logmeter.config import APP_ROOT
from logmeter.gui import MainWindow
app=QtWidgets.QApplication([])
target=APP_ROOT/'acceptance/seven_channel_gui_20261105';target.mkdir(parents=True,exist_ok=True)
w=MainWindow(False,False,target)
w.calibration=json.loads((APP_ROOT/'calibrations/TEST_ONLY_七路模拟_CH1禁用.json').read_text(encoding='utf-8'))
w.update_calibration_label();w.show();w.connect_device()
state={'phase':'connect','passed':False};start=time.monotonic()
def poll():
    if time.monotonic()-start>100:
        state['error']=w.error_label.text() or 'timeout';timer.stop();w.close();return
    if state['phase']=='connect' and w.start_btn.isEnabled():
        w.start_btn.click();state['phase']='scan'
    elif state['phase']=='scan' and w.result is not None:
        s=w.result['summary']
        assert s['test_flow_passed'] and not s['result_valid']
        assert len(w.result['points'])==504
        assert s['sections'][1]['valid_bins']==0
        state.update(phase='render',render_at=time.monotonic(),summary=s)
    elif state['phase']=='render' and time.monotonic()-state['render_at']>1:
        image=w.capture_preview();image.save(str(target/'七路模拟窗口.png'))
        w.analysis.export(w.output_path,target/'导出',w.result,image,w.session_path)
        state['phase']='export'
    elif state['phase']=='export' and (target/'导出/preview.png').exists():
        state.update(passed=True,phase='done',result_text=w.main_result.text(),note=w.result_note.text())
        timer.stop();w.close()
timer=QtCore.QTimer();timer.timeout.connect(poll);timer.start(20)
app.exec();w.analysis.pool.shutdown(wait=True)
state['worker_stopped']=not w.io.isRunning()
(target/'gui_report.json').write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({k:v for k,v in state.items() if k!='summary'},ensure_ascii=False))
raise SystemExit(0 if state['passed'] and state['worker_stopped'] else 1)

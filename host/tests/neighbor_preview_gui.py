"""Missing CH1 simulator: real widgets, live mean, estimated section and exports."""
import json
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6 import QtCore,QtWidgets as W
from logmeter.config import APP_ROOT
from logmeter.gui import MainWindow
app=W.QApplication([])
target=APP_ROOT/'acceptance/neighbor_preview_20261213'
target.mkdir(parents=True,exist_ok=True)
w=MainWindow(results=target)
w.calibration=json.loads((APP_ROOT/'calibrations/TEST_ONLY_七路模拟_CH1禁用.json').read_text(encoding='utf-8'))
w.update_calibration_label()
w.points.setCurrentText('36')
w.show()
state=dict(phase='connect',passed=False)
started=time.monotonic()
timer=QtCore.QTimer()

def poll():
    try:
        if time.monotonic()-started>50:
            raise AssertionError('Timeout: '+w.error_label.text())
        if state['phase']=='connect' and w.start_btn.isEnabled():
            w.start_btn.click();state['phase']='scan'
        elif state['phase']=='scan' and w.result is not None:
            assert w.result['summary']['test_flow_passed']
            assert not any(p['ch']==1 for p in w.result['points'])
            virtual=[p for p in w.display_result()['points'] if p['ch']==1]
            assert len(virtual)==36
            assert w.sections.item(1,4).text()=='邻路插值'
            assert w.live.item(1,3).text()=='邻路插值'
            assert w.live.isColumnHidden(2) and w.live.isColumnHidden(3)
            assert w.sections.isColumnHidden(4)
            assert w.device_label.isHidden() and w.result_note.isHidden() and w.section_note.isHidden()
            w.selected.setCurrentIndex(1)
            assert not w.gl_error.text(),w.gl_error.text()
            state.update(phase='render',at=time.monotonic(),output_path=w.output_path,
                         original_points=len(w.result['points']),display_points=len(w.display_result()['points']))
        elif state['phase']=='render' and time.monotonic()-state['at']>.6:
            assert w.capture_preview().save(str(target/'第二路邻路插值.png'))
            w.show_details()
            details=w.device_details_text.toPlainText()
            assert '邻路插值' in details and '在线' in details
            assert not w.device_details.isModal()
            w.device_details.close()
            expected=(float(w.live.item(0,1).text())+float(w.live.item(3,1).text()))/2
            assert abs(float(w.live.item(1,1).text())-expected)<.06
            w.neighbor_toggle.setChecked(False)
            assert w.sections.item(1,4).text()=='无效'
            w.neighbor_toggle.setChecked(True)
            assert w.sections.item(1,4).text()=='邻路插值'
            w.analysis.export(w.output_path,w.output_path,w.result,w.capture_preview(),w.session_path)
            state['phase']='export'
        elif state['phase']=='export' and (Path(w.output_path)/'neighbor_preview.json').exists():
            value=json.loads((Path(w.output_path)/'neighbor_preview.json').read_text(encoding='utf-8'))
            assert len([p for p in value['points'] if p['point_source']=='NEIGHBOR_ESTIMATED'])==36
            assert not w.gl_error.text()
            state.update(passed=True,phase='done',live_second=w.live.item(1,1).text(),section_quality=w.sections.item(1,4).text())
            timer.stop();w.close()
    except Exception as exc:
        state.update(error=repr(exc),phase='failed');timer.stop();w.close()

timer.timeout.connect(poll);timer.start(40)
w.connect_device()
app.exec()
w.analysis.pool.shutdown(wait=True)
(target/'report.json').write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(state,ensure_ascii=False,indent=2))
sys.exit(0 if state['passed'] else 1)

"""Actual Qt Windows lifecycle and rendering smoke; no hardware required."""
import argparse
import json
import math
from pathlib import Path
import sys
import time
import os

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6 import QtCore, QtWidgets
from logmeter.config import APP_ROOT
from logmeter.gui import MainWindow


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-gl", action="store_true")
    parser.add_argument("--scale", type=float, default=None)
    parser.add_argument("--case", choices=["complete", "stop", "close", "history", "fault"], default="complete")
    parser.add_argument("--shape", choices=["cylinder", "eccentric", "bark"], default="cylinder")
    parser.add_argument("--points", type=int, choices=[36,72,144], default=36)
    parser.add_argument("--repeats", type=int, choices=[1,2,3,5], default=1)
    parser.add_argument("--minimized", action="store_true", help="采集中最小化窗口，完成后恢复截图")
    args = parser.parse_args()
    if args.scale:
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    app = QtWidgets.QApplication([])
    target = APP_ROOT / "acceptance" / (("gui_no_gl" if args.no_gl else "gui_gl")+f"_{args.case}_{args.shape}_scale{args.scale or 'system'}")
    target.mkdir(parents=True, exist_ok=True)
    window = MainWindow(simulate=False, no_gl=args.no_gl, results=target)
    window.shape.setCurrentIndex(window.shape.findData(args.shape))
    if args.case == "fault":
        window.fault.setCurrentIndex(window.fault.findData("invalid"))
    window.connect_device()
    window.points.setCurrentText(str(args.points))
    window.repeats.setCurrentText(str(args.repeats))
    window.show()
    if args.minimized:
        window.showMinimized()
    start = time.monotonic()
    state = {"phase": "connect", "frames": 0, "failed": None, "exported": False,
             "device_pixel_ratio": window.devicePixelRatioF(), "case": args.case, "shape": args.shape,
             "points":args.points, "repeats":args.repeats}

    def done_export(path):
        state["exported"] = True

    window.analysis.exported.connect(done_export)

    def poll():
        state["frames"] += 1
        if time.monotonic()-start > max(45, (args.points+1)*8*args.repeats*.06+15):
            state["failed"] = "GUI烟测超时："+state["phase"]+"；"+window.error_label.text()
            window.close()
            return
        if state["phase"] == "connect" and window.start_btn.isEnabled():
            window.start_btn.click()
            state["phase"] = "scan"
        elif state["phase"] == "scan" and window.result is not None:
            try:
                if args.case in ("complete", "history"):
                    assert window.result["summary"]["result_valid"]
                else:
                    assert not window.result["summary"]["result_valid"]
                assert not window.acquiring
                if args.case != "stop":
                    if args.case != "fault":
                        assert len(window.result["points"]) == args.points*8
                    assert window.sections.item(0, 4).text() == "全角实测"
                    if args.shape == "cylinder" and args.case != "fault":
                        expected = 40*math.sqrt(math.sin(2*math.pi/args.points)/(2*math.pi/args.points))
                        assert f"{expected:.3f}" in window.main_result.text()
                window.selected.setCurrentIndex(6)
                window.ends_toggle.setChecked(True)
                window.mesh_toggle.setChecked(False)
                window.mesh_toggle.setChecked(True)
                window.circle_toggle.setChecked(False)
                window.circle_toggle.setChecked(True)
                window.reset_camera()
                if args.minimized:
                    window.showNormal()
                state["phase"] = "render"
                state["render_time"] = time.monotonic()
            except Exception as exc:
                state["failed"] = repr(exc)
                window.close()
        elif state["phase"] == "scan" and args.case in ("stop", "close") and window.progress.value() >= 30:
            assert window.result is None  # No live reconstruction during collection.
            state["stop_button_visible"] = window.stop_btn.visibleRegion().boundingRect().height() > 0
            assert state["stop_button_visible"]
            if args.case == "close":
                state["phase"] = "done"
                timer.stop()
                state["elapsed_seconds"] = time.monotonic()-start
                window.close()
            else:
                window.stop_btn.click()
        elif state["phase"] == "render" and time.monotonic()-state["render_time"] > 1:
            image = window.capture_preview()
            image.save(str(target/"窗口截图.png"))
            state["screenshot_size"] = [image.width(), image.height()]
            state["gl_error"] = window.gl_error.text()
            state["gl_context_valid"] = bool(window.glview and window.glview.context() and window.glview.context().isValid())
            if window.glview and state["gl_context_valid"]:
                framebuffer = window.glview.grabFramebuffer()
                framebuffer.save(str(target/"三维缓冲.png"))
                state["gl_framebuffer_size"] = [framebuffer.width(), framebuffer.height()]
            window.analysis.export(window.output_path, target/"导出中文目录", window.result, image, window.session_path)
            state["phase"] = "export"
        elif state["phase"] == "export" and (target/"导出中文目录"/"preview.png").exists() and state["exported"]:
            if args.case == "history":
                state["phase"] = "history"
                state["original_summary"] = copy_summary = window.result["summary"].copy()
                window.analysis.analyze(window.session_path, history=True)
                return
            state["phase"] = "done"
            timer.stop()
            state["elapsed_seconds"] = time.monotonic()-start
            window.close()
        elif state["phase"] == "history" and window.output_path and Path(window.output_path).name.startswith("analysis_"):
            assert window.result["summary"] == state["original_summary"]
            state.pop("original_summary")
            state["phase"] = "done"
            timer.stop()
            window.close()

    timer = QtCore.QTimer()
    timer.timeout.connect(poll)
    timer.start(20)
    app.exec()
    window.analysis.pool.shutdown(wait=True)
    if state["phase"] != "done" and state["failed"] is None:
        state["failed"] = "窗口在验收完成前关闭；扫描按停止流程保留，不能判定该次烟测通过"
    state["worker_stopped"] = not window.io.isRunning()
    if args.case == "close":
        meta = json.loads((Path(window.session_path)/"metadata.json").read_text(encoding="utf-8"))
        state["closed_scan_status"] = meta["status"]
        assert meta["status"] in ("STOPPED", "INTERRUPTED")
    state["passed"] = state["phase"] == "done" and state["failed"] is None and state["worker_stopped"]
    (target/"gui_report.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0 if state["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Qt IO thread, command queue, and background analysis/export pool."""
import copy
from concurrent.futures import ThreadPoolExecutor
import queue
import time
from PySide6.QtCore import QObject, QThread, Signal
from .acquisition import Acquisition
from .export import analyze_session
from .simulator import SimTransport
from .transport import SerialTransport


class IoWorker(QThread):
    event = Signal(str, object)

    def __init__(self):
        super().__init__()
        self.commands = queue.Queue()
        self.host = None
        self.closing_deadline = None
        self.exit_requested = False
        self.reported_disconnect = False

    def submit(self, action, **kwargs):
        self.commands.put((action, kwargs))

    def run(self):
        while True:
            try:
                while not self.commands.empty():
                    action, args = self.commands.get_nowait()
                    if action == "connect":
                        if self.host:
                            self.host.close()
                        transport = SimTransport(**args["options"]) if args["mode"] == "SIMULATION" else SerialTransport(args["port"])
                        self.host = Acquisition(transport, lambda n, v: self.event.emit(n, v))
                        self.host.connect()
                        self.reported_disconnect = False
                        self.event.emit("connection", True)
                    elif action == "start":
                        if hasattr(self.host.transport, "device"):
                            self.host.transport.device.calibration = copy.deepcopy(args["config"]["calibration"])
                            self.host.transport.device.fired.clear()
                            self.host.transport.device.injection_row = 5
                        self.host.start(**args)
                    elif action == "stop" and self.host:
                        self.host.stop()
                    elif action == "clear" and self.host:
                        self.host.clear_fault()
                    elif action == "button" and self.host and hasattr(self.host.transport, "device"):
                        self.host.transport.device.button()
                    elif action == "inject" and self.host and hasattr(self.host.transport, "device"):
                        self.host.transport.device.fault = args["fault"]
                        self.host.transport.device.fired.clear()
                        self.host.transport.device.injection_row = self.host.transport.device.row
                    elif action in ("disconnect", "exit"):
                        self.exit_requested = action == "exit"
                        if self.host and self.host.active:
                            self.host.stop()
                            self.closing_deadline = time.monotonic()+3
                        else:
                            self.closing_deadline = time.monotonic()
                if self.host and self.host.connected:
                    self.host.step()
                if self.host and not self.host.connected and not self.reported_disconnect:
                    self.host.close()  # A failed handshake must release the port for calibration/reconnect.
                    self.reported_disconnect = True
                    self.event.emit("connection", False)
                if self.closing_deadline is not None:
                    if not self.host or not self.host.active or time.monotonic() >= self.closing_deadline:
                        if self.host:
                            self.host.close()
                            self.host = None
                        self.event.emit("connection", False)
                        self.closing_deadline = None
                        if self.exit_requested:
                            return
                time.sleep(.001)
            except Exception as exc:
                self.event.emit("error", str(exc))
                self.event.emit("operation_failed", dict(action=action if 'action' in locals() else "unknown", active=bool(self.host and self.host.active)))
                if self.host and self.host.active:
                    try:
                        self.host.interrupt("INTERRUPTED", "工作线程异常："+str(exc))
                    except Exception:
                        pass
                if self.exit_requested:
                    if self.host:
                        self.host.close()
                    return


class AnalysisWorker(QObject):
    result = Signal(object, str)
    error = Signal(str)
    exported = Signal(str)

    def __init__(self):
        super().__init__()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="重建导出")

    def analyze(self, path, calibration=None, history=False, multi_paths=None, root=None):
        def task():
            try:
                result, folder = analyze_session(path, calibration, history)
                if multi_paths is not None and result["summary"]["transfer_complete"]:
                    from .multi_position import merge_sessions
                    result, folder = merge_sessions([*multi_paths, path], root)
                self.result.emit(result, str(folder))
            except Exception as exc:
                self.error.emit("重建失败："+str(exc))
        self.pool.submit(task)

    def export(self, source, target, result, image=None, session_source=None):
        def task():
            try:
                from pathlib import Path
                import shutil
                from .export import export_result
                from .storage import atomic_json
                target_path = Path(target)
                target_path.mkdir(parents=True, exist_ok=True)
                base = Path(session_source or source)
                if (Path(source)/"multi_position.json").exists():
                    base = Path(source)
                    if target_path.resolve() != base.resolve():
                        shutil.copytree(base/"sources", target_path/"sources", dirs_exist_ok=True)
                        shutil.copy2(base/"multi_position.json", target_path/"multi_position.json")
                if ((Path(source)/"analysis_metadata.json").exists() and target_path.resolve() == base.resolve()
                        and Path(source).resolve() != base.resolve()):
                    raise ValueError("历史分析请导出到新目录，不能把另选标定的分析写回原始扫描目录")
                if target_path.resolve() != base.resolve():
                    for name in ("metadata.json", "raw.csv", "wire.jsonl"):
                        if (base/name).exists():
                            shutil.copy2(base/name, target_path/name)
                if (Path(source)/"analysis_metadata.json").exists() and target_path.resolve() != Path(source).resolve():
                    shutil.copy2(Path(source)/"analysis_metadata.json", target_path/"analysis_metadata.json")
                value = copy.deepcopy(result)
                if image is not None:
                    if not image.save(str(target_path/"preview.png")):
                        raise OSError("PNG保存失败")
                    value["summary"]["preview_status"] = "桌面界面截图，模型比例为mm；端部估计按界面选择"
                export_result(target_path, value)
                self.exported.emit(str(target_path))
            except Exception as exc:
                self.error.emit("导出失败："+str(exc))
        self.pool.submit(task)

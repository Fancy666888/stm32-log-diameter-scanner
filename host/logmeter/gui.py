import copy
from collections import deque
import json
import math
import os
from pathlib import Path
import sys

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets as W
import pyqtgraph as pg
from .config import APP_ROOT, ScanParameters, example_calibration, snapshot, validate_calibration, is_real_trial, is_partial_trial, NEIGHBOR_SOURCE_CHANNELS, with_manual_offset_provenance
from .simulator import SCENARIOS
from .storage import atomic_json
from .workers import IoWorker, AnalysisWorker

pg.setConfigOptions(antialias=True, background="#ffffff", foreground="#374151")
try:
    import pyqtgraph.opengl as gl
except Exception:
    gl = None

QUALITY_TEXT = {"FULL": "全角实测", "INTERPOLATED": "含孤立插值", "INVALID": "无效", "PARTIAL": "部分数据（联调）", "NEIGHBOR_ESTIMATED": "邻路插值"}


def number(value, digits=3):
    return "—" if value is None else f"{value:.{digits}f}"


def button(text, callback, primary=False):
    widget = W.QPushButton(text)
    widget.clicked.connect(callback)
    if primary:
        widget.setObjectName("primary")
    return widget


class CalibrationEditor(W.QDialog):
    def __init__(self, calibration, length, origin, parent=None):
        super().__init__(parent)
        self.setWindowTitle("八路标定管理 · 单位 mm")
        self.resize(870, 540)
        self.length, self.origin = length, origin
        self.calibration = copy.deepcopy(calibration)
        self.id = W.QLineEdit(calibration["calibration_id"])
        self.verified = W.QCheckBox("已实际标定并验证（真实测量需要）")
        self.verified.setChecked(calibration["verified"])
        self.notes = W.QLineEdit(calibration.get("notes", ""))
        self.date = W.QLineEdit(calibration.get("created_utc", ""))
        self.table = W.QTableWidget(8, 6)
        self.table.setHorizontalHeaderLabels(["通道", "H_mm", "offset_mm", "轴向偏移", "验证最小距离", "验证最大距离"])
        self.fields = ["H_mm", "offset_mm", "axial_offset_mm", "validated_min_mm", "validated_max_mm"]
        for row, c in enumerate(calibration["channels"]):
            for col, value in enumerate([c["ch"], *[c[k] for k in self.fields]]):
                item = W.QTableWidgetItem(str(value))
                if col == 0:
                    item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, col, item)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        form = W.QFormLayout()
        form.addRow("标定编号", self.id)
        form.addRow("日期（UTC）", self.date)
        form.addRow("备注", self.notes)
        layout = W.QVBoxLayout(self)
        note = W.QLabel("offset = d_raw − d_reference；PC仅扣除一次：d_corrected = d_raw − offset。\nH是光学基准到旋转轴的距离。第0路靠卡盘；实际光学间距须测量。")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addLayout(form)
        layout.addWidget(self.table)
        layout.addWidget(self.verified)
        controls = W.QHBoxLayout()
        controls.addWidget(button("新建未验证标定", self.new))
        controls.addWidget(button("另存并应用JSON", self.save, True))
        controls.addWidget(button("取消", self.reject))
        layout.addLayout(controls)

    def new(self):
        self.calibration = {}  # All measurement fields below are cleared for a new calibration.
        self.id.setText("MEASURED_001")
        self.verified.setChecked(False)
        self.notes.setText("请填写实际测量值；禁止将模拟示例标为已验证")
        from .storage import utc
        self.date.setText(utc())
        for row in range(8):
            for col in range(1, 6):
                self.table.item(row, col).setText("0")

    def save(self):
        try:
            c = copy.deepcopy(self.calibration)
            previous_channels = {v["ch"]: v for v in c.get("channels", [])}
            c.update(schema_version=1, calibration_id=self.id.text().strip(), verified=self.verified.isChecked(),
                     created_utc=self.date.text().strip(), notes=self.notes.text(),
                     offset_definition="d_raw-d_reference;d_corrected=d_raw-offset", channels=[])
            for row in range(8):
                channel = copy.deepcopy(previous_channels.get(row, {}))
                channel.update(ch=row, **{k: float(self.table.item(row, i+1).text()) for i, k in enumerate(self.fields)})
                c["channels"].append(channel)
            validate_calibration(c, self.length, self.origin, real=c["verified"])
            c = with_manual_offset_provenance(c)
            if c["verified"] and not self.calibration.get("verified"):
                answer = W.QMessageBox.question(self, "确认实际标定", "请仅在已经用实物测得H、剩余偏置、光学间距并验证距离范围后确认。\n这些参数已完成实际标定吗？")
                if answer != W.QMessageBox.StandardButton.Yes:
                    return
            path, _ = W.QFileDialog.getSaveFileName(self, "另存标定", str(APP_ROOT / "calibration.json"), "JSON (*.json)")
            if path:
                atomic_json(path, c)
                self.calibration = c
                self.accept()
        except Exception as exc:
            W.QMessageBox.warning(self, "标定未保存", str(exc))


if gl:
    class SafeGLView(gl.GLViewWidget):
        failed = QtCore.Signal(str)

        def __init__(self):
            super().__init__()
            self.error = None

        def initializeGL(self):
            try:
                super().initializeGL()
            except Exception as exc:
                self.report(str(exc))

        def paintGL(self, *args, **kwargs):
            if self.error:
                return
            try:
                from OpenGL import GL
                # Qt's compositor may leave a subtract blend equation in the
                # shared context; translucent geometry requires normal addition.
                GL.glBlendEquation(GL.GL_FUNC_ADD)
                GL.glDepthMask(GL.GL_TRUE)
                # pyqtgraph 0.13's point sprites use fixed-function texturing.
                # Qt composition can leave GL_REPLACE, which turns colored dots white.
                GL.glActiveTexture(GL.GL_TEXTURE0)
                GL.glTexEnvi(GL.GL_TEXTURE_ENV, GL.GL_TEXTURE_ENV_MODE, GL.GL_MODULATE)
                super().paintGL(*args, **kwargs)
            except Exception as exc:
                self.report(str(exc))

        def report(self, text):
            if not self.error:
                self.error = text
                self.failed.emit(text)


class MainWindow(W.QMainWindow):
    def __init__(self, simulate=False, no_gl=False, results=None):
        super().__init__()
        self.setWindowTitle("木径测量 · 原木直径测量装置 LOG V1")
        self.resize(1440, 930)
        self.setMinimumSize(1080, 720)
        self.calibration = example_calibration()
        self.result = None
        self.multi_paths = []
        self.multi_first = None
        self.pending_multi = False
        self.output_path = self.session_path = None
        self.acquiring = self.reconstructing = self.connected = False
        self.closing = False
        self.host_ready = False
        self.current_mode = "SIMULATION"
        self.latest = [None]*8
        self.counts = [[0, 0] for _ in range(8)]
        self.pending_live = {}
        self.neighbor_samples = {}
        self.pending_progress = None
        self.log_buffer = deque(maxlen=500)
        self.io = IoWorker()
        self.io.event.connect(self.handle_event)
        self.io.finished.connect(self.worker_closed)
        self.analysis = AnalysisWorker()
        self.analysis.result.connect(self.show_result)
        self.analysis.error.connect(self.error)
        self.analysis.exported.connect(self.exported)
        self.build_ui(no_gl)
        self.refresh_timer = QtCore.QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_live)
        self.refresh_timer.start(100)
        self.results.setText(str(Path(results).resolve() if results else APP_ROOT / "results"))
        self.io.start()
        self.refresh_ports()
        self.update_calibration_label()
        if simulate:
            QtCore.QTimer.singleShot(0, self.connect_device)

    def build_ui(self, no_gl):
        root = W.QWidget()
        self.setCentralWidget(root)
        layout = W.QVBoxLayout(root)
        layout.setContentsMargins(16, 12, 16, 10)
        top = W.QHBoxLayout()
        title = W.QLabel("木径测量")
        title.setObjectName("brand")
        top.addWidget(title)
        top.addSpacing(16)
        self.mode = W.QComboBox()
        self.mode.addItem("模拟设备", "SIMULATION")
        self.mode.addItem("真实串口", "REAL")
        self.mode.currentIndexChanged.connect(self.mode_changed)
        top.addWidget(self.mode)
        self.port = W.QComboBox()
        self.port.setMinimumWidth(180)
        top.addWidget(self.port)
        self.refresh_btn = button("刷新串口", self.refresh_ports)
        top.addWidget(self.refresh_btn)
        self.connect_btn = button("连接", self.connect_device, True)
        top.addWidget(self.connect_btn)
        self.disconnect_btn = button("断开", self.disconnect_device)
        top.addWidget(self.disconnect_btn)
        top.addWidget(button("清故障", lambda: self.io.submit("clear")))
        top.addStretch()
        self.device_label = W.QLabel("尚未握手")
        top.addWidget(self.device_label)
        self.device_label.hide()
        top.addWidget(button("设备与数据详情", self.show_details))
        layout.addLayout(top)
        self.banner = W.QLabel("模拟模式 · 示例标定仅用于软件验收，不代表实物精度")
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        layout.addWidget(self.banner)

        splitter = W.QSplitter(QtCore.Qt.Orientation.Horizontal)
        layout.addWidget(splitter, 1)
        left = W.QWidget()
        left_layout = W.QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        self.settings = W.QGroupBox("本轮参数")
        form = W.QFormLayout(self.settings)
        self.identifier = W.QLineEdit("模拟原木001")
        self.length = W.QDoubleSpinBox()
        self.length.setRange(100, 150)
        self.length.setValue(120)
        self.length.setSuffix(" mm")
        self.origin = W.QDoubleSpinBox()
        self.origin.setRange(0, 150)
        self.origin.setValue(25)
        self.origin.setSuffix(" mm")
        self.points = W.QComboBox()
        self.points.addItems(["36", "72", "144"])
        self.points.setCurrentText("72")
        self.repeats = W.QComboBox()
        self.repeats.addItems(["1", "2", "3", "5"])
        self.repeats.setCurrentText("2")
        self.timing = W.QComboBox()
        self.timing.addItems(["33", "66", "100", "200"])
        self.timing.setCurrentText("200")
        self.settle = W.QSpinBox()
        self.settle.setRange(0, 2000)
        self.settle.setValue(100)
        self.speed = W.QSpinBox()
        self.speed.setRange(1000, 30000)
        self.speed.setValue(6000)
        self.trigger = W.QComboBox()
        self.trigger.addItem("立即开始", "NOW")
        self.trigger.addItem("设备实体键", "BUTTON")
        self.trigger.currentIndexChanged.connect(lambda: self.update_enabled() if hasattr(self, 'start_btn') else None)
        self.closure = W.QCheckBox("360°额外测量")
        self.closure.setChecked(True)
        for label, widget in [("原木编号", self.identifier), ("实测木长", self.length), ("第0路距左端", self.origin),
                              ("角度点数", self.points), ("每路重复", self.repeats), ("测距预算 ms", self.timing),
                              ("停稳时间 ms", self.settle), ("速度 mrpm", self.speed), ("开始方式", self.trigger), ("闭合检查", self.closure)]:
            form.addRow(label, widget)
        self.measurement_mode = W.QComboBox()
        self.measurement_mode.addItem("单点：固定位置扫一圈", "SINGLE")
        self.measurement_mode.addItem("多点：手动移位逐圈累计", "MULTI")
        self.measurement_mode.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.measurement_mode.setMinimumContentsLength(10)
        self.axial_shift = W.QDoubleSpinBox()
        self.axial_shift.setRange(-150, 150)
        self.axial_shift.setDecimals(2)
        self.axial_shift.setSuffix(" mm")
        self.axial_shift.setToolTip("相对首次位置的位移，向尾座/远离左端为正；每次输入总位移，不是本次增量。扫描中锁紧丝杠。")
        form.addRow("测量方式", self.measurement_mode)
        form.addRow("相对首位置位移", self.axial_shift)
        self.multi_note = W.QLabel("单点模式：在一个轴向位置完成一圈。")
        self.multi_note.setWordWrap(True)
        form.addRow(self.multi_note)
        form.addRow(button("开始新原木 / 清空多点累计", self.reset_multi))
        self.measurement_mode.currentIndexChanged.connect(self.multi_changed)
        self.axial_shift.valueChanged.connect(self.multi_changed)
        self.neighbor_toggle = W.QCheckBox("第二路：第一、四路均值插值")
        self.neighbor_toggle.setChecked(True)
        self.neighbor_toggle.setToolTip("第二路无实测数据时，按相同角度第一、四路的校正半径均值显示；补值标记为邻路插值，原始数据和尺寸计算不变。")
        form.addRow(self.neighbor_toggle)
        self.neighbor_toggle.hide()
        self.neighbor_toggle.toggled.connect(self.neighbor_changed)
        self.cal_label = W.QLabel()
        self.cal_label.hide()
        self.cal_label.setWordWrap(True)
        form.addRow(self.cal_label)
        cal_row = W.QHBoxLayout()
        cal_row.addWidget(button("加载标定", self.load_calibration))
        cal_row.addWidget(button("新建/编辑", self.edit_calibration))
        form.addRow(cal_row)
        form.addRow(button("纸面标定向导（串口自动采样）", self.calibration_wizard))
        self.estimate = W.QLabel()
        self.estimate.setWordWrap(True)
        form.addRow(self.estimate)
        left_layout.addWidget(self.settings)

        self.sim_group = W.QGroupBox("设备模拟器")
        sim_form = W.QFormLayout(self.sim_group)
        self.shape = W.QComboBox()
        self.shape.addItem("40 mm圆柱", "cylinder")
        self.shape.addItem("偏心圆柱", "eccentric")
        self.shape.addItem("轴向变化椭圆 / 树皮", "bark")
        self.fault = W.QComboBox()
        for text, value in SCENARIOS.items():
            self.fault.addItem(text, value)
        self.sim_speed = W.QComboBox()
        self.sim_speed.addItem("加速验收", .002)
        self.sim_speed.addItem("较慢观察", .05)
        self.sim_speed.addItem("每条0.2秒观察", .2)
        sim_form.addRow("轮廓（连接前选）", self.shape)
        sim_form.addRow("故障场景", self.fault)
        sim_form.addRow("每记录等待", self.sim_speed)
        sim_buttons = W.QHBoxLayout()
        sim_buttons.addWidget(button("应用故障", self.apply_fault))
        sim_buttons.addWidget(button("模拟实体开始键", lambda: self.io.submit("button")))
        sim_form.addRow(sim_buttons)
        left_layout.addWidget(self.sim_group)
        self.start_btn = button("开始完整扫描", self.start_scan, True)
        self.stop_btn = button("停止扫描", lambda: self.io.submit("stop"))
        self.stop_btn.setObjectName("stop")
        folder_group = self.folder_group = W.QGroupBox("文件与历史")
        folder_form = W.QVBoxLayout(folder_group)
        self.results = W.QLineEdit()
        folder_form.addWidget(self.results)
        folder_form.addWidget(button("选择结果根目录", self.choose_results))
        folder_form.addWidget(button("打开历史并重算", self.open_history))
        folder_form.addWidget(button("用另选标定另存分析", self.recalibrate_history))
        self.export_btn = button("导出 CSV / JSON / PLY / PNG", self.export_files)
        self.export_btn.setEnabled(False)
        folder_form.addWidget(self.export_btn)
        folder_form.addWidget(button("打开当前结果目录", self.open_folder))
        left_layout.addWidget(folder_group)
        left_layout.addStretch()
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        scroll.setMinimumWidth(285)
        left_panel = W.QWidget()
        left_panel_layout = W.QVBoxLayout(left_panel)
        left_panel_layout.setContentsMargins(0, 0, 0, 0)
        left_panel_layout.addWidget(scroll, 1)
        left_panel_layout.addWidget(self.start_btn)
        left_panel_layout.addWidget(self.stop_btn)
        splitter.addWidget(left_panel)

        center = W.QWidget()
        center_layout = W.QVBoxLayout(center)
        self.main_result = W.QLabel("— mm")
        self.main_result.setObjectName("diameter")
        center_layout.addWidget(W.QLabel("带皮整根等效直径估计"))
        center_layout.addWidget(self.main_result)
        self.result_note = W.QLabel("等待完整一圈采集和 END 校验。采集中仅显示距离、角度与进度。")
        self.result_note.setWordWrap(True)
        center_layout.addWidget(self.result_note)
        self.result_note.hide()
        view_controls = W.QHBoxLayout()
        self.mesh_toggle = W.QCheckBox("显示网格")
        self.mesh_toggle.setChecked(True)
        self.points_toggle = W.QCheckBox("显示点云")
        self.points_toggle.setChecked(True)
        self.smooth_toggle = W.QCheckBox("平滑曲面（显示估计）")
        self.smooth_toggle.setChecked(True)
        self.smooth_toggle.setToolTip("减轻测距起伏与三角面棱角；原始点云、二维轮廓、尺寸和实测PLY保持原值，缺失区域保留缺口。")
        self.ends_toggle = W.QCheckBox("两端延伸与封端（估计）")
        self.ends_toggle.setToolTip("从首末有数据的截面延伸到所填木长；橙色半透明部分为估计。缺角度保留缺口，原始点与测量尺寸不改变。")
        for widget in (self.mesh_toggle, self.points_toggle, self.ends_toggle, self.smooth_toggle):
            widget.toggled.connect(self.update_3d)
            view_controls.addWidget(widget)
        view_controls.addWidget(button("复位", self.reset_camera))
        center_layout.addLayout(view_controls)
        self.gl_error = W.QLabel()
        self.gl_error.setWordWrap(True)
        self.gl_error.setStyleSheet("color:#b45309")
        center_layout.addWidget(self.gl_error)
        self.glview = None
        self.gl_items = []
        if gl and not no_gl and os.environ.get("QT_QPA_PLATFORM") not in ("offscreen", "minimal"):
            try:
                self.glview = SafeGLView()
                self.glview.setBackgroundColor("#f2f6fa")
                self.glview.failed.connect(self.disable_gl)
                center_layout.addWidget(self.glview, 1)
                self.reset_camera()
                QtCore.QTimer.singleShot(800, self.check_gl)
            except Exception as exc:
                self.disable_gl(str(exc))
        else:
            self.gl_error.setText("三维不可用：已关闭OpenGL或当前图形环境不支持；采集、二维、数值和文件导出可继续。")
            placeholder = W.QLabel("三维视图未启用\n完整采集后可查看右侧实测二维轮廓")
            placeholder.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            center_layout.addWidget(placeholder, 1)
        self.span = W.QLabel("轴向坐标从卡盘侧木材端面起算，单位 mm。模型默认只显示实测覆盖段。")
        self.span.setWordWrap(True)
        center_layout.addWidget(self.span)
        splitter.addWidget(center)

        right = W.QWidget()
        right_layout = W.QVBoxLayout(right)
        right_layout.addWidget(W.QLabel("八路实时距离 · 未扣PC偏置"))
        self.live = W.QTableWidget(8, 4)
        self.live.setHorizontalHeaderLabels(["通道", "距离 mm", "有效比例", "状态"])
        self.live.setColumnHidden(2, True)
        self.live.setColumnHidden(3, True)
        self.live.setMaximumHeight(285)
        self.setup_table(self.live)
        for ch in range(8):
            for col, text in enumerate([str(ch+1), "—", "—", "待采集"]):
                self.live.setItem(ch, col, W.QTableWidgetItem(text))
        right_layout.addWidget(self.live)
        right_layout.addWidget(W.QLabel("截面结果 · 拟合圆仅为参考"))
        self.sections = W.QTableWidget(8, 5)
        self.sections.setHorizontalHeaderLabels(["通道", "z mm", "面积径 mm", "拟合径 mm", "质量"])
        self.sections.setColumnHidden(4, True)
        self.sections.setMaximumHeight(285)
        self.setup_table(self.sections)
        right_layout.addWidget(self.sections)
        self.selected = W.QComboBox()
        for ch in range(8):
            self.selected.addItem(f"第{ch+1}截面（wire ch={ch}）", ch)
        self.selected.currentIndexChanged.connect(self.plot_section)
        self.sections.cellClicked.connect(lambda row, col: self.selected.setCurrentIndex(row))
        line = W.QHBoxLayout()
        line.addWidget(self.selected)
        self.circle_toggle = W.QCheckBox("拟合圆")
        self.circle_toggle.setChecked(True)
        self.circle_toggle.toggled.connect(self.plot_section)
        line.addWidget(self.circle_toggle)
        right_layout.addLayout(line)
        self.plot = pg.PlotWidget()
        self.plot.setAspectLocked(True)
        self.plot.setLabel("bottom", "X", units="mm")
        self.plot.setLabel("left", "Y", units="mm")
        self.plot.showGrid(x=True, y=True, alpha=.2)
        right_layout.addWidget(self.plot, 1)
        self.section_note = W.QLabel("—")
        self.section_note.setWordWrap(True)
        right_layout.addWidget(self.section_note)
        self.section_note.hide()
        splitter.addWidget(right)
        splitter.setSizes([290, 650, 440])

        self.progress = W.QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFormat("尚未开始")
        layout.addWidget(self.progress)
        bottom = W.QHBoxLayout()
        self.status = W.QLabel("未连接")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.angle = W.QLabel("实际角度 —°")
        bottom.addWidget(self.angle)
        self.log_toggle = W.QCheckBox("通信日志")
        bottom.addWidget(self.log_toggle)
        layout.addLayout(bottom)
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(500)
        self.log.setMaximumHeight(135)
        self.log.hide()
        self.log_toggle.toggled.connect(self.log.setVisible)
        layout.addWidget(self.log)
        self.error_label = W.QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color:#b42318")
        layout.addWidget(self.error_label)
        for widget in (self.length, self.origin, self.points, self.repeats, self.timing, self.settle, self.speed, self.closure):
            signal = widget.valueChanged if isinstance(widget, (W.QSpinBox, W.QDoubleSpinBox)) else (widget.toggled if isinstance(widget, W.QCheckBox) else widget.currentTextChanged)
            signal.connect(self.parameter_changed)
        self.mode_changed()
        self.parameter_changed()
        self.multi_changed()
        self.update_enabled()
        self.setStyleSheet("""
            QMainWindow {background:#f7f9fc;} QWidget {font-family:'Microsoft YaHei UI','Segoe UI';font-size:12px;color:#243246;}
            QLabel#brand {font-size:24px;font-weight:700;color:#174c63;} QLabel#diameter {font-size:42px;font-weight:700;color:#0f766e;}
            QLabel#banner {background:#fff3d9;color:#805200;padding:9px;border-radius:6px;}
            QGroupBox {font-weight:600;border:1px solid #dce3eb;border-radius:7px;margin-top:12px;padding-top:14px;}
            QGroupBox::title {subcontrol-origin:margin;left:10px;} QPushButton {padding:7px 10px;background:#fff;border:1px solid #d4dce5;border-radius:5px;}
            QPushButton:hover {background:#edf4f9;} QPushButton#primary {background:#167d89;color:white;border:0;font-weight:600;}
            QPushButton#stop {color:#b42318;border-color:#f3b5ae;} QPushButton:disabled,QPushButton#primary:disabled {color:#9ca6b3;background:#e7edf1;}
            QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox {background:white;padding:4px;border:1px solid #d4dce5;border-radius:4px;}
            QTableWidget {background:white;gridline-color:#e4e9f0;border:1px solid #dce3eb;}
            QHeaderView::section {background:#edf3f7;padding:5px;border:0;} QScrollArea {border:0;}
            QProgressBar {height:21px;text-align:center;border:1px solid #d4dce5;border-radius:5px;background:white;}
            QProgressBar::chunk {background:#b2ddd6;border-radius:4px;} QSplitter::handle {background:#e4eaf0;width:2px;}
        """)

    @staticmethod
    def setup_table(table):
        table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setDefaultSectionSize(25)
        table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)

    def parameters(self):
        return ScanParameters(int(self.points.currentText()), int(self.repeats.currentText()), int(self.timing.currentText()),
                              self.settle.value(), self.speed.value(), int(self.closure.isChecked()), self.trigger.currentData())

    def parameter_changed(self, *args):
        p = self.parameters()
        self.estimate.setText(f"共 {p.expected_rows} 条原始记录；仅测距约 {p.expected_rows*p.timing_ms/1000:.1f} 秒，另加运动/停稳/通信。模拟可加速。")
        self.update_calibration_label()

    def update_calibration_label(self):
        if not hasattr(self, "cal_label"):
            return
        if self.calibration.get("test_only") or self.calibration.get("calibration_procedure", {}).get("test_only"):
            verified = "仅供程序联调 · 含估计/未验证参数 · 仅允许模拟"
        else:
            verified = "已验证" if self.calibration.get("verified") else "未验证 · 仅允许模拟"
        if self.calibration.get("simulation_disabled_channels"):
            verified = "七路模拟专用 · CH1禁用 · 不可用于真实测量"
        if is_real_trial(self.calibration):
            verified = "七路实物联调 · CH1禁用 · 精度未验证"
        if is_partial_trial(self.calibration):
            verified = "实物联调 · 按可用通道重建 · 精度未验证"
        if self.neighbor_toggle.isChecked() and (is_real_trial(self.calibration) or self.calibration.get('simulation_disabled_channels')):
            verified = "实物标定 · 第二路邻路插值 · 精度待验证" if is_real_trial(self.calibration) else "模拟标定 · 第二路邻路插值"
        self.cal_label.setText(f'标定：{self.calibration["calibration_id"]}\n{verified}')
        changes = self.calibration.get("manual_offset_adjustments", [])
        if changes:
            self.cal_label.setText(self.cal_label.text()+"\n手动offset："+", ".join(f"CH{v['ch']+1}" for v in changes))
        try:
            z = validate_calibration(self.calibration, self.length.value(), self.effective_origin())
            if hasattr(self, "span"):
                self.span.setText(f"实测覆盖 z={z[0]:g}～{z[-1]:g} mm（跨度{z[-1]-z[0]:g} mm）；左端{z[0]:g}、右端{self.length.value()-z[-1]:g} mm采用最近截面恒定外推。")
        except ValueError as exc:
            self.cal_label.setText(self.cal_label.text()+"\n"+str(exc))

    def mode_changed(self, *args):
        if not hasattr(self, "sim_group"):
            return
        real = self.mode.currentData() == "REAL"
        self.sim_group.setVisible(not real)
        self.port.setEnabled(real)
        self.banner.setText("真实模式 · 须LOG V1握手及实际角度反馈；可用通道试运行须配套固件和实测联调标定；精度待验证" if real else "模拟模式 · 示例标定仅用于软件验收，不代表实物精度")

    def show_details(self):
        """Modeless diagnostics keep main-window STOP available during acquisition."""
        dialog = W.QDialog(self)
        dialog.setWindowTitle('设备与数据详情')
        dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.resize(760, 620)
        layout = W.QVBoxLayout(dialog)
        text = W.QPlainTextEdit()
        text.setReadOnly(True)
        layout.addWidget(text)
        neighbor = W.QCheckBox(self.neighbor_toggle.text())
        neighbor.setChecked(self.neighbor_toggle.isChecked())
        neighbor.toggled.connect(self.neighbor_toggle.setChecked)
        layout.addWidget(neighbor)
        layout.addWidget(button('关闭', dialog.close))

        def refresh():
            neighbor.setEnabled(self.neighbor_toggle.isEnabled())
            rows = []
            for ch in range(self.live.rowCount()):
                values = [self.live.item(ch, col).text() if self.live.item(ch, col) else '—' for col in range(4)]
                rows.append(' | '.join(values))
            sections = []
            for row in range(self.sections.rowCount()):
                values = [self.sections.item(row, col).text() if self.sections.item(row, col) else '—' for col in range(5)]
                sections.append(' | '.join(values))
            value = '\n\n'.join((self.device_label.text(), self.status.text(), self.cal_label.text(),
                                    '通道 | 距离mm | 有效比例 | 状态\n'+'\n'.join(rows),
                                    '截面 | z mm | 面积径mm | 拟合径mm | 质量\n'+'\n'.join(sections),
                                    self.result_note.text(), self.section_note.text()))
            if text.toPlainText() != value:
                text.setPlainText(value)

        refresh()
        timer = QtCore.QTimer(dialog)
        timer.timeout.connect(refresh)
        timer.start(300)
        self.device_details = dialog
        self.device_details_text = text
        dialog.show()

    def refresh_ports(self):
        from serial.tools import list_ports
        selected = self.port.currentData()
        self.port.clear()
        for port in list_ports.comports():
            self.port.addItem(f"{port.device} · {port.description}", port.device)
        if not self.port.count():
            self.port.addItem("未发现串口", None)
        index = self.port.findData(selected)
        if index >= 0:
            self.port.setCurrentIndex(index)

    def connect_device(self):
        mode = self.mode.currentData()
        if mode == "REAL" and self.port.currentData() is None:
            self.error("未发现串口，请连接适配器并刷新")
            return
        self.current_mode = mode
        self.error_label.clear()
        self.connect_btn.setEnabled(False)
        self.io.submit("connect", mode=mode, port=self.port.currentData(),
                       options=dict(shape=self.shape.currentData(), fault=self.fault.currentData(), speed=self.sim_speed.currentData()))

    def disconnect_device(self):
        self.io.submit("disconnect")

    def reset_multi(self):
        self.multi_paths.clear()
        self.multi_first = None
        self.axial_shift.setValue(0)
        self.clear_result()
        self.multi_changed()

    def multi_changed(self, *args):
        multi = self.measurement_mode.currentData() == "MULTI"
        self.axial_shift.setEnabled(multi)
        self.origin.setEnabled(not (multi and self.multi_paths))
        self.multi_note.setText((f"已累计 {len(self.multi_paths)} 个位置。输入相对首位置总位移，再开始下一圈。保持原木夹持和起始朝向不变。"
                                if multi else "单点模式：在一个轴向位置完成一圈。"))
        if hasattr(self, "cal_label"):
            self.update_calibration_label()
        if hasattr(self, "start_btn"):
            self.update_enabled()

    def effective_origin(self):
        if self.measurement_mode.currentData() == "MULTI":
            return (self.multi_first["board_origin_mm"] if self.multi_first else self.origin.value()) + self.axial_shift.value()
        return self.origin.value()

    def start_scan(self):
        try:
            multi = self.measurement_mode.currentData() == "MULTI"
            if multi and not self.multi_paths and self.axial_shift.value() != 0:
                raise ValueError("首位置请将相对位移设为0，并填写第0路距左端的实测位置")
            conf = snapshot(self.calibration, self.parameters(), self.length.value(), self.effective_origin(), self.identifier.text(), self.current_mode)
            if multi and self.multi_first:
                from .multi_position import check_compatible
                check_compatible(self.multi_first, conf)
            conf.update(measurement_mode="MULTI" if multi else "SINGLE",
                        axial_shift_mm=self.axial_shift.value() if multi else 0)
            self.pending_multi = multi
            if multi and self.multi_first is None:
                self.multi_first = copy.deepcopy(conf)
            self.mode_changed()
            self.clear_result()
            self.error_label.clear()
            self.counts = [[0, 0] for _ in range(8)]
            self.pending_live.clear()
            self.neighbor_samples.clear()
            self.pending_progress = None
            for ch in range(8):
                for col, text in enumerate([str(ch+1), "—", "—", "待采集"]):
                    self.live.setItem(ch, col, W.QTableWidgetItem(text))
            self.session_path = self.output_path = None
            self.acquiring = True
            self.update_enabled()
            self.io.submit("start", root=self.results.text(), config=conf)
        except Exception as exc:
            self.error(str(exc))

    def apply_fault(self):
        self.io.submit("inject", fault=self.fault.currentData())

    def load_calibration(self):
        path, _ = W.QFileDialog.getOpenFileName(self, "加载八路标定JSON", str(APP_ROOT), "JSON (*.json)")
        if path:
            try:
                cal = json.loads(Path(path).read_text(encoding="utf-8-sig"))
                if cal.get("record_type") == "PAPER_OFFSET_RECORD":
                    raise ValueError("这是纸面偏差记录。八路数据齐全后，在纸面向导中勾选生成完整尺寸标定，再加载或应用；缺路记录不能放行完整扫描。")
                validate_calibration(cal, self.length.value(), self.origin.value())
                self.calibration = with_manual_offset_provenance(cal)
                self.update_calibration_label()
                self.update_enabled()
            except Exception as exc:
                self.error("标定加载失败："+str(exc))

    def edit_calibration(self):
        dialog = CalibrationEditor(self.calibration, self.length.value(), self.origin.value(), self)
        if dialog.exec() == W.QDialog.DialogCode.Accepted:
            self.calibration = dialog.calibration
            self.update_calibration_label()
            self.update_enabled()

    def calibration_wizard(self):
        from .calibration_wizard import CalibrationWizard
        if self.connected:
            W.QMessageBox.information(self, "请先断开主窗口连接", "纸面标定会独立读取串口。请先点击主窗口“断开”，并关闭其他占用同一端口的串口助手，再打开向导。")
            return
        dialog = CalibrationWizard(self.length.value(), self.origin.value(),
                                   practice=False, parent=self)
        if (is_real_trial(self.calibration) or self.calibration.get('verified') or
                self.calibration.get('calibration_procedure', {}).get('source_mode') == 'REAL'):
            dialog.height.setValue(self.calibration['channels'][0]['H_mm'])
        if dialog.exec() == W.QDialog.DialogCode.Accepted:
            if dialog.calibration is not None:
                self.calibration = dialog.calibration
                self.update_calibration_label()
                self.update_enabled()
            self.status.setText("纸面标定结果已保存：" + dialog.saved_path)

    def choose_results(self):
        path = W.QFileDialog.getExistingDirectory(self, "选择结果根目录", self.results.text())
        if path:
            self.results.setText(path)

    def open_history(self):
        path = W.QFileDialog.getExistingDirectory(self, "选择含metadata.json和raw.csv的历史目录", self.results.text())
        if path:
            self.pending_multi = False
            self.session_path = path
            self.clear_result()
            self.reconstructing = True
            self.banner.setText("历史回放模式 · 使用该轮标定快照离线重算；中断扫描保留中断标记")
            self.analysis.analyze(path, history=True)
            self.update_enabled()

    def recalibrate_history(self):
        if not self.session_path:
            self.error("请先打开一个历史扫描目录")
            return
        path, _ = W.QFileDialog.getOpenFileName(self, "另选标定另存分析，不覆盖原始快照", str(APP_ROOT), "JSON (*.json)")
        if path:
            try:
                calibration = json.loads(Path(path).read_text(encoding="utf-8-sig"))
                self.reconstructing = True
                self.analysis.analyze(self.session_path, calibration=calibration, history=True)
                self.update_enabled()
            except Exception as exc:
                self.error(str(exc))

    def open_folder(self):
        if self.output_path or self.session_path:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self.output_path or self.session_path)))

    def export_files(self):
        if not self.result:
            return
        path = W.QFileDialog.getExistingDirectory(self, "选择导出目录", str(self.output_path or self.results.text()))
        if path:
            self.analysis.export(self.output_path, path, self.result, self.capture_preview(), self.session_path)
            self.status.setText("后台导出中…")

    def exported(self, path):
        self.status.setText("已导出："+path)

    def error(self, text):
        self.error_label.setText(str(text))
        self.log.appendPlainText("错误："+str(text))
        # UI-side start validation can fail before a session is emitted.
        if self.acquiring and self.session_path is None:
            self.acquiring = False
        if str(text).startswith("重建失败"):
            self.reconstructing = False
        if not self.connected:
            self.connect_btn.setEnabled(True)
        self.update_enabled()

    @QtCore.Slot(str, object)
    def handle_event(self, name, value):
        if name == "connection":
            self.connected = bool(value)
            if not value:
                self.host_ready = False
                self.acquiring = False
                self.device_label.setText("已断开")
                self.status.setText("已断开")
            self.update_enabled()
        elif name == "device":
            mask = value["channel_mask"]
            self.device_label.setText(f'{value["device_id"]} / 固件 {value["firmware"]} / 在线 {mask.bit_count()}/8')
        elif name == "status":
            self.status.setText(value["text"])
            self.host_ready = value["ready"]
            if value["state"] in ("HANDSHAKE_FAILED", "INTERRUPTED", "STORAGE_ERROR"):
                self.host_ready = False
            self.update_enabled()
        elif name == "error":
            self.error(value)
        elif name == "operation_failed":
            if value["action"] == "start" and not value["active"]:
                self.acquiring = False
            if value["action"] == "connect":
                self.connected = self.host_ready = False
            self.update_enabled()
        elif name == "log":
            prefix = "发" if value["direction"] == "pc_to_mcu" else "收"
            self.log_buffer.append(prefix+" "+value["wire"]+(" ["+value["error"]+"]" if value.get("error") else ""))
        elif name == "session":
            self.session_path = self.output_path = value["path"]
            self.acquiring = True
            self.update_enabled()
        elif name == "data":
            r = value["record"]
            ch = r["ch"]
            cal = self.calibration["channels"][ch]
            valid = (r["quality"] == 0 and cal["validated_min_mm"] <= r["d_raw_mm"] <= cal["validated_max_mm"]
                     and cal["H_mm"]-r["d_raw_mm"]+cal["offset_mm"] > 0
                     and abs(r["actual_mdeg"]-r["target_mdeg"]) <= 500)
            self.counts[ch][0] += int(valid)
            self.counts[ch][1] += 1
            text = "有效" if valid else "无效（quality="+str(r["quality"])+"）"
            self.pending_live[ch] = [str(ch+1), str(r["d_raw_mm"]), f"{self.counts[ch][0]/self.counts[ch][1]:.0%}", text]
            if self.neighbor_toggle.isChecked():
                key = (r['k'], r['rep'])
                pair = self.neighbor_samples.setdefault(key, {})
                if ch == 1:
                    pair[1] = r if valid and not is_real_trial(self.calibration) else None
                if ch in NEIGHBOR_SOURCE_CHANNELS:
                    pair[ch] = r if valid else None
                    if not pair.get(1):
                        self.pending_live[1] = ['2', '—', '—', '等待邻路']
                        a, b = [pair.get(i) for i in NEIGHBOR_SOURCE_CHANNELS]
                        if a and b and abs(a['actual_mdeg']-b['actual_mdeg']) <= 500:
                            self.pending_live[1] = ['2', number((a['d_raw_mm']+b['d_raw_mm'])/2, 1), '—', '邻路插值']
                elif ch == 1 and (is_real_trial(self.calibration) or not valid):
                    self.pending_live[1] = ['2', '—', '—', '等待邻路']
            self.pending_progress = value
        elif name == "finished":
            self.acquiring = False
            self.session_path = self.output_path = value["path"]
            # Interrupted scans remain diagnostic; the same analyzer enforces null whole results.
            self.refresh_live()
            if not self.closing:
                self.reconstructing = True
                self.analysis.analyze(value["path"], multi_paths=list(self.multi_paths) if self.pending_multi else None,
                                      root=self.results.text())
            self.update_enabled()

    def refresh_live(self):
        # Acquisition still emits and persists every row. Only painting is coalesced.
        for ch, values in self.pending_live.items():
            for col, text in enumerate(values):
                self.live.setItem(ch, col, W.QTableWidgetItem(text))
        self.pending_live.clear()
        if self.pending_progress:
            value = self.pending_progress
            self.angle.setText(f'实际角度 {value["record"]["actual_mdeg"]/1000:.3f}°')
            self.progress.setValue(round(value["count"] / value["expected"]*1000))
            self.progress.setFormat(f'{value["count"]}/{value["expected"]} 唯一记录 · %p%')
            self.pending_progress = None
        if self.log_buffer:
            lines = list(self.log_buffer)
            self.log_buffer.clear()
            self.log.appendPlainText("\n".join(lines))

    def update_enabled(self):
        busy = self.acquiring or self.reconstructing or self.closing
        self.settings.setEnabled(not busy)
        self.results.setEnabled(not busy)
        allowed = True
        try:
            validate_calibration(self.calibration, self.length.value(), self.effective_origin(), self.current_mode == "REAL")
        except (ValueError, KeyError):
            allowed = False
        self.start_btn.setEnabled(self.host_ready and not busy and allowed)
        self.start_btn.setText('进入待命（等待PA0开始键）' if self.trigger.currentData() == 'BUTTON' else '开始完整扫描')
        self.stop_btn.setEnabled(self.connected)
        self.mode.setEnabled(not self.connected and not busy)
        self.connect_btn.setEnabled(not self.connected and not busy)
        self.disconnect_btn.setEnabled(self.connected and not self.closing)
        self.shape.setEnabled(not self.connected)
        self.sim_speed.setEnabled(not self.connected)
        self.export_btn.setEnabled(self.result is not None and not busy)
        self.folder_group.setEnabled(not busy)

    def clear_result(self):
        self.result = None
        self.main_result.setText("— mm")
        self.result_note.setText("等待本轮结束后计算；不会用上一轮结果冒充本轮结果。")
        self.sections.clearContents()
        self.plot.clear()
        self.progress.setValue(0)
        self.export_btn.setEnabled(False)
        self.update_3d()

    @QtCore.Slot(object, str)
    def show_result(self, result, path):
        if self.closing:
            self.reconstructing = False
            return
        if self.pending_multi and result["summary"].get("multi_position"):
            if self.session_path not in self.multi_paths:
                self.multi_paths.append(self.session_path)
            self.multi_changed()
        self.pending_multi = False
        self.result = result
        self.output_path = path
        self.reconstructing = False
        summary = result["summary"]
        self.main_result.setText(number(summary["d_eq_mm"])+" mm" if summary["result_valid"] else
                                 (number(summary["test_d_eq_mm"])+" mm（模拟估算）" if summary.get("test_flow_passed") else "无法计算"))
        self.result_note.setText(("传输完整；" if summary["transfer_complete"] else "中断/传输不完整；")+
                                ("八截面质量通过。" if summary["result_valid"] else "仅供诊断，不能输出有效整根尺寸。")+
                                f' 整根估计体积 {number(summary["v_est_mm3"])} mm³。\n'+summary["end_assumption"])
        if summary.get("test_only"):
            self.result_note.setText("程序联调测试 · 含估计标定，数值不可用于真实尺寸验收。\n" + self.result_note.text())
            self.result_note.setMinimumHeight(self.result_note.fontMetrics().lineSpacing()*3 + 8)
        else:
            self.result_note.setMinimumHeight(0)
        if summary.get("simulation_disabled_channels"):
            self.result_note.setText(("七路模拟流程通过；CH1禁用。" if summary.get("test_flow_passed") else "七路模拟流程未通过。") + "\n" + summary["test_axial_assumption"] + "；不代表真实尺寸或八路合格。")
            self.result_note.setMinimumHeight(self.result_note.fontMetrics().lineSpacing()*4 + 8)
        if summary.get("trial_only"):
            count = len(summary.get("available_channels", []))
            self.main_result.setText(number(summary["trial_d_eq_mm"])+" mm（联调估算）" if summary["trial_d_eq_mm"] is not None else f"已重建 {count} 路 / {len(result['points'])} 点")
            self.result_note.setText(f"已使用 {count} 路、{len(result['points'])} 点；" + ("采集完整。" if summary["transfer_complete"] else "采集未完整，显示已收到数据。") + summary["measurement_notice"] + "。\n" + summary["trial_axial_assumption"])
            self.result_note.setMinimumHeight(self.result_note.fontMetrics().lineSpacing()*4 + 8)
        self.span.setText(f'实测跨度 {summary["measured_span_mm"]:g} mm；左端外推 {summary["left_estimated_mm"]:g} mm；右端外推 {summary["right_estimated_mm"]:g} mm。模型保留主轴坐标与偏心。')
        if summary.get("trial_only") and result["points"]:
            actual_z = [p["z_mm"] for p in result["points"]]
            self.span.setText(f'本轮有数据的轴向范围 {min(actual_z):g}～{max(actual_z):g} mm（跨度{max(actual_z)-min(actual_z):g} mm）。'
                              f'勾选“两端延伸”可显示全长{summary["length_mm"]:g} mm；橙色半透明部分为估计。')
        if summary.get("multi_position"):
            if not (summary['result_valid'] or summary.get('trial_d_eq_mm') is not None or summary.get('test_d_eq_mm') is not None):
                self.main_result.setText(f"{summary['position_count']} 个位置 · {len(result['points'])} 点")
            self.result_note.setText(f"{summary['position_count']} 个位置 · {len(result['points'])} 点。" + summary['multi_notice'] +
                                     summary.get('measurement_notice', ''))
            self.span.setText(f"合并轴向范围跨度 {summary['measured_span_mm']:g} mm；各位置原始数据在 sources 子目录。")
            self.session_path = path
        self.base_result_note = self.result_note.text()
        self.render_sections()
        self.plot_section()
        self.update_3d()
        self.reset_camera()
        self.status.setText("重建完成："+str(path))
        self.update_enabled()
        QtCore.QTimer.singleShot(350, self.save_preview)

    def display_result(self):
        if self.result is None:
            return None
        if self.neighbor_toggle.isChecked():
            from .geometry import neighbor_channel_preview
            return neighbor_channel_preview(self.result)
        return self.result

    def neighbor_changed(self, *args):
        self.update_calibration_label()
        if self.result is not None:
            self.render_sections()
            self.plot_section()
            self.update_3d()

    def render_sections(self):
        displayed = self.display_result()
        if displayed is None:
            return
        summary = displayed['summary']
        self.result_note.setText(getattr(self, 'base_result_note', self.result_note.text()))
        selected = self.selected.currentData()
        self.sections.setRowCount(len(summary["sections"]))
        self.selected.blockSignals(True)
        self.selected.clear()
        for s in summary["sections"]:
            label = (f"位置{s['source_scan']+1} / CH{s['source_channel']} / z={s['z']:g}" if summary.get('multi_position')
                     else f"第{s['ch']+1}截面（wire ch={s['ch']}）")
            self.selected.addItem(label, s['ch'])
        self.selected.blockSignals(False)
        for row, s in enumerate(summary["sections"]):
            for col, text in enumerate([(f"P{s['source_scan']+1}/CH{s['source_channel']}" if summary.get("multi_position") else str(row+1)), number(s["z"], 1), number(s["d_area_mm"]), number(s["d_fit_mm"]), QUALITY_TEXT[s["quality"]]]):
                self.sections.setItem(row, col, W.QTableWidgetItem(text))
        index = self.selected.findData(selected)
        self.selected.blockSignals(True)
        self.selected.setCurrentIndex(max(0, index))
        self.selected.blockSignals(False)
        count = summary.get('neighbor_estimated_point_count', 0)
        if count:
            original = self.result['summary']
            prefix = f"{original['position_count']} 个位置；" if original.get('multi_position') else ''
            self.result_note.setText(prefix + f"第二路采用第一、四路同角度均值，已补齐{count}点（邻路插值）。"
                                     "尺寸使用实测轮廓计算；当前标定精度待验证。")

    def save_preview(self):
        if self.result and self.output_path and not self.acquiring and not self.closing:
            self.analysis.export(self.output_path, self.output_path, self.result, self.capture_preview(), self.session_path)

    def capture_preview(self):
        if self.result:
            self.result['summary']['display_neighbor_interpolation'] = dict(enabled=self.neighbor_toggle.isChecked(),
                source_channels=list(NEIGHBOR_SOURCE_CHANNELS), target_channel=1, affects_measurements=False,
                method='mean_corrected_radius_same_k', notice='第二路为邻路插值；非该路传感器实测')
            self.result['summary']['display_smoothing'] = dict(enabled=self.smooth_toggle.isChecked(),
                method='angular_axial_2passes_polar_subdivision', affects_measurements=False,
                notice='仅显示估计；点云、二维、CSV/PLY和尺寸使用原始重建')
        image = self.grab().toImage()
        # QOpenGLWidget backing textures can be stale when QWidget.grab composites them.
        # Read this app's GL framebuffer explicitly for the corresponding screenshot region.
        if self.glview and self.glview.isVisible() and self.glview.context() and self.glview.context().isValid():
            self.glview.grabFramebuffer()  # Refresh after QWidget's composition pass.
            framebuffer = self.glview.grabFramebuffer()
            if not framebuffer.isNull():
                painter = QtGui.QPainter(image)
                painter.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_Source)
                position = self.glview.mapTo(self, QtCore.QPoint(0, 0))
                painter.drawImage(QtCore.QRect(position, self.glview.size()), framebuffer.convertToFormat(QtGui.QImage.Format.Format_RGB888))
                painter.end()
        return image

    def plot_section(self, *args):
        self.plot.clear()
        if not self.result:
            return
        ch = self.selected.currentData()
        if ch is None:
            return
        displayed = self.display_result()
        points = [p for p in displayed["points"] if p["ch"] == ch]
        s = displayed["summary"]["sections"][ch]
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#a9b5c4", style=QtCore.Qt.PenStyle.DashLine)))
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=90, pen=pg.mkPen("#a9b5c4", style=QtCore.Qt.PenStyle.DashLine)))
        # Draw only consecutive segments; invalid missing arcs remain open.
        lookup = {p["k"]: p for p in points}
        for p in points:
            nextp = lookup.get((p["k"]+1) % s["total_bins"])
            if nextp:
                interpolated = p["point_source"] != "MEASURED" or nextp["point_source"] != "MEASURED"
                self.plot.plot([p["x_mm"], nextp["x_mm"]], [p["y_mm"], nextp["y_mm"]],
                               pen=pg.mkPen("#d18a13" if interpolated else "#168b88", width=2))
        for source, color, symbol in (("MEASURED", "#168b88", "o"), ("INTERPOLATED", "#d18a13", "t"), ("NEIGHBOR_ESTIMATED", "#d18a13", "t")):
            group = [p for p in points if p["point_source"] == source]
            if group:
                self.plot.plot([p["x_mm"] for p in group], [p["y_mm"] for p in group], pen=None, symbol=symbol, symbolSize=5, symbolBrush=color, symbolPen=None)
        if self.circle_toggle.isChecked() and s["d_fit_mm"] is not None:
            angle = np.linspace(0, 2*math.pi, 181)
            radius = s["d_fit_mm"]/2
            self.plot.plot(s["cx_mm"]+radius*np.cos(angle), s["cy_mm"]+radius*np.sin(angle), pen=pg.mkPen("#a88bb4", style=QtCore.Qt.PenStyle.DashLine))
            self.plot.plot([s["cx_mm"]], [s["cy_mm"]], symbol="+", symbolPen="#825d93", pen=None)
        self.section_note.setText(f'{QUALITY_TEXT[s["quality"]]}；实测 {s["valid_bins"]}/{s["total_bins"]}；插值 {s["interpolated_bins"]}\n面积 {number(s["area_mm2"])} mm²；拟合中心 ({number(s["cx_mm"])}, {number(s["cy_mm"])}) mm；RMS {number(s["fit_rms_mm"])} mm\n'+"；".join(s["errors"]))

    def check_gl(self):
        if self.glview and (not self.glview.context() or not self.glview.context().isValid()):
            self.disable_gl("OpenGL上下文创建失败")

    def disable_gl(self, text):
        self.gl_error.setText("三维渲染不可用："+text+"。二维、采集和文件导出仍可用；可用 --no-gl 启动。")
        if self.glview:
            self.glview.hide()
        if self.result:
            self.result["summary"]["preview_status"] = "OpenGL不可用："+text+"；可导出二维和结果截图"

    def reset_camera(self):
        if self.glview:
            center = QtGui.QVector3D(0, 0, 60)
            self.glview.setCameraPosition(pos=center, distance=190, elevation=18, azimuth=35)

    def update_3d(self, *args):
        if not self.glview:
            return
        try:
            for item in self.gl_items:
                self.glview.removeItem(item)
            self.gl_items.clear()
            if not self.result:
                return
            def add(item):
                self.glview.addItem(item)
                self.gl_items.append(item)
            displayed = self.display_result()
            points = displayed["points"]
            vertices = np.array([[p["x_mm"], p["y_mm"], p["z_mm"]] for p in points], dtype=float).reshape((-1,3))
            if len(points) and self.points_toggle.isChecked():
                add(gl.GLScatterPlotItem(pos=vertices, color=(.12,.12,.12,1), size=5, pxMode=True, glOptions="opaque"))
            faces = displayed["faces"]
            if faces and self.mesh_toggle.isChecked():
                if self.smooth_toggle.isChecked():
                    from .geometry import smooth_display_mesh
                    mesh_vertices, mesh_faces = smooth_display_mesh(displayed)
                else:
                    mesh_vertices, mesh_faces = vertices, np.asarray(faces, dtype=np.uint32)
                add(gl.GLMeshItem(vertexes=mesh_vertices, faces=mesh_faces, color=(.27,.65,.65,1),
                                  smooth=self.smooth_toggle.isChecked(), shader="shaded", drawEdges=False, glOptions="opaque"))
            length = self.result["summary"]["length_mm"]
            add(gl.GLLinePlotItem(pos=np.array([[0,0,0],[0,0,length]]), color=(.4,.45,.55,1), width=1.5))
            for endpoint, color in (([25,0,0], (1,.3,.3,1)), ([0,25,0], (.2,.7,.3,1))):
                add(gl.GLLinePlotItem(pos=np.array([[0,0,0], endpoint]), color=color, width=2))
            if self.ends_toggle.isChecked():
                from .geometry import estimated_end_meshes
                for end in estimated_end_meshes(displayed):
                    add(gl.GLMeshItem(vertexes=end["vertexes"], faces=end["faces"],
                                      color=(.9,.62,.2,.3), smooth=False, shader="shaded", glOptions="translucent"))
        except Exception as exc:
            self.disable_gl(str(exc))

    def closeEvent(self, event):
        if self.closing and not self.io.isRunning():
            self.analysis.pool.shutdown(wait=False)
            event.accept()
            return
        event.ignore()
        if not self.closing:
            self.closing = True
            self.status.setText("正在停止设备并保留数据，随后关闭…")
            self.update_enabled()
            self.io.submit("exit")

    def worker_closed(self):
        if self.closing:
            self.close()


def launch(simulate=False, no_gl=False, results=None, calibration=None, real=False):
    app = W.QApplication.instance() or W.QApplication(sys.argv[:1])
    app.setApplicationName("原木直径测量")
    app.setOrganizationName("课设")
    window = MainWindow(simulate, no_gl, results)
    if calibration is not None:
        validate_calibration(calibration, window.length.value(), window.origin.value())
        window.calibration = with_manual_offset_provenance(calibration)
        window.update_calibration_label()
    if real:
        window.mode.setCurrentIndex(window.mode.findData("REAL"))
        window.current_mode = "REAL"
        window.identifier.setText("实物联调原木001" if is_real_trial(window.calibration) else "原木001")
        window.update_enabled()
    window.show()
    return app.exec()

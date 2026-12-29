"""Paper calibration: one reference distance, serial capture, repeat, mean bias."""
from pathlib import Path
from statistics import fmean
from PySide6 import QtCore, QtWidgets as W
from serial.tools import list_ports
from .calibration import AXIAL_OFFSETS_MM, AXIAL_PITCH_MM, paper_results, test_calibration_channels
from .calibration_capture import PaperCapture
from .config import APP_ROOT, EXAMPLES, OFFSET_DEFINITION, validate_calibration
from .storage import atomic_json, utc


class CalibrationWizard(W.QWizard):
    def __init__(self, length, origin, practice=False, parent=None, results=None):
        super().__init__(parent)
        self.length, self.origin = length, origin
        self.calibration = self.saved_path = None
        self.batches = []
        self.worker = None
        self.close_pending = False
        self.cancel_requested = False
        self.capture_error = False
        self.results = Path(results) if results else APP_ROOT/'calibration_records'
        self.setWindowTitle("纸面多距离标定 · 自动串口采样")
        self.setWizardStyle(W.QWizard.WizardStyle.ModernStyle)
        self.resize(1160, 780)
        self.setButtonText(W.QWizard.WizardButton.NextButton, "计算平均偏差")
        self.setButtonText(W.QWizard.WizardButton.BackButton, "返回继续采样")
        self.setButtonText(W.QWizard.WizardButton.FinishButton, "保存标定结果")
        self.setButtonText(W.QWizard.WizardButton.CancelButton, "关闭")
        page, layout = self.page_layout("1. 输入纸面距离，采样后换一个距离继续")
        note = W.QLabel("先拿掉木头，让平整纸面与传感器板平行并正对传感器，保证八路到纸面的真实距离相同。\n"
                        f"每换一个位置，只输入一次真实距离，采样期间保持纸面不动。固定通道间距{AXIAL_PITCH_MM:g} mm，跨度{AXIAL_OFFSETS_MM[-1]:g} mm。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.controls = W.QWidget()
        form = W.QFormLayout(self.controls)
        self.source = W.QComboBox()
        self.source.addItem("真实串口 · 纸面标定", "REAL")
        self.source.addItem("模拟练习 · 结果仅模拟", "SIMULATION")
        self.source.setCurrentIndex(int(practice))
        form.addRow("数据来源", self.source)
        self.firmware = W.QComboBox()
        self.firmware.addItem("现用LOG固件 · 115200 · 起始0°采样后停止", "LOG_V1")
        self.firmware.addItem("旧连续文本测距程序 · 9600 · 只读串口", "TEXT")
        form.addRow("单片机程序", self.firmware)
        connection = W.QHBoxLayout()
        self.port = W.QComboBox()
        connection.addWidget(self.port, 1)
        refresh = W.QPushButton("刷新串口")
        refresh.clicked.connect(self.refresh_ports)
        connection.addWidget(refresh)
        self.baud = W.QComboBox()
        self.baud.addItems(["9600", "115200"])
        self.baud.setCurrentText("115200")
        self.firmware.currentIndexChanged.connect(self.firmware_changed)
        connection.addWidget(W.QLabel("波特率"))
        connection.addWidget(self.baud)
        form.addRow("串口", connection)
        capture = W.QHBoxLayout()
        self.reference = W.QDoubleSpinBox()
        self.reference.setDecimals(2)
        self.reference.setRange(1, 2000)
        self.reference.setValue(60)
        self.reference.setSuffix(" mm")
        capture.addWidget(self.reference)
        self.count = W.QSpinBox()
        self.count.setRange(3, 100)
        self.count.setValue(20)
        capture.addWidget(W.QLabel("每路采样次数"))
        capture.addWidget(self.count)
        self.capture_btn = W.QPushButton("采集这个距离")
        self.capture_btn.clicked.connect(self.start_capture)
        capture.addWidget(self.capture_btn)
        form.addRow("纸面真实距离（八路共用）", capture)
        layout.addWidget(self.controls)
        self.stop_btn = W.QPushButton("取消本次采样（保留原始日志）")
        self.stop_btn.clicked.connect(self.stop_capture)
        self.stop_btn.setEnabled(False)
        layout.addWidget(self.stop_btn)
        self.status = W.QLabel("当前固件选择115200；先断开主窗口和串口助手，纸面保持静止，再点击采样。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.live = self.table(["通道", "固定轴向位置 mm", "已收条数", "本次读数均值 mm", "状态"], 8)
        self.live.setMinimumHeight(235)
        for ch in range(8):
            self.set_row(self.live, ch, [ch, AXIAL_OFFSETS_MM[ch], 0, "—", "待采样"])
        layout.addWidget(self.live)
        self.positions = self.table(["纸面真实 mm"]+[f"CH{ch}均值" for ch in range(8)], 0)
        self.positions.setMinimumHeight(140)
        layout.addWidget(W.QLabel("已完成的位置（可选中一行移除并重新采样）："))
        layout.addWidget(self.positions)
        buttons = W.QHBoxLayout()
        self.remove_btn = W.QPushButton("移除选中位置")
        self.remove_btn.clicked.connect(self.remove_position)
        buttons.addWidget(self.remove_btn)
        self.reset_btn = W.QPushButton("新一组标定（原始日志保留）")
        self.reset_btn.clicked.connect(self.reset_positions)
        buttons.addWidget(self.reset_btn)
        layout.addLayout(buttons)
        hint = W.QLabel("现用LOG固件无需重新烧录。向导自动握手，只采起始0°，在转到下一角度前STOP；多批凑齐每路次数。\n"
                        "需要电机反馈正常；固件会使能电机、设本轮零点并停止，保持纸面与传感器板固定。缺失/本位置无有效读数的通道跳过。\n"
                        "旧9600文本程序继续支持，只读取连续距离；模拟练习结果仍仅用于模拟。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.addPage(page)

        page, layout = self.page_layout("2. 各距离偏差取平均，保存结果")
        self.mode_label = W.QLabel()
        layout.addWidget(self.mode_label)
        label = W.QLabel("每个距离先算该路读数的平均值，再计算“读数均值 − 纸面真实距离”；各位置的偏差等权平均得到offset。\n"
                         "使用时：修正距离 = 原始距离 − offset。下表的误差是各位置平均值的校正残差，不是单次测距精度。")
        label.setWordWrap(True)
        layout.addWidget(label)
        self.review = self.table(["ch", "轴向位置 mm", "距离数", "样本数", "平均offset mm", "最大平均误差 mm", "检查"], 8)
        self.review.setMinimumHeight(245)
        layout.addWidget(self.review)
        form = W.QFormLayout()
        self.identifier = W.QLineEdit("PAPER_"+utc()[:10].replace("-", ""))
        self.tolerance = W.QDoubleSpinBox()
        self.tolerance.setRange(.01, 100)
        self.tolerance.setValue(2)
        self.tolerance.setSuffix(" mm")
        self.tolerance.valueChanged.connect(self.refresh_review)
        form.addRow("标定编号", self.identifier)
        form.addRow("允许各位置平均误差（自行确定）", self.tolerance)
        layout.addLayout(form)
        self.make_complete = W.QCheckBox("同时生成并应用完整尺寸标定（八路均有至少两个不同距离且检查通过）")
        layout.addWidget(self.make_complete)
        self.test_only = W.QCheckBox("仅供程序联调：缺路offset用相邻通道估计，保存可加载的测试标定（只允许模拟模式）")
        layout.addWidget(self.test_only)
        self.test_only.toggled.connect(self.test_mode_changed)
        self.height = W.QDoubleSpinBox()
        self.height.setRange(.01, 2000)
        self.height.setValue(94)
        self.height.setSuffix(" mm")
        self.height.setToolTip("当前默认94 mm；安装高度改变后填写实测值。纸面偏差计算不使用H。")
        form = W.QFormLayout()
        form.addRow("主轴距离 H（仅完整尺寸标定使用）", self.height)
        self.notes = W.QLineEdit()
        form.addRow("实测备注", self.notes)
        layout.addLayout(form)
        self.confirm = W.QCheckBox("我确认距离与读数来自实测，H和通道方向已核实，并认可已采距离内的平均偏差校正")
        layout.addWidget(self.confirm)
        hint = W.QLabel("可直接保存七路或单距离偏差记录；缺失项保留为空，完整扫描仍需八路可用。\n"
                        "完整标定的距离范围仅取实际样本的最小/最大原始读数，不外推到未测试距离；纸面标定不能证明树皮测量精度。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.addPage(page)
        self.source.currentIndexChanged.connect(self.source_changed)
        self.height.valueChanged.connect(lambda: self.confirm.setChecked(False))
        self.tolerance.valueChanged.connect(lambda: self.confirm.setChecked(False))
        self.refresh_ports()
        self.source_changed()

    def page_layout(self, title):
        page = W.QWizardPage()
        page.setTitle(title)
        outer = W.QVBoxLayout(page)
        scroll = W.QScrollArea()
        scroll.setWidgetResizable(True)
        content = W.QWidget()
        layout = W.QVBoxLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page, layout

    def table(self, headers, rows):
        table = W.QTableWidget(rows, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        return table

    def set_row(self, table, row, values):
        for col, value in enumerate(values):
            table.setItem(row, col, W.QTableWidgetItem(str(value)))

    def refresh_ports(self):
        selected = self.port.currentData()
        self.port.clear()
        for port in list_ports.comports():
            self.port.addItem(f"{port.device} · {port.description}", port.device)
        index = self.port.findData(selected)
        if index >= 0:
            self.port.setCurrentIndex(index)

    def source_changed(self):
        practice = self.source.currentData() == "SIMULATION"
        self.port.setEnabled(not practice)
        self.baud.setEnabled(not practice)
        self.firmware.setEnabled(not practice)
        self.confirm.setChecked(False)
        self.confirm.setEnabled(not practice and not self.test_only.isChecked())

    def firmware_changed(self):
        self.baud.setCurrentText("115200" if self.firmware.currentData() == "LOG_V1" else "9600")

    def test_mode_changed(self, enabled):
        self.confirm.setChecked(False)
        self.confirm.setEnabled(not enabled and self.source.currentData() == "REAL")

    def start_capture(self):
        if self.worker is not None:
            return
        practice = self.source.currentData() == "SIMULATION"
        if not practice and self.port.currentData() is None:
            self.status.setText("未发现串口，请连接适配器并刷新。")
            return
        if not practice and self.firmware.currentData() == "LOG_V1" and self.baud.currentText() != "115200":
            self.baud.setCurrentText("115200")
        self.confirm.setChecked(False)
        self.cancel_requested = False
        self.capture_error = False
        self.worker = PaperCapture(self.port.currentData(), int(self.baud.currentText()),
                                   self.reference.value(), self.count.value(), self.results, practice,
                                   parent=self, timeout=max(90., self.count.value()*5.),
                                   protocol=self.firmware.currentData())
        self.worker.progress.connect(self.capture_progress)
        self.worker.completed.connect(self.capture_completed)
        self.worker.failed.connect(self.capture_failed)
        self.worker.finished.connect(self.capture_finished)
        self.controls.setEnabled(False)
        self.remove_btn.setEnabled(False)
        self.reset_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.button(W.QWizard.WizardButton.NextButton).setEnabled(False)
        self.status.setText("正在打开串口并丢弃旧数据，保持纸面静止…")
        self.worker.start()

    def capture_progress(self, value):
        for ch in range(8):
            state = "缺失 / 本位置无有效读数" if ch in value["missing"] else "采样中"
            mean = value.get("means", [None]*8)[ch]
            self.set_row(self.live, ch, [ch, AXIAL_OFFSETS_MM[ch], value["counts"][ch],
                                        "—" if mean is None else f"{mean:.3f}", state])
        phase = dict(HELLO="正在握手", WAIT_IDLE="确认设备空闲", SAMPLING="正在采集起始0°", STOPPING="等待停止反馈")
        detail = phase.get(value.get("phase"), "采样中")
        self.status.setText(f'{detail}；已用 {value["elapsed"]:.1f} 秒；目标每路 {self.count.value()} 次。')

    def capture_completed(self, batch):
        self.stop_btn.setEnabled(False)
        self.batches.append(batch)
        row = self.positions.rowCount()
        self.positions.insertRow(row)
        means = [f"{fmean(v):.3f}" if v else "缺失" for v in batch["samples_mm"]]
        self.set_row(self.positions, row, [batch["reference_mm"], *means])
        for ch, samples in enumerate(batch["samples_mm"]):
            self.set_row(self.live, ch, [ch, AXIAL_OFFSETS_MM[ch], len(samples), means[ch],
                                        "已完成" if samples else "缺失 / 跳过"])
        self.status.setText(f'已记录纸面距离 {batch["reference_mm"]:g} mm。请换一个距离继续采样，或点击“计算平均偏差”。')

    def capture_failed(self, text):
        self.capture_error = True
        self.status.setText(text)

    def capture_finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.controls.setEnabled(True)
        self.source.setEnabled(not self.batches)
        self.source_changed()
        self.remove_btn.setEnabled(True)
        self.reset_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.button(W.QWizard.WizardButton.NextButton).setEnabled(bool(self.batches))
        if self.cancel_requested and not self.capture_error:
            self.status.setText("本次采样已取消，串口已释放；未完成数据只保留在原始日志中。")
        if self.close_pending:
            self.reject()

    def stop_capture(self):
        if self.worker is not None:
            self.cancel_requested = True
            self.worker.cancel()
            self.status.setText("正在结束本次采样并释放串口；本次未完成数据只保留日志。")

    def remove_position(self):
        row = self.positions.currentRow()
        if row >= 0:
            self.batches.pop(row)
            self.positions.removeRow(row)
            self.confirm.setChecked(False)
            self.source.setEnabled(not self.batches)

    def reset_positions(self):
        self.batches.clear()
        self.positions.setRowCount(0)
        self.confirm.setChecked(False)
        self.source.setEnabled(True)
        self.status.setText("列表已清空，原始采样日志仍保留。请选择来源并采集新一组纸面距离。")

    def initializePage(self, page_id):
        if page_id == 1:
            self.refresh_review()

    def refresh_review(self):
        if not self.batches:
            return
        results = paper_results(self.batches, self.tolerance.value())
        self.mode_label.setText("模拟练习 · 不可用于真实扫描" if self.source.currentData() == "SIMULATION"
                                else "真实纸面采样 · 每个位置八路共用同一实测距离")
        for ch, result in enumerate(results):
            state = "缺失" if result["offset_mm"] is None else "通过" if result["passed"] else "需补测 / 平均误差超差"
            self.set_row(self.review, ch, [ch, AXIAL_OFFSETS_MM[ch], result["distinct_distances"],
                                          result["sample_count"], self.number(result["offset_mm"]),
                                          self.number(result["max_mean_error_mm"]), state])

    @staticmethod
    def number(value):
        return "—" if value is None else f"{value:.3f}"

    def validateCurrentPage(self):
        if self.currentId() == 0 and (self.worker is not None or not self.batches):
            self.status.setText("请先完成一个纸面距离的采样。")
            return False
        return True

    def build_record(self):
        results = paper_results(self.batches, self.tolerance.value())
        practice = self.source.currentData() == "SIMULATION"
        if any(b['source_mode'] != self.source.currentData() for b in self.batches):
            raise ValueError("采样来源与所选模式不一致，请新建一组标定；模拟数据不能改为真实数据")
        identifier = self.identifier.text().strip()
        if not identifier:
            raise ValueError("请填写标定编号")
        procedure = dict(method="PAPER_MULTIPOINT_MEAN", source_mode="SIMULATION" if practice else "REAL",
                         axial_pitch_mm=AXIAL_PITCH_MM, tolerance_mm=self.tolerance.value(),
                         average_rule="equal_weight_mean_of_position_mean_minus_reference",
                         channels=results, batches=self.batches)
        value = dict(record_type="PAPER_OFFSET_RECORD", calibration_id=("SIM_ONLY_" if practice else "")+identifier,
                     verified=False, created_utc=utc(), notes=self.notes.text(),
                     offset_definition=OFFSET_DEFINITION, calibration_procedure=procedure)
        if self.test_only.isChecked():
            channels = test_calibration_channels(results, self.height.value())
            procedure.update(test_only=True, estimated_channels=[c['ch'] for c in channels if c['estimated_from_channels']],
                             test_range_note='1..2000 is a software test range, not a verified physical range')
            value.update(schema_version=1, calibration_id='TEST_ONLY_'+value['calibration_id'],
                         test_only=True, verified=False, channels=channels)
            value.pop('record_type')
            validate_calibration(value, self.length, self.origin)
            return value
        if self.make_complete.isChecked():
            if not all(result["passed"] for result in results):
                raise ValueError("完整尺寸标定需要八路均采到至少两个不同距离，且各位置平均误差通过。可取消勾选，仅保存现有偏差记录。")
            verified = self.confirm.isChecked() and not practice
            if verified and not self.notes.text().strip():
                raise ValueError("请填写实测方法、距离设置及范围确认备注")
            channels = [dict(ch=r["ch"], H_mm=self.height.value(), offset_mm=r["offset_mm"],
                             axial_offset_mm=r["axial_offset_mm"], validated_min_mm=r["observed_raw_min_mm"],
                             validated_max_mm=r["observed_raw_max_mm"]) for r in results]
            value.update(schema_version=1, verified=verified, channels=channels)
            value.pop("record_type")
            validate_calibration(value, self.length, self.origin, real=verified)
        return value

    def accept(self):
        try:
            value = self.build_record()
            name = "paper_test_only.json" if value.get("test_only") else "paper_calibration.json" if "channels" in value else "paper_offsets.json"
            path, _ = W.QFileDialog.getSaveFileName(self, "保存纸面标定结果", str(APP_ROOT/name), "JSON (*.json)")
            if not path:
                return
            if Path(path).resolve().is_relative_to(EXAMPLES.resolve()):
                raise ValueError("请另存，不覆盖交接示例")
            atomic_json(path, value)
            self.saved_path = str(Path(path).resolve())
            self.calibration = value if "channels" in value else None
            super().accept()
        except Exception as exc:
            W.QMessageBox.warning(self, "结果未保存", str(exc))

    def reject(self):
        if self.worker is not None:
            self.close_pending = True
            self.stop_capture()
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            event.ignore()
            self.close_pending = True
            self.stop_capture()
        else:
            super().closeEvent(event)

import copy
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from .calibration import AXIAL_OFFSETS_MM, AXIAL_PITCH_MM

APP_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
EXAMPLES = APP_ROOT / "handoff" / "examples"
ALGORITHM = dict(angle_tolerance_mdeg=500, spread_tolerance_mdeg=300,
                 closure_tolerance_mm=2.0, min_valid_ratio=0.9,
                 max_interpolation_gap_deg=20.0)
NEIGHBOR_SOURCE_CHANNELS = (0, 3)  # Panel CH1/CH4 -> missing panel CH2.
OFFSET_DEFINITION = "d_raw-d_reference;d_corrected=d_raw-offset"


@dataclass(frozen=True)
class ScanParameters:
    points: int = 72
    repeats: int = 2
    timing_ms: int = 200
    settle_ms: int = 100
    speed_mrpm: int = 6000
    closure: int = 1
    trigger: str = "NOW"

    @property
    def expected_rows(self):
        return (self.points + self.closure) * 8 * self.repeats

    def payload(self, scan_id):
        return (scan_id, *asdict(self).values())

    def validate(self):
        from .protocol import encode
        encode(1, 1, "START", *self.payload(1))


def example_calibration():
    return json.loads((EXAMPLES / "标定示例_仅模拟.json").read_text(encoding="utf-8"))


REAL_TRIAL_PROFILE = "REAL_7CH_CH1_DISABLED_V1"
REAL_TRIAL_FIRMWARE = "1.1.1-7CH-TRIAL"


PARTIAL_TRIAL_PROFILE = "REAL_PARTIAL_AVAILABLE_V1"
PARTIAL_TRIAL_FIRMWARE = "1.1.2-PARTIAL"
R2_FIRMWARE = {"1.1.3-MOTOR", "1.1.3-7CH-TRIAL", "1.1.3-PARTIAL"}

def is_partial_trial(cal):
    return cal.get("trial_profile") == PARTIAL_TRIAL_PROFILE

def is_real_trial(cal):
    return cal.get("trial_profile") in (REAL_TRIAL_PROFILE, PARTIAL_TRIAL_PROFILE)


def validate_calibration(cal, length=120., origin=25., real=False):
    if not 100 <= float(length) <= 150:
        raise ValueError("原木长度须为100～150 mm")
    if not isinstance(cal.get("verified"), bool) or not cal.get("calibration_id"):
        raise ValueError("标定缺少calibration_id或布尔verified")
    if real and (cal.get("test_only") or cal.get("calibration_procedure", {}).get("test_only")):
        raise ValueError("仅供程序联调的测试标定含估计或未验证参数，只允许模拟模式，不能用于真实尺寸测量")
    trial = is_real_trial(cal)
    if trial:
        procedure = cal.get("calibration_procedure", {})
        estimated = procedure.get("estimated_channels", [])
        if (cal["verified"] or not cal.get("trial_only") or cal.get("test_only") or procedure.get("test_only") or
                cal.get("disabled_channels") != [1] or procedure.get("source_mode") != "REAL" or
                procedure.get("method") != "PAPER_MULTIPOINT_MEAN" or
                (estimated and not (is_partial_trial(cal) and estimated == [1]))):
            raise ValueError("七路实物联调须保留真实纸面来源、CH1禁用及精度未验证标记，不能使用模拟/估计标定")
    elif cal.get("trial_only") or cal.get("disabled_channels"):
        raise ValueError("未知实物联调配置")
    if real and not trial and (not cal["verified"] or cal["calibration_id"].startswith("SIM_ONLY")):
        raise ValueError("真实扫描须加载实际测量并明确验证的标定，模拟示例不可使用")
    if real and cal.get("calibration_procedure", {}).get("source_mode") in ("SIMULATION", "REPLAY"):
        raise ValueError("模拟向导的标定记录不能改标为真实标定，请重新进行实物标定")
    if real and cal.get("offset_definition") != OFFSET_DEFINITION:
        raise ValueError("实际标定JSON须明确offset_definition=d_raw-d_reference;d_corrected=d_raw-offset；可在标定编辑器另存")
    disabled = cal.get("simulation_disabled_channels", [])
    if disabled and (disabled != [1] or not cal.get("test_only") or real):
        raise ValueError("禁用CH1仅适用于七路TEST_ONLY模拟标定")
    channels = cal.get("channels", [])
    if len(channels) != 8 or [x.get("ch") for x in channels] != list(range(8)):
        raise ValueError("标定须按0～7顺序包含八路且不重复")
    if trial:
        records = {x["ch"]: x for x in procedure.get("channels", [])}
        if estimated:
            c = channels[1]
            sources = c.get("estimated_from_channels")
            if (c.get("calibration_source") != "ESTIMATED_NEIGHBOR_OFFSET" or
                    sources not in ([0, 2], [0, 3]) or not c.get("disabled")):
                raise ValueError("第二路须保留禁用和来源标记；其offset仅为占位，显示补值独立计算")
        for c in channels:
            if c["ch"] == 1:
                continue
            measured = records.get(c["ch"], {})
            if ((not is_partial_trial(cal) and (not measured.get("passed") or measured.get("distinct_distances", 0) < 2)) or
                    measured.get("sample_count", 0) < 1 or measured.get("offset_mm") is None):
                raise ValueError("实物联调须保留各通道原纸面采样来源，当前offset允许手动调整")
        if any(not math.isclose(c["axial_offset_mm"], AXIAL_OFFSETS_MM[c["ch"]], abs_tol=1e-9) for c in channels):
            raise ValueError(f"当前PCB通道间距固定{AXIAL_PITCH_MM:g}mm，请加载更新后的标定，不可重排")
    z = []
    for c in channels:
        offset = c.get('offset_mm')
        if (isinstance(offset, bool) or not isinstance(offset, (int, float)) or
                not math.isfinite(offset) or abs(offset) > 2000):
            raise ValueError('offset_mm须为-2000～2000 mm内的有限数字')
        fields = [float(c[k]) for k in ("H_mm", "offset_mm", "axial_offset_mm", "validated_min_mm", "validated_max_mm")]
        h, _, axial, lo, hi = fields
        if not all(math.isfinite(x) for x in fields) or h <= 0 or not 0 < lo < hi <= 2000:
            raise ValueError("标定含非有限值、非正H或无效验证范围")
        z.append(float(origin) + axial)
    if channels[0]["axial_offset_mm"] != 0 or not all(z[i] < z[i+1] for i in range(7)):
        raise ValueError("轴向偏移须从0开始且严格递增")
    if not 0 <= z[0] < z[-1] <= float(length):
        raise ValueError("八路实际轴向位置须全部落在原木范围内")
    return z


def with_manual_offset_provenance(cal):
    """Annotate differences without editing or blocking the original paper records."""
    value = copy.deepcopy(cal)
    records = {r['ch']: r for r in value.get('calibration_procedure', {}).get('channels', [])}
    changes = []
    for c in value.get('channels', []):
        reference = records.get(c['ch'], {}).get('offset_mm')
        sources = c.get('estimated_from_channels', [])
        if reference is None and c.get('disabled') and len(sources) == 2:
            bases = [records.get(i, {}).get('offset_mm') for i in sources]
            if all(isinstance(x, (int, float)) for x in bases):
                reference = sum(bases)/2
        current = c.get('offset_mm')
        if reference is not None and isinstance(current, (int, float)) and math.isfinite(current) and not math.isclose(current, reference, abs_tol=1e-9):
            c['offset_source'] = 'MANUAL_OVERRIDE'
            changes.append(dict(ch=c['ch'],reference_offset_mm=reference,offset_mm=current,
                                delta_mm=current-reference,source='USER_EDITED'))
        elif c.get('offset_source') == 'MANUAL_OVERRIDE':
            c.pop('offset_source')
    value.pop('manual_offset_adjustments', None)
    value.pop('manual_offset_notice', None)
    if changes:
        value['manual_offset_adjustments'] = changes
        value['manual_offset_notice'] = '当前offset含手动修改；原纸面记录保留，修改值未经新的精度验证'
    return value


def snapshot(cal, parameters, length, origin, identifier, mode):
    parameters.validate()
    z = validate_calibration(cal, length, origin, mode == "REAL")
    copied_calibration = with_manual_offset_provenance(cal)
    if mode != "REAL":
        copied_calibration.setdefault("offset_definition", OFFSET_DEFINITION)
    return dict(parameters=asdict(parameters), calibration=copied_calibration,
                length_mm=float(length), board_origin_mm=float(origin), z_mm=z,
                identifier=identifier, mode=mode, algorithm=copy.deepcopy(ALGORITHM))

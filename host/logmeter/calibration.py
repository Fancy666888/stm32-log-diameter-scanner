"""Read the existing stationary test output and average paper-reference biases."""
import math
import re
from statistics import fmean, pstdev

AXIAL_PITCH_MM = 8.45
AXIAL_OFFSETS_MM = [round(ch * AXIAL_PITCH_MM, 2) for ch in range(8)]


class PaperStream:
    """Bounded byte stream parser for the existing text-test firmware only."""
    measurement = re.compile(rb"CH([0-7]) \((U\d+)\) distance=(\d+) mm\s+HW_OK hw_status=11")
    unavailable = re.compile(rb"CH([0-7]) \((U\d+)\) (EMPTY / NO_ACK|DISABLED(?: by test_config[.]h)?|WRONG_ID|INIT_FAILED|I2C_ERROR / DISABLED|RANGE_TIMEOUT / DISABLED|CHANNEL_FAULT / DISABLED)")

    def __init__(self, target):
        self.target = target
        self.buffer = bytearray()
        self.discard = False
        self.samples = [[] for _ in range(8)]
        self.missing = set()
        self.sites = {}

    def feed(self, chunk):
        for byte in chunk:
            if byte == 10:
                if not self.discard:
                    line = bytes(self.buffer).rstrip(b'\r')
                    match = self.measurement.fullmatch(line)
                    if match:
                        ch, value = int(match[1]), int(match[3])
                        if 1 <= value <= 2000:
                            self.sites[ch] = match[2].decode('ascii')
                            self.missing.discard(ch)
                            if len(self.samples[ch]) < self.target:
                                self.samples[ch].append(value)
                    else:
                        match = self.unavailable.fullmatch(line)
                        if match:
                            ch = int(match[1])
                            self.sites[ch] = match[2].decode('ascii')
                            if not self.samples[ch]:
                                self.missing.add(ch)
                self.buffer.clear()
                self.discard = False
            elif len(self.buffer) < 512 and not self.discard:
                self.buffer.append(byte)
            else:
                self.buffer.clear()
                self.discard = True

    @property
    def complete(self):
        return any(self.samples) and all(len(v) >= self.target or ch in self.missing
                                         for ch, v in enumerate(self.samples))


def paper_results(batches, tolerance=2.):
    """Each paper position/batch has equal weight, regardless of sample count."""
    if not batches:
        raise ValueError('请先采集至少一个纸面距离')
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError('允许平均误差须大于0')
    modes = {b['source_mode'] for b in batches}
    if len(modes) != 1 or not modes <= {'REAL', 'SIMULATION'}:
        raise ValueError('真实与模拟采样不能混合')
    for batch in batches:
        ref = batch['reference_mm']
        if not math.isfinite(ref) or not 1 <= ref <= 2000 or len(batch['samples_mm']) != 8:
            raise ValueError('纸面距离或八路数据无效')
        for samples in batch['samples_mm']:
            if not all(math.isfinite(v) and 1 <= v <= 2000 for v in samples):
                raise ValueError('采样含无效原始距离')
    results = []
    for ch in range(8):
        points = [dict(reference_mm=b['reference_mm'], mean_raw_mm=fmean(b['samples_mm'][ch]),
                       count=len(b['samples_mm'][ch]), bias_mm=fmean(b['samples_mm'][ch])-b['reference_mm'])
                  for b in batches if len(b['samples_mm'][ch]) >= 3]
        raw = [v for b in batches if len(b['samples_mm'][ch]) >= 3 for v in b['samples_mm'][ch]]
        offset = fmean(p['bias_mm'] for p in points) if points else None
        residual = max(abs(p['bias_mm']-offset) for p in points) if points else None
        within = [v-fmean(b['samples_mm'][ch]) for b in batches
                  if len(b['samples_mm'][ch]) >= 3 for v in b['samples_mm'][ch]]
        distinct = len({p['reference_mm'] for p in points})
        passed = distinct >= 2 and residual <= tolerance and min(raw) < max(raw)
        results.append(dict(ch=ch, axial_offset_mm=AXIAL_OFFSETS_MM[ch], offset_mm=offset,
                            sample_count=len(raw), position_count=len(points), distinct_distances=distinct,
                            max_mean_error_mm=residual, within_position_std_mm=pstdev(within) if within else None,
                            observed_raw_min_mm=min(raw) if raw else None,
                            observed_raw_max_mm=max(raw) if raw else None, points=points, passed=passed))
    return results


def test_calibration_channels(results, height):
    """Build eight channels for software simulation, with every assumption labelled."""
    if len(results) != 8 or [r['ch'] for r in results] != list(range(8)):
        raise ValueError('测试标定需要八个通道位置')
    if not math.isfinite(height) or height <= 0:
        raise ValueError('H须为有限正数')
    measured = {r['ch']: r['offset_mm'] for r in results if r['offset_mm'] is not None}
    if not measured or not all(math.isfinite(v) for v in measured.values()):
        raise ValueError('至少需要一路有限的实测offset，不能从空数据生成测试标定')
    channels = []
    for ch in range(8):
        if ch in measured:
            offset, refs = measured[ch], []
        else:
            left = [i for i in measured if i < ch]
            right = [i for i in measured if i > ch]
            if left and right:
                lo, hi = max(left), min(right)
                refs = [lo, hi]
                offset = measured[lo] + (measured[hi]-measured[lo])*(ch-lo)/(hi-lo)
            else:
                refs = [min(measured, key=lambda i: abs(i-ch))]
                offset = measured[refs[0]]
        channels.append(dict(ch=ch, H_mm=height, offset_mm=offset, axial_offset_mm=AXIAL_OFFSETS_MM[ch],
                             validated_min_mm=1., validated_max_mm=2000.,
                             calibration_source='ESTIMATED_NEIGHBOR_OFFSET' if refs else 'PAPER_OFFSET',
                             estimated_from_channels=refs, range_source='TEST_ONLY_WIRE_RANGE_NOT_VALIDATED'))
    return channels

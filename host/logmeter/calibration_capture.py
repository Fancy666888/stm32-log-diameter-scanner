"""Stationary paper capture: legacy read-only text or shipped LOG first-angle batches."""
import json
from pathlib import Path
import threading
import time
import uuid
from statistics import fmean
from PySide6.QtCore import QThread, Signal
from .calibration import PaperStream
from .storage import atomic_json, utc
from .transport import SerialTransport
from .paper_log import LogPaperSession


class PaperCapture(QThread):
    progress = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, port, baudrate, reference, target, results, practice=False,
                 parent=None, transport_factory=SerialTransport, timeout=90., settle=1., protocol=None):
        super().__init__(parent)
        self.port, self.baudrate = port, baudrate
        self.reference, self.target, self.results = reference, target, Path(results)
        self.practice, self.factory = practice, transport_factory
        self.timeout, self.settle = timeout, settle
        self.cancelled = threading.Event()
        self.protocol = protocol or ('LOG_V1' if baudrate == 115200 else 'TEXT')

    def capture_log(self, transport, folder, record):
        def persist(session):
            record.update(samples_mm=session.samples, missing_channels=sorted(session.missing),
                          device=session.device, stopped_batches=session.ends)
            atomic_json(folder/'capture.json', record)

        with (folder/'wire.jsonl').open('w', encoding='utf-8') as wire_log, (folder/'serial_capture.bin').open('wb') as raw:
            def log(direction, chunk):
                wire_log.write(json.dumps(dict(utc=utc(), direction=direction,
                                              wire=chunk.decode('ascii', errors='backslashreplace')), ensure_ascii=False)+'\n')
                wire_log.flush()

            def send(wire):
                record['commands_sent'] = True
                log('pc_to_mcu', wire)
                transport.write(wire)

            session = LogPaperSession(self.target, send, persist)
            start, last = time.monotonic(), 0.
            session.begin(start)
            try:
                while not session.done:
                    now = time.monotonic()
                    if now-start >= self.timeout:
                        session.stop('纸面标定采样超时，本位置数据不可使用。')
                    session.tick(now, self.cancelled.is_set())
                    if session.done:
                        break
                    chunk = transport.read()
                    if chunk:
                        raw.write(chunk)
                        raw.flush()
                        log('mcu_to_pc', chunk)
                        session.feed(chunk, time.monotonic())
                    if now-last >= .2:
                        self.progress.emit(dict(counts=[len(v) for v in session.samples],
                                                means=[fmean(v) if v else None for v in session.samples],
                                                missing=sorted(session.missing), elapsed=now-start,
                                                phase=session.phase, protocol='LOG_V1'))
                        last = now
            except Exception as exc:
                # Attempt STOP even after a disk/read error. Never ACK additional DATA.
                if session.active:
                    try:
                        transport.write(session.make_emergency_stop())
                    except Exception:
                        pass
                    raise RuntimeError(str(exc)+'；已尝试STOP但未确认停机，请现场确认电机状态。') from exc
                raise
            finally:
                persist(session)
            if session.error:
                raise RuntimeError(session.error)
            record.update(ended_utc=utc(), status='CANCELLED' if self.cancelled.is_set() else 'COMPLETE',
                          capture_protocol='LOG_V1_FIRST_ANGLE_STOP',
                          timing_ms=session.TIMING_MS,
                          scan_completion='STOPPED_USER_STOP_NOT_FULL_SCAN')
            atomic_json(folder/'capture.json', record)
        return None if self.cancelled.is_set() else dict(record, capture_path=str(folder.resolve()))

    def cancel(self):
        self.cancelled.set()

    def run(self):
        transport, folder, record, completed = None, None, None, None
        try:
            folder = self.results / ('paper_' + utc().replace(':', '').replace('-', '')[:15] + '_' + uuid.uuid4().hex[:8])
            folder.mkdir(parents=True, exist_ok=False)
            record = dict(source_mode='SIMULATION' if self.practice else 'REAL', reference_mm=self.reference,
                          requested_samples=self.target, port=None if self.practice else self.port,
                          baudrate=self.baudrate, started_utc=utc(), status='CAPTURING', commands_sent=False,
                          raw_file='serial_capture.bin', samples_mm=[[] for _ in range(8)])
            record['capture_protocol'] = 'TEXT' if self.practice else self.protocol
            atomic_json(folder/'capture.json', record)
            if not self.practice:
                transport = self.factory(self.port, baudrate=self.baudrate)
                if not self.cancelled.wait(self.settle):
                    transport.serial.reset_input_buffer()
            if not self.practice and self.protocol == 'LOG_V1':
                completed = self.capture_log(transport, folder, record)
                return
            parser = PaperStream(self.target)
            start, last = time.monotonic(), 0.
            with (folder/'serial_capture.bin').open('wb') as stream:
                while not self.cancelled.is_set():
                    if self.practice:
                        index = len(parser.samples[0])
                        chunk = ''.join(f'CH{ch} (U{ch+2}) distance={max(1,min(2000,round(self.reference+ch-3+(index%3-1))))} mm  HW_OK hw_status=11\r\n'
                                        for ch in range(8)).encode('ascii')
                        self.cancelled.wait(.02)
                    else:
                        chunk = transport.read()
                    if chunk:
                        stream.write(chunk)
                        stream.flush()
                        parser.feed(chunk)
                    now = time.monotonic()
                    if now-last >= .2 or parser.complete:
                        self.progress.emit(dict(counts=[len(v) for v in parser.samples],
                                                means=[fmean(v) if v else None for v in parser.samples],
                                                missing=sorted(parser.missing), elapsed=now-start))
                        last = now
                    if parser.complete:
                        break
                    if len(parser.missing) == 8:
                        raise RuntimeError('八路均报告缺失，未取得可用距离，请检查测距装置。')
                    if now-start >= self.timeout:
                        raise RuntimeError('文本采样超时：当前LOG固件请改选“现用LOG固件”及115200；旧测距程序使用9600。原始记录已保留。')
            record.update(samples_mm=parser.samples, missing_channels=sorted(parser.missing),
                          sites={str(ch): site for ch, site in parser.sites.items()},
                          ended_utc=utc(), status='CANCELLED' if self.cancelled.is_set() else 'COMPLETE')
            atomic_json(folder/'capture.json', record)
            if not self.cancelled.is_set():
                completed = dict(record, capture_path=str(folder.resolve()))
        except Exception as exc:
            if record is not None and folder is not None:
                try:
                    record.update(status='ERROR', error=str(exc), ended_utc=utc())
                    if 'parser' in locals():
                        record['samples_mm'] = parser.samples
                    atomic_json(folder/'capture.json', record)
                except OSError:
                    pass
            self.failed.emit(str(exc) + (f'\n记录目录：{folder}' if folder else ''))
        finally:
            if transport is not None:
                try:
                    transport.close()
                except OSError as exc:
                    completed = None
                    self.failed.emit('关闭标定串口失败：' + str(exc))
            if completed is not None:
                self.completed.emit(completed)

"""Run from any working directory; paths are relative to this project."""
import argparse
import json
from pathlib import Path
import sys
import time

from logmeter.config import APP_ROOT, EXAMPLES, ScanParameters, example_calibration, snapshot


def main():
    parser = argparse.ArgumentParser(description="原木直径测量 Windows 中文桌面上位机 · LOG V1")
    parser.add_argument("--simulate", action="store_true", help="打开GUI并连接模拟设备")
    parser.add_argument("--real", action="store_true", help="打开真实串口模式，由用户选择COM并连接，不自动运动")
    parser.add_argument("--no-gl", action="store_true", help="关闭OpenGL，保留采集与二维视图")
    parser.add_argument("--headless", action="store_true", help="无图形完整模拟采集和导出")
    parser.add_argument("--import-example", action="store_true", help="严格回放交接包600事件，通过同一采集状态机落盘")
    parser.add_argument("--analyze", type=Path, help="离线重算历史目录；另存分析版本")
    parser.add_argument("--calibration", type=Path, help="模拟或离线重算使用指定标定")
    parser.add_argument("--results", type=Path, default=APP_ROOT/"results", help="结果根目录，默认项目results")
    parser.add_argument("--points", type=int, choices=[36,72,144], default=72)
    parser.add_argument("--repeats", type=int, choices=[1,2,3,5], default=2)
    parser.add_argument("--shape", choices=["cylinder", "eccentric", "bark"], default="cylinder")
    parser.add_argument("--fault", default="none", help="模拟故障英文名，见README")
    parser.add_argument("--stop-after", type=int, help="收到指定条数后主动停止，用于无界面验收")
    args = parser.parse_args()
    if args.real and (args.simulate or args.headless or args.import_example):
        parser.error("--real不能与模拟或回放模式同时使用")
    cal = json.loads(args.calibration.read_text(encoding="utf-8-sig")) if args.calibration else None
    if args.import_example and cal is not None:
        parser.error("原始回放不替换标定，请使用 --analyze 另存重算")
    if args.analyze:
        from logmeter.export import analyze_session
        cal = json.loads(args.calibration.read_text(encoding="utf-8-sig")) if args.calibration else None
        result, folder = analyze_session(args.analyze, cal, history=True)
        print(json.dumps(dict(path=str(folder), summary=result["summary"]), ensure_ascii=False, indent=2))
        return 0
    if args.headless or args.import_example:
        from logmeter.acquisition import Acquisition
        from logmeter.export import analyze_session
        from logmeter.simulator import SimTransport, SCENARIOS
        if args.fault not in SCENARIOS.values():
            parser.error("未知故障；可选："+", ".join(SCENARIOS.values()))
        if args.import_example:
            from logmeter.replay import TranscriptTransport
            transport = TranscriptTransport(EXAMPLES/"完整模拟会话.jsonl")
            par = ScanParameters(points=36, repeats=1, settle_ms=200)
        else:
            transport = SimTransport(shape=args.shape, fault=args.fault, speed=0, calibration=cal)
            par = ScanParameters(points=args.points, repeats=args.repeats)
        host = Acquisition(transport, session=1001 if args.import_example else None)
        clock = 0.
        try:
            host.connect(clock)
            for _ in range(1000):
                clock += .00001 if args.import_example else .01
                host.step(clock)
                if host.ready:
                    break
            if not host.ready:
                raise RuntimeError("模拟握手失败")
            conf = snapshot(cal or example_calibration(), par, 120, 25, "交接示例回放" if args.import_example else "无界面模拟_"+args.shape, "REPLAY" if args.import_example else "SIMULATION")
            host.start(args.results, conf)
            stopped = False
            for _ in range(100000):
                clock += .00001 if args.import_example else .01
                host.step(clock)
                if args.stop_after and len(host.records) >= args.stop_after and host.active and not stopped:
                    host.stop()
                    stopped = True
                if not host.active:
                    break
            if host.active:
                raise RuntimeError("验收超时")
            result, folder = analyze_session(host.store.path)
            print(json.dumps(dict(path=str(folder), status=result["summary"]["completion"],
                                  rows=len(host.records), result_valid=result["summary"]["result_valid"],
                                  d_eq_mm=result["summary"]["d_eq_mm"],
                                  test_flow_passed=result["summary"].get("test_flow_passed"),
                                  test_d_eq_mm=result["summary"].get("test_d_eq_mm"),
                                  note="无界面运行未渲染PNG；summary.json记录原因"), ensure_ascii=False, indent=2))
            return 0
        finally:
            host.close()
    from logmeter.gui import launch
    return launch(args.simulate, args.no_gl, args.results, cal, real=args.real)


if __name__ == "__main__":
    raise SystemExit(main())

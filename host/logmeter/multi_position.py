"""Offline axial stacking of independent LOG V1 scans, with raw provenance."""
import copy
from datetime import datetime
import json
import math
from pathlib import Path
import shutil
import uuid

from .geometry import reconstruct
from .storage import atomic_json, read_session


def check_compatible(first, other):
    for key in ('identifier', 'length_mm', 'mode', 'calibration', 'parameters', 'algorithm'):
        if first.get(key) != other.get(key):
            raise ValueError(f'多点累计的{key}发生变化，请先开始新原木')


def merge_sessions(paths, root, calibration=None):
    """Keep every measured point; ring IDs are local, source ch/scan remain explicit.

    No registration is inferred: the operator keeps the same spindle orientation.
    Coincident axial rings are retained separately and never joined with zero-area faces.
    """
    paths = [Path(p).resolve() for p in paths]
    if not paths or len(set(paths)) != len(paths):
        raise ValueError('多点来源为空或包含重复扫描')
    sources = [read_session(p) for p in paths]
    first = sources[0][0]
    for meta, _ in sources:
        check_compatible(first, meta)
        if meta.get('status') != 'COMPLETE' or not meta.get('transfer_complete'):
            raise ValueError('多点累计仅接纳END完整且传输完整的扫描；中断轮单独保留')
    results = []
    for meta, records in sources:
        meta = copy.deepcopy(meta)
        if calibration is not None:
            meta['calibration'] = calibration
        results.append(reconstruct(meta, records))
    if any(not r['summary']['transfer_complete'] for r in results):
        raise ValueError('来源行覆盖或索引校验失败，不能合并')
    rings = []
    for scan, result in enumerate(results):
        for section in result['summary']['sections']:
            rings.append((section['z'], scan, section['ch'], section))
    rings.sort(key=lambda x: x[:3])
    points, sections, lookup = [], [], {}
    for ring_id, (_, scan, ch, section) in enumerate(rings):
        sections.append(dict(section, ch=ring_id, source_scan=scan, source_channel=ch))
        for point in results[scan]['points']:
            if point['ch'] == ch:
                lookup[ring_id, point['k']] = len(points)
                points.append(dict(point, ch=ring_id, source_scan=scan, source_channel=ch))
    faces = []
    bins = first['parameters']['points']
    # Retain empty/invalid axial layers, so missing channels do not become a fabricated band.
    layers = []
    for i, section in enumerate(sections):
        if not layers or not math.isclose(section['z'], sections[layers[-1][0]]['z'], abs_tol=1e-6):
            layers.append([])
        layers[-1].append(i)
    for left, right in zip(layers, layers[1:]):
        # A coincident layer may have multiple independently measured rings. Choose
        # the most complete one deterministically for the mesh; keep all raw points.
        a = max(left, key=lambda i: sections[i]['valid_bins'])
        b = max(right, key=lambda i: sections[i]['valid_bins'])
        if any(sections[i]['quality'] == 'INVALID' for i in (a, b)):
            continue
        for k in range(bins):
            keys = ((a, k), (a, (k+1) % bins), (b, k), (b, (k+1) % bins))
            if all(key in lookup for key in keys):
                x, y, z, w = [lookup[key] for key in keys]
                faces.extend(((x, y, z), (y, w, z)))
    summary = copy.deepcopy(results[0]['summary'])
    zs = [p['z_mm'] for p in points]
    summary.update(multi_position=True, position_count=len(paths), sections=sections,
                   source_origins_mm=[m['board_origin_mm'] for m, _ in sources],
                   result_valid=False, d_eq_mm=None, d_sample_mm=None, v_sample_mm3=None, v_est_mm3=None,
                   measured_span_mm=max(zs)-min(zs) if zs else 0,
                   left_estimated_mm=min(zs) if zs else 0,
                   right_estimated_mm=first['length_mm']-max(zs) if zs else first['length_mm'],
                   completion='COMPLETE', transfer_complete=True,
                   multi_notice='多位置合并预览；保持同一原木、标定及每轮起始朝向。层间曲面为插值，合并尺寸尚未验证。',
                   interpolation_sources=[dict(source_scan=i, **v) for i, r in enumerate(results)
                                          for v in r['summary']['interpolation_sources']])
    # Never reuse the first scan's whole-log diameter as the merged measurement.
    for key in ('trial_d_eq_mm', 'trial_v_est_mm3', 'test_d_eq_mm', 'test_v_est_mm3'):
        if key in summary:
            summary[key] = None
    summary['source_summaries'] = [r['summary'] for r in results]
    summary['multi_notice'] = ('多位置合并；保持同一原木、标定及每轮起始朝向。层间曲面为插值；'
                               '同z重复截面积等权平均，仅用于积分，原始点全部保留。')
    areas = []
    for layer in layers:
        values = [sections[i]['area_mm2'] for i in layer if sections[i]['area_mm2'] is not None]
        if values:
            areas.append((sections[layer[0]]['z'], sum(values)/len(values)))
    valid = all(r['summary']['result_valid'] for r in results)
    if len(areas) >= 2:
        sample = sum((a[1]+b[1])/2*(b[0]-a[0]) for a, b in zip(areas, areas[1:]))
        volume = sample + areas[0][1]*areas[0][0] + areas[-1][1]*(first['length_mm']-areas[-1][0])
        diameter = math.sqrt(4*volume/(math.pi*first['length_mm']))
        if valid:
            summary.update(result_valid=True, d_eq_mm=diameter, v_est_mm3=volume,
                           v_sample_mm3=sample, d_sample_mm=math.sqrt(4*sample/(math.pi*(areas[-1][0]-areas[0][0]))))
        elif summary.get('trial_only'):
            summary.update(trial_d_eq_mm=diameter, trial_v_est_mm3=volume)
        elif summary.get('test_flow_passed') and all(r['summary'].get('test_flow_passed') for r in results):
            summary.update(test_d_eq_mm=diameter, test_v_est_mm3=volume)
    result = dict(summary=summary, points=points, faces=faces)
    folder = Path(root) / ('多点合并_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    manifest = dict(schema_version=1, type='AXIAL_MULTI_POSITION', sources=[])
    for i, source in enumerate(paths):
        target = folder/'sources'/str(i)
        target.mkdir(parents=True)
        for name in ('metadata.json', 'analysis_metadata.json', 'raw.csv', 'wire.jsonl'):
            if (source/name).exists():
                shutil.copy2(source/name, target/name)
        if calibration is not None:
            meta = copy.deepcopy(sources[i][0])
            meta['calibration'] = calibration
            atomic_json(target/'analysis_metadata.json', meta)
        manifest['sources'].append(dict(path=f'sources/{i}', original_path=str(source)))
    atomic_json(folder/'multi_position.json', manifest)
    from .export import export_result
    export_result(folder, result)
    return result, folder


def reopen_multi(path, calibration=None):
    path = Path(path).resolve()
    manifest = json.loads((path/'multi_position.json').read_text(encoding='utf-8'))
    if manifest.get('type') != 'AXIAL_MULTI_POSITION':
        raise ValueError('未知多点清单')
    sources = [(path/s['path']).resolve() for s in manifest['sources']]
    if any(not p.is_relative_to(path/'sources') for p in sources):
        raise ValueError('多点清单来源超出sources目录')
    return merge_sessions(sources, path, calibration)

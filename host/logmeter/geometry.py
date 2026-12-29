"""Measured radial contours, polygon area, diagnostic circles, axial integration."""
import math
import copy
from collections import defaultdict
import numpy as np
from .config import ALGORITHM, ScanParameters, validate_calibration, is_real_trial, NEIGHBOR_SOURCE_CHANNELS, with_manual_offset_provenance


def circle_fit(xy):
    xy = np.asarray(xy, dtype=float)
    if len(xy) < 3:
        return dict(d_fit_mm=None, cx_mm=None, cy_mm=None, fit_rms_mm=None)
    matrix = np.column_stack((2*xy[:, 0], 2*xy[:, 1], np.ones(len(xy))))
    solution, _, rank, _ = np.linalg.lstsq(matrix, (xy*xy).sum(axis=1), rcond=None)
    cx, cy, c = solution
    r2 = c+cx*cx+cy*cy
    if rank < 3 or r2 <= 0 or not np.isfinite(r2):
        return dict(d_fit_mm=None, cx_mm=None, cy_mm=None, fit_rms_mm=None)
    radius = math.sqrt(r2)
    residual = np.linalg.norm(xy-[cx, cy], axis=1)-radius
    return dict(d_fit_mm=2*radius, cx_mm=float(cx), cy_mm=float(cy), fit_rms_mm=float(np.sqrt(np.mean(residual**2))))


def area_polygon(xy):
    xy = np.asarray(xy, dtype=float)
    return float(abs(np.sum(xy[:, 0]*np.roll(xy[:, 1], -1)-xy[:, 1]*np.roll(xy[:, 0], -1)))/2)


def self_intersects(xy):
    def orient(a, b, c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    n = len(xy)
    for i in range(n):
        a, b = xy[i], xy[(i+1) % n]
        for j in range(i+2, n):
            if i == 0 and j == n-1:
                continue
            c, d = xy[j], xy[(j+1) % n]
            if orient(a, b, c)*orient(a, b, d) < 0 and orient(c, d, a)*orient(c, d, b) < 0:
                return True
    return False


def estimated_end_meshes(result):
    """Display-only extension from the outermost measured sections; keep angular gaps.

    Trial validity is separate from whether there are points available to preview.
    This never edits measured vertices, reconstruction faces or exported raw data.
    """
    summary = result["summary"]
    if not (summary["result_valid"] or summary.get("trial_only")):
        return []
    rings = defaultdict(list)
    for point in result["points"]:
        rings[point["ch"]].append(point)
    if not rings:
        return []
    ordered = sorted(rings, key=lambda ch: rings[ch][0]["z_mm"])
    meshes = []
    for ch, endpoint in ((ordered[0], 0.), (ordered[-1], summary["length_mm"])):
        ring = sorted(rings[ch], key=lambda p: p["k"])
        n = len(ring)
        section = summary["sections"][ch]
        bins = section["total_bins"]
        lookup = {p["k"]: i for i, p in enumerate(ring)}
        vertices = [[p["x_mm"], p["y_mm"], p["z_mm"]] for p in ring]
        vertices += [[p["x_mm"], p["y_mm"], endpoint] for p in ring]
        vertices += [[0., 0., endpoint]]
        closed = set(lookup) == set(range(bins)) and section["area_mm2"] is not None
        faces = []
        for k, i in lookup.items():
            j = lookup.get((k+1) % bins)
            if j is None:
                continue
            faces.extend(((i, j, i+n), (j, j+n, i+n)))
            if closed:
                faces.append((i+n, j+n, 2*n))
        if faces:
            meshes.append(dict(source_channel=ch, endpoint_mm=endpoint, capped=closed,
                               vertexes=np.asarray(vertices, dtype=float),
                               faces=np.asarray(faces, dtype=np.uint32)))
    return meshes


def smooth_display_mesh(result):
    """Radial fairing + polar edge subdivision, only within existing mesh faces.

    This returns display estimates; it never edits measurement points or metrics.
    Face topology preserves missing angular/axial bands, including damaged CH1.
    """
    points = result['points']
    vertices = np.array([[p['x_mm'], p['y_mm'], p['z_mm']] for p in points], dtype=float).reshape((-1, 3))
    faces = list(result['faces'])
    if not faces:
        return vertices, np.empty((0, 3), dtype=np.uint32)
    neighbors = defaultdict(set)
    for face in faces:
        for a, b in zip(face, face[1:]+face[:1]):
            neighbors[a].add(b)
            neighbors[b].add(a)
    radii = np.linalg.norm(vertices[:, :2], axis=1)
    for _ in range(2):
        filtered = radii.copy()
        for i, adjacent in neighbors.items():
            # Estimate a fair display surface; retain actual z and every raw vertex.
            same = [j for j in adjacent if points[j]['ch'] == points[i]['ch']]
            if len(same) == 2:
                filtered[i] = .5*radii[i] + .25*sum(radii[j] for j in same)
            axial = [j for j in adjacent if points[j]['k'] == points[i]['k']]
            lower = [j for j in axial if vertices[j, 2] < vertices[i, 2]]
            upper = [j for j in axial if vertices[j, 2] > vertices[i, 2]]
            if lower and upper:
                a = max(lower, key=lambda j: vertices[j, 2])
                b = min(upper, key=lambda j: vertices[j, 2])
                weight = (vertices[i, 2]-vertices[a, 2])/(vertices[b, 2]-vertices[a, 2])
                filtered[i] = .75*filtered[i] + .25*((1-weight)*radii[a]+weight*radii[b])
        radii = filtered
    old_radius = np.linalg.norm(vertices[:, :2], axis=1)
    vertices[:, :2] *= np.divide(radii, old_radius, out=np.ones_like(radii), where=old_radius > 0)[:, None]
    vertices = vertices.tolist()
    for _ in range(2):
        cache, split = {}, []
        def midpoint(a, b):
            key = tuple(sorted((a, b)))
            if key not in cache:
                va, vb = vertices[a], vertices[b]
                ta, tb = math.atan2(va[1], va[0]), math.atan2(vb[1], vb[0])
                theta = ta + ((tb-ta+math.pi) % (2*math.pi)-math.pi)/2
                radius = (math.hypot(*va[:2])+math.hypot(*vb[:2]))/2
                cache[key] = len(vertices)
                vertices.append([radius*math.cos(theta), radius*math.sin(theta), (va[2]+vb[2])/2])
            return cache[key]
        for a, b, c in faces:
            ab, bc, ca = midpoint(a, b), midpoint(b, c), midpoint(c, a)
            split.extend(((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)))
        faces = split
    return np.asarray(vertices, dtype=float), np.asarray(faces, dtype=np.uint32)


def neighbor_channel_preview(result, source_channels=None):
    """Display-only panel CH2 radial mean of panel CH1/CH4 at the same k.

    Works per scan in axial stacks. Never edits raw reconstruction or validity.
    CH1's estimated calibration is not used to manufacture a sensor reading.
    """
    source_channels = tuple(NEIGHBOR_SOURCE_CHANNELS if source_channels is None else source_channels)
    if source_channels not in ((0, 2), (0, 3)):
        raise ValueError('Unsupported preview source channels')
    preview = copy.deepcopy(result)
    sections = preview['summary']['sections']
    groups = defaultdict(dict)
    for s in sections:
        groups[s.get('source_scan', 0)][s.get('source_channel', s['ch'])] = s
    by_ring = defaultdict(dict)
    for p in preview['points']:
        by_ring[p['ch']][p['k']] = p
    estimated = []
    for group in groups.values():
        if not all(ch in group for ch in (*source_channels, 1)):
            continue
        lo, mid, hi = [group[ch]['ch'] for ch in (source_channels[0], 1, source_channels[1])]
        if by_ring[mid]:
            continue  # Existing real CH1 values always take priority.
        ring = []
        for k in sorted(by_ring[lo].keys() & by_ring[hi].keys()):
            a, b = by_ring[lo][k], by_ring[hi][k]
            if (a['point_source'] != 'MEASURED' or b['point_source'] != 'MEASURED' or
                    abs(a['actual_mdeg']-b['actual_mdeg']) > 500):
                continue
            radius = (a['radius_mm']+b['radius_mm'])/2
            angle = (a['actual_mdeg']+b['actual_mdeg'])/2
            theta = angle*math.pi/180000
            p = dict(ch=mid, k=k, x_mm=radius*math.cos(theta), y_mm=-radius*math.sin(theta),
                     z_mm=group[1]['z'], radius_mm=radius, actual_mdeg=angle,
                     point_source='NEIGHBOR_ESTIMATED', estimated_from_channels=list(source_channels),
                     estimation_method='mean_corrected_radius_same_k', source_point_indices=[[lo, k], [hi, k]])
            if 'source_scan' in group[1]:
                p.update(source_scan=group[1]['source_scan'], source_channel=1)
            ring.append(p)
        if not ring:
            continue
        xy = [(p['x_mm'], p['y_mm']) for p in ring]
        area = area_polygon(xy) if len(xy) >= 3 and not self_intersects(xy) else None
        group[1].update(quality='NEIGHBOR_ESTIMATED', valid_bins=0, interpolated_bins=len(ring),
                        area_mm2=area, d_area_mm=math.sqrt(4*area/math.pi) if area else None,
                        closure_error_mm=None, errors=['邻路插值，非本路实测'], **circle_fit(xy))
        preview['points'].extend(ring)
        estimated.extend(ring)
    preview['summary']['neighbor_estimated_point_count'] = len(estimated)
    if not estimated:
        return preview
    if not (preview['summary']['transfer_complete'] or preview['summary'].get('trial_only')):
        return preview
    # Connect adjacent displayed z layers; empty layers/angles retain their gaps.
    lookup = {(p['ch'], p['k']): i for i, p in enumerate(preview['points'])}
    layers = []
    for s in sorted(sections, key=lambda s: (s['z'], s['ch'])):
        if not layers or not math.isclose(s['z'], layers[-1][0]['z'], abs_tol=1e-6):
            layers.append([])
        layers[-1].append(s)
    chosen = [max(layer, key=lambda s: sum((s['ch'], k) in lookup for k in range(s['total_bins']))) for layer in layers]
    faces = []
    for a, b in zip(chosen, chosen[1:]):
        if any(s['quality'] == 'INVALID' for s in (a, b)):
            continue
        for k in range(a['total_bins']):
            nxt = (k+1) % a['total_bins']
            keys = ((a['ch'], k), (a['ch'], nxt), (b['ch'], k), (b['ch'], nxt))
            if all(key in lookup for key in keys):
                i, j, m, n = [lookup[key] for key in keys]
                faces.extend(((i, j, m), (j, n, m)))
    preview['faces'] = faces
    return preview


def reconstruct(metadata, records):
    par = ScanParameters(**metadata["parameters"])
    z = validate_calibration(metadata["calibration"], metadata["length_mm"], metadata["board_origin_mm"], metadata["mode"] == "REAL")
    metadata = dict(metadata, calibration=with_manual_offset_provenance(metadata["calibration"]))
    trial = is_real_trial(metadata["calibration"])
    cfg = dict(ALGORITHM, **metadata.get("algorithm", {}))
    groups = defaultdict(list)
    duplicate_or_conflict = False
    indexed = {}
    for row in records:
        index = row["row"]
        if (index in indexed or (row["k"]*8+row["ch"])*par.repeats+row["rep"] != index or
                not 0 <= row["k"] < par.points+par.closure or not 0 <= row["ch"] < 8 or
                not 0 <= row["rep"] < par.repeats or
                row["target_mdeg"] != row["k"]*360000//par.points or
                ("session" in metadata and row["session"] != metadata["session"]) or
                ("scan_id" in metadata and row["scan_id"] != metadata["scan_id"])):
            duplicate_or_conflict = True
        indexed[index] = row
        groups[row["k"], row["ch"]].append(row)
    transport = bool(metadata.get("transfer_complete") and metadata.get("status") == "COMPLETE"
                     and not duplicate_or_conflict and set(indexed) == set(range(par.expected_rows)))
    points, sections, interpolation = [], [], []
    for ch, cal in enumerate(metadata["calibration"]["channels"]):
        bins = []
        errors = []
        for k in range(par.points+par.closure):
            samples = groups[k, ch]
            valid = [r for r in samples if r["quality"] == 0 and cal["validated_min_mm"] <= r["d_raw_mm"] <= cal["validated_max_mm"]
                     and cal["H_mm"]-(r["d_raw_mm"]-cal["offset_mm"]) > 0]
            if is_real_trial(metadata["calibration"]) and ch == 1:
                valid = []  # Intentionally excluded, even if a peer incorrectly marks it quality=0.
            angles = [r["actual_mdeg"] for r in valid]
            angle = float(np.median(angles)) if angles else None
            if (not valid or (not trial and (len(valid) < math.ceil(par.repeats/2) or
                abs((angle if angle is not None else 1e9)-k*360000/par.points) > cfg["angle_tolerance_mdeg"] or
                (angles and max(angles)-min(angles) > cfg["spread_tolerance_mdeg"])))):
                bins.append(None)
            else:
                distance = float(np.median([r["d_raw_mm"] for r in valid]))
                bins.append(dict(r=cal["H_mm"]-distance+cal["offset_mm"], angle=angle, distance=distance, source="MEASURED"))
        closure_error = None
        if par.closure:
            if bins[0] is None or bins[-1] is None:
                errors.append("缺少有效起点或闭合组")
            else:
                closure_error = abs(bins[-1]["distance"]-bins[0]["distance"])
                if closure_error > cfg["closure_tolerance_mm"]:
                    errors.append("闭合距离超差")
                if abs(bins[-1]["angle"]-bins[0]["angle"]-360000) > cfg["angle_tolerance_mdeg"]:
                    errors.append("闭合实际角度超差")
        bins = bins[:par.points]
        measured = sum(b is not None for b in bins)
        original = list(bins)
        interpolated = 0
        if not trial and measured/par.points >= cfg["min_valid_ratio"]:
            for k, b in enumerate(original):
                if b is not None:
                    continue
                left, right = original[(k-1) % par.points], original[(k+1) % par.points]
                if left is None or right is None:
                    continue
                la, ra = left["angle"], right["angle"]
                if k == 0:
                    la -= 360000
                if k == par.points-1:
                    ra += 360000
                gap = ra-la
                angle = k*360000/par.points
                if 0 < gap <= cfg["max_interpolation_gap_deg"]*1000 and la < angle < ra:
                    weight = (angle-la)/gap
                    bins[k] = dict(r=left["r"]*(1-weight)+right["r"]*weight, angle=angle, source="INTERPOLATED")
                    interpolated += 1
                    interpolation.append(dict(ch=ch, k=k, left_k=(k-1) % par.points, right_k=(k+1) % par.points,
                                              method="periodic_linear_radial", weight=weight))
        if any(b is None for b in bins):
            errors.append("缺失角度不能按孤立插值规则修复")
        angles = [b["angle"] for b in bins if b]
        if any(a >= b for a, b in zip(angles, angles[1:])):
            errors.append("实际角度不严格单调")
        if duplicate_or_conflict:
            errors.append("重复或冲突索引")
        section_points = []
        for k, b in enumerate(bins):
            if b is None:
                continue
            theta = b["angle"]*math.pi/180000
            point = dict(ch=ch, k=k, x_mm=b["r"]*math.cos(theta), y_mm=-b["r"]*math.sin(theta),
                         z_mm=z[ch], point_source=b["source"], actual_mdeg=b["angle"], radius_mm=b["r"])
            section_points.append(point)
        points.extend(section_points)
        xy = [(p["x_mm"], p["y_mm"]) for p in section_points]
        area = area_polygon(xy) if len(xy) == par.points or (trial and len(xy) >= 3) else None
        if area is not None and (area <= 0 or self_intersects(xy)):
            errors.append("轮廓自交或面积非正")
        if trial and area is not None and (area <= 0 or self_intersects(xy)):
            area = None
        quality = ("PARTIAL" if section_points else "INVALID") if trial and errors else ("INVALID" if errors else ("INTERPOLATED" if interpolated else "FULL"))
        sections.append(dict(ch=ch, z=z[ch], area_mm2=area if quality != "INVALID" else None,
                             d_area_mm=math.sqrt(4*area/math.pi) if area is not None and quality != "INVALID" else None,
                             **circle_fit(xy), valid_bins=measured, total_bins=par.points, interpolated_bins=interpolated,
                             closure_error_mm=closure_error, quality=quality, errors=errors))
    valid = not trial and transport and all(s["quality"] != "INVALID" for s in sections)
    length = metadata["length_mm"]
    summary = dict(mode=metadata["mode"], completion=metadata.get("status", "UNKNOWN"), transfer_complete=transport,
                   result_valid=valid, units=dict(length="mm", area="mm2", volume="mm3"),
                   length_mm=length, measured_span_mm=z[-1]-z[0],
                   left_estimated_mm=z[0], right_estimated_mm=length-z[-1],
                   end_assumption="两端未测区域以最近截面恒定延伸；非检尺标准、非去皮尺寸",
                   v_sample_mm3=None, d_sample_mm=None, v_est_mm3=None, d_eq_mm=None,
                   sections=sections, algorithm=cfg, interpolation_sources=interpolation,
                   preview_status="尚未渲染；可使用桌面界面导出PNG")
    calibration = metadata["calibration"]
    if calibration.get("manual_offset_adjustments"):
        summary.update(manual_offset_adjustments=calibration["manual_offset_adjustments"],
                       manual_offset_notice=calibration["manual_offset_notice"])
    if calibration.get("test_only") or calibration.get("calibration_procedure", {}).get("test_only"):
        summary.update(test_only=True, measurement_notice="程序联调测试，含估计/未验证标定参数，不可用于真实尺寸验收",
                       estimated_calibration_channels=calibration.get("calibration_procedure", {}).get("estimated_channels", []))
    disabled = calibration.get("simulation_disabled_channels", []) if calibration.get("test_only") and metadata["mode"] == "SIMULATION" else []
    trial = is_real_trial(calibration)
    if trial:
        disabled = [1]
        summary.update(trial_only=True, disabled_channels=[1], measurement_notice="七路实物联调，精度和距离范围未验证；CH1禁用，整根结果仅作估算，不可用于尺寸验收")
        if calibration.get("calibration_procedure", {}).get("estimated_channels"):
            summary.update(estimated_calibration_channels=[1],
                           calibration_notice=f"第二路占位偏差来源wire通道{calibration['channels'][1].get('estimated_from_channels', [0, 2])}的均值；不生成该路实测读数")
    if disabled:
        active = [s for s in sections if s["ch"] not in disabled]
        if trial:
            active = [s for s in active if s["area_mm2"] is not None]
        passed = transport and (bool(points) if trial else all(s["quality"] != "INVALID" for s in active))
        summary.update(simulation_disabled_channels=disabled, test_flow_passed=passed,
                       test_d_eq_mm=None, test_v_est_mm3=None,
                       test_axial_assumption="仅流程估算：跨缺失CH1按相邻有效截面面积作线性积分；不生成CH1轮廓，三维保留缺口")
        if (passed and not trial) or (trial and len(active) >= 2):
            volume = sum((a["area_mm2"]+b["area_mm2"])/2*(b["z"]-a["z"]) for a,b in zip(active,active[1:]))
            volume += active[0]["area_mm2"]*active[0]["z"]+active[-1]["area_mm2"]*(length-active[-1]["z"])
            summary.update(test_v_est_mm3=volume, test_d_eq_mm=math.sqrt(4*volume/(math.pi*length)))
        if trial:
            summary.update(trial_flow_passed=summary.pop("test_flow_passed"),
                           trial_d_eq_mm=summary.pop("test_d_eq_mm"), trial_v_est_mm3=summary.pop("test_v_est_mm3"),
                           trial_axial_assumption=summary.pop("test_axial_assumption"))
            summary.pop("simulation_disabled_channels")
            summary.update(trial_reconstruction_available=bool(points),
                           available_channels=[s["ch"] for s in sections if s["valid_bins"]],
                           unavailable_channels=[s["ch"] for s in sections if not s["valid_bins"]],
                           reconstructed_point_count=len(points),
                           trial_axial_assumption="联调估算：缺失角度用已收到点围成多边形估面积；缺失轴向截面按相邻可用面积线性积分；缺口不造实测点",
                           measurement_notice="按实际有效数据重建，缺失通道/角度保留缺口，精度未验证，整根结果仅作估算")
            summary["disabled_channels"] = summary["unavailable_channels"]
    if valid:
        a = [s["area_mm2"] for s in sections]
        v_sample = sum((a[i]+a[i+1])/2*(z[i+1]-z[i]) for i in range(7))
        v_est = a[0]*z[0]+v_sample+a[-1]*(length-z[-1])
        summary.update(v_sample_mm3=v_sample, d_sample_mm=math.sqrt(4*v_sample/(math.pi*(z[-1]-z[0]))),
                       v_est_mm3=v_est, d_eq_mm=math.sqrt(4*v_est/(math.pi*length)))
    # Only connect adjacent valid sections; same k, measured z, no centering/stretching.
    lookup = {(p["ch"], p["k"]): i for i, p in enumerate(points)}
    faces = []
    if transport or trial:
        for ch in range(7):
            if not trial and any(sections[c]["quality"] == "INVALID" for c in (ch, ch+1)):
                continue
            for k in range(par.points):
                keys = ((ch, k), (ch, (k+1) % par.points), (ch+1, k), (ch+1, (k+1) % par.points))
                if any(key not in lookup for key in keys):
                    continue
                a, b, c, d = [lookup[key] for key in keys]
                faces.extend(((a, b, c), (b, d, c)))
    return dict(summary=summary, points=points, faces=faces)

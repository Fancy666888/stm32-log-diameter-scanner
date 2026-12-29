from datetime import datetime
from pathlib import Path
from .geometry import reconstruct
from .storage import atomic_json, read_session, write_csv

SECTION_COLUMNS = "ch z area_mm2 d_area_mm d_fit_mm cx_mm cy_mm fit_rms_mm valid_bins total_bins interpolated_bins closure_error_mm quality".split()
POINT_COLUMNS = "ch k x_mm y_mm z_mm point_source".split()


def write_ply(path, result):
    points, faces = result["points"], result["faces"]
    with Path(path).open("w", encoding="ascii", newline="\n") as f:
        f.write("ply\nformat ascii 1.0\ncomment units mm; measured axial span; no centering\n")
        f.write(f"element vertex {len(points)}\nproperty float x\nproperty float y\nproperty float z\nproperty uchar interpolated\n")
        f.write(f"element face {len(faces)}\nproperty list uchar int vertex_indices\nend_header\n")
        for p in points:
            f.write(f'{p["x_mm"]:.9f} {p["y_mm"]:.9f} {p["z_mm"]:.9f} {int(p["point_source"] != "MEASURED")}\n')
        for a, b, c in faces:
            f.write(f"3 {a} {b} {c}\n")


def export_result(folder, result):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    extra = ["source_scan", "source_channel"] if result["summary"].get("multi_position") else []
    write_csv(folder / "sections.csv", SECTION_COLUMNS + extra, result["summary"]["sections"])
    write_csv(folder / "points.csv", POINT_COLUMNS + extra, result["points"])
    atomic_json(folder / "summary.json", result["summary"])
    atomic_json(folder / "analysis.json", result)
    write_ply(folder / "model.ply", result)
    if result['summary'].get('display_neighbor_interpolation', {}).get('enabled'):
        from .geometry import neighbor_channel_preview
        preview = neighbor_channel_preview(result, result['summary']['display_neighbor_interpolation'].get('source_channels'))
        atomic_json(folder/'neighbor_preview.json', preview)
        write_csv(folder/'neighbor_preview_points.csv', POINT_COLUMNS + extra + ['estimated_from_channels', 'estimation_method'], preview['points'])
        write_ply(folder/'neighbor_preview.ply', preview)
    return folder


def analyze_session(path, calibration=None, history=False):
    path = Path(path)
    if (path/"multi_position.json").exists():
        from .multi_position import reopen_multi
        return reopen_multi(path, calibration)
    metadata, records = read_session(path)
    if calibration is not None:
        metadata["calibration"] = calibration
        history = True
    from .config import validate_calibration, with_manual_offset_provenance
    metadata["z_mm"] = validate_calibration(metadata["calibration"], metadata["length_mm"], metadata["board_origin_mm"], metadata["mode"] == "REAL")
    metadata["calibration"] = with_manual_offset_provenance(metadata["calibration"])
    result = reconstruct(metadata, records)
    folder = path
    if history:
        import uuid
        folder = path / ("analysis_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6])
        folder.mkdir()
        atomic_json(folder / "analysis_metadata.json", metadata)
        import shutil
        for name in ("metadata.json", "raw.csv", "wire.jsonl"):
            if (path/name).exists():
                shutil.copy2(path/name, folder/name)
    export_result(folder, result)
    return result, folder

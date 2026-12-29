"""All acquisition IO runs on the acquisition worker, never the Qt thread."""
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import uuid

RAW_COLUMNS = "session scan_id row k ch rep device_ms target_mdeg actual_mdeg d_raw_mm quality sensor_status rx_utc".split()


def utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def write_csv(path, columns, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


class SessionStore:
    def __init__(self, root, metadata):
        identifier = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", metadata["identifier"]).strip(" .")[:48] or "原木"
        self.path = Path(root) / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + identifier + "_" + uuid.uuid4().hex[:10])
        self.path.mkdir(parents=True, exist_ok=False)
        self.metadata = dict(metadata, created_utc=utc(), status="PREPARED", software_version="1.0.0", protocol_version=1)
        self.raw = self.wire = None
        self.closed = False
        try:
            atomic_json(self.path / "metadata.json", self.metadata)
            self.raw = (self.path / "raw.csv").open("w", encoding="utf-8-sig", newline="")
            self.writer = csv.DictWriter(self.raw, RAW_COLUMNS)
            self.writer.writeheader()
            self.raw.flush()
            self.wire = (self.path / "wire.jsonl").open("w", encoding="utf-8", newline="\n")
        except Exception:
            self.close()
            raise

    def log(self, direction, wire, error=None):
        if self.closed:
            return
        value = dict(utc=utc(), direction=direction, wire=wire.decode("ascii", errors="backslashreplace"), hex=wire.hex())
        if error:
            value["error"] = error
        self.wire.write(json.dumps(value, ensure_ascii=False) + "\n")
        self.wire.flush()

    def append(self, record):
        self.writer.writerow(record)
        self.raw.flush()  # Required ordering: return only after flush, then caller DACKs.

    def finish(self, status, **details):
        self.metadata.update(status=status, ended_utc=utc(), **details)
        for f in (self.raw, self.wire):
            if f and not f.closed:
                f.flush()
                os.fsync(f.fileno())
        atomic_json(self.path / "metadata.json", self.metadata)

    def close(self):
        for f in (self.raw, self.wire):
            if f and not f.closed:
                try:
                    f.close()
                except OSError:
                    pass  # Any acquisition IO failure has already interrupted the scan.
        self.closed = True


def read_session(path):
    path = Path(path)
    meta_path = path / "analysis_metadata.json" if (path / "analysis_metadata.json").exists() else path / "metadata.json"
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    with (path / "raw.csv").open(encoding="utf-8-sig", newline="") as f:
        records = [{k: v if k == "rx_utc" else int(v) for k, v in row.items()} for row in csv.DictReader(f)]
    return metadata, records

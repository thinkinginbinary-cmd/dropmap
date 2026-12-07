"""Load a retention curve from a YouTube Studio "Advanced mode" export.

Works with Manager / Editor / Viewer access: anyone who can open the video's
analytics in Studio can download this. No API, no OAuth.

How to get the file
-------------------
Studio → video → Analytics → Advanced mode → Report: "Audience retention"
→ download icon → "Comma-separated values (.csv)". You get one zip, e.g.
``Audience retention 2021-01-06_2026-12-07 <title>.zip``, holding:

    All.csv                               Video position (%), Absolute audience retention (%)
    Detailed activity.csv                 Video position (%), Started watching, Stopped watching,
                                          Number of times that each moment was seen
    Organic.csv                           ... retention (%), Compared to other videos (%)
    New and returning viewers.csv         long format: position, segment, retention
    Subscribers and non-subscribers.csv   long format
    New, casual and regular viewers.csv   long format
    Organic and paid traffic.csv          long format
    Skippable video ad.csv, Video discovery ad.csv, ...

Positions run 0..99: position p is the window p% .. p+1% of the video,
the same 100 buckets the Analytics API returns.

The export does not contain the video length, so pass ``duration_s``
(or ``--duration 11:20`` on the CLI). Later steps read it from the video file.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from typing import Optional

from dropmap.models import RetentionCurve, RetentionPoint

POS = "Video position (%)"
RET = "Absolute audience retention (%)"
REL = "Compared to other videos (%)"
STARTED = "Started watching"
STOPPED = "Stopped watching"
SEEN = "Number of times that each moment was seen"

_NAME_RE = re.compile(r"Audience retention (\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2}) (.+?)(?: \(\d+\))?\.zip$")


def parse_duration(value: str | float | int) -> float:
    """'11:20' -> 680.0, '1:02:03' -> 3723.0, 680 -> 680.0"""
    if isinstance(value, (int, float)):
        return float(value)
    parts = [float(p) for p in str(value).strip().split(":")]
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def _read_files(source: str | Path) -> dict[str, str]:
    """Return {filename: text} from a zip or an unzipped folder."""
    source = Path(source)
    files: dict[str, str] = {}
    if source.is_dir():
        for f in source.glob("*.csv"):
            files[f.name] = f.read_text(encoding="utf-8-sig")
    elif zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as z:
            for name in z.namelist():
                if name.lower().endswith(".csv"):
                    files[Path(name).name] = z.read(name).decode("utf-8-sig")
    else:
        raise ValueError(f"{source} is neither a Studio export zip nor a folder of CSVs")
    if "All.csv" not in files:
        raise ValueError(f"{source} has no All.csv. Is this an 'Audience retention' export "
                         f"from Studio Advanced mode?")
    return files


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def _num(s: str) -> Optional[float]:
    s = (s or "").strip().replace(",", "")
    return float(s) if s else None


def _wide(text: str, col: str) -> dict[int, float]:
    return {int(r[POS]): v for r in _rows(text) if (v := _num(r.get(col, ""))) is not None}


def _long(text: str) -> dict[str, dict[int, float]]:
    """Long-format file (position, segment, retention) -> {segment: {pos: ratio}}."""
    rows = _rows(text)
    if not rows:
        return {}
    seg_col = next(c for c in rows[0] if c not in (POS, RET))
    out: dict[str, dict[int, float]] = {}
    for r in rows:
        v = _num(r[RET])
        if v is not None:
            out.setdefault(r[seg_col], {})[int(r[POS])] = v / 100
    return out


def info_from_filename(path: str | Path) -> dict:
    m = _NAME_RE.search(Path(path).name)
    if not m:
        return {}
    return {"start_date": m.group(1), "end_date": m.group(2), "title": m.group(3)}


def load_studio_export(source: str | Path, duration_s: float | str,
                       video_id: str = "", title: Optional[str] = None) -> RetentionCurve:
    """Studio export zip (or folder) + video length -> RetentionCurve."""
    duration = parse_duration(duration_s)
    files = _read_files(source)

    watch = {p: v / 100 for p, v in _wide(files["All.csv"], RET).items()}
    relative = _wide(files["Organic.csv"], REL) if "Organic.csv" in files else {}

    started = stopped = seen = {}
    if "Detailed activity.csv" in files:
        det = files["Detailed activity.csv"]
        started, stopped, seen = _wide(det, STARTED), _wide(det, STOPPED), _wide(det, SEEN)

    n = max(watch) + 1  # 100
    points = []
    for p in sorted(watch):
        points.append(RetentionPoint(
            ratio=(p + 1) / n,
            start_s=round(p / n * duration, 3),
            end_s=round((p + 1) / n * duration, 3),
            watch_ratio=watch[p],
            # Not the API's 0-1 percentile: Studio's value can be negative
            # (below typical) or above 100, so it gets its own field.
            vs_typical=relative.get(p),
            started_watching=int(started[p]) if p in started else None,
            stopped_watching=int(stopped[p]) if p in stopped else None,
            segment_impressions=int(seen[p]) if p in seen else None,
        ))

    segments: dict[str, list[Optional[float]]] = {}
    for fname, text in files.items():
        if fname in ("All.csv", "Detailed activity.csv"):
            continue
        header = text.split("\n", 1)[0]
        if header.count(",") == 2 and REL not in header:      # long format
            for seg, vals in _long(text).items():
                segments.setdefault(seg, [vals.get(p) for p in range(n)])
        else:                                                   # single wide segment
            seg = fname[:-4]
            vals = {p: v / 100 for p, v in _wide(text, RET).items()}
            segments.setdefault(seg, [vals.get(p) for p in range(n)])

    meta = info_from_filename(source)
    return RetentionCurve(
        video_id=video_id,
        duration_s=duration,
        source="studio_csv",
        start_date=meta.get("start_date"),
        end_date=meta.get("end_date"),
        title=title or meta.get("title"),
        filters={"files": ",".join(sorted(files)),
                 "note": "Studio's Detailed activity only counts views from 2023-01-03 onward"
                 if started else "no Detailed activity.csv: leave-vs-skip unavailable"},
        points=points,
        segments=segments,
    )

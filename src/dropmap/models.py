"""Shared data model: one retention curve, independent of where it came from.

Every ingest source (Analytics API, Studio CSV, screenshot) produces a
``RetentionCurve``. Downstream steps (feature extraction, drop detection,
reports) only ever see this type.

Precision note
--------------
YouTube reports retention in at most 100 buckets of the video's length.
On a 10-minute video one bucket covers 6 seconds, so a drop can only be
placed *inside a window*, never on an exact frame. Each ``RetentionPoint``
therefore carries a ``start_s``/``end_s`` window instead of a single time.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class RetentionPoint:
    ratio: float                     # elapsedVideoTimeRatio, 0.01 .. 1.0
    start_s: float                   # window start in seconds
    end_s: float                     # window end in seconds
    watch_ratio: float               # audienceWatchRatio (can exceed 1.0 with rewatches)
    relative_performance: Optional[float] = None   # 0 worst .. 0.5 median .. 1 best
    started_watching: Optional[int] = None         # playbacks whose FIRST segment was this one
    stopped_watching: Optional[int] = None         # playbacks whose LAST segment was this one
    segment_impressions: Optional[int] = None      # times this segment was viewed
    vs_typical: Optional[float] = None             # Studio "Compared to other videos (%)": <0 = below typical

    @property
    def exit_rate(self) -> Optional[float]:
        """Share of viewings of this window that ended the playback here.

        This is the "left the video" signal. A curve dip with a LOW exit rate
        and a later rise in ``started_watching`` points to skipping ahead,
        not leaving.
        """
        if self.stopped_watching is None or not self.segment_impressions:
            return None
        return self.stopped_watching / self.segment_impressions

    @property
    def entry_rate(self) -> Optional[float]:
        """Share of viewings of this window that *began* here (seek / skip target)."""
        if self.started_watching is None or not self.segment_impressions:
            return None
        return self.started_watching / self.segment_impressions


@dataclass
class RetentionCurve:
    video_id: str
    duration_s: float
    source: str                       # "analytics_api" | "studio_csv" | "screenshot"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    filters: dict = field(default_factory=dict)
    title: Optional[str] = None
    points: list[RetentionPoint] = field(default_factory=list)
    # Optional per-audience curves (Studio export): {"New viewers": [ratio per window], ...}
    segments: dict[str, list[Optional[float]]] = field(default_factory=dict)

    @property
    def window_s(self) -> float:
        """Typical bucket width in seconds (the best precision this data allows)."""
        if len(self.points) < 2:
            return self.duration_s
        return self.duration_s * (self.points[1].ratio - self.points[0].ratio)

    # ---- serialisation -------------------------------------------------
    def to_dict(self) -> dict:
        d = asdict(self)
        for p_dict, p in zip(d["points"], self.points):
            p_dict["exit_rate"] = p.exit_rate
            p_dict["entry_rate"] = p.entry_rate
        d["window_s"] = self.window_s
        return d

    def save_json(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2))

    def save_csv(self, path: str | Path) -> None:
        rows = self.to_dict()["points"]
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    @classmethod
    def load_json(cls, path: str | Path) -> "RetentionCurve":
        d = json.loads(Path(path).read_text())
        d.pop("window_s", None)
        pts = []
        for p in d.pop("points"):
            p.pop("exit_rate", None)
            p.pop("entry_rate", None)
            pts.append(RetentionPoint(**p))
        return cls(points=pts, **d)

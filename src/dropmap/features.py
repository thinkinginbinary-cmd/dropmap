"""Measure what is happening on screen and in the audio, second by second.

Everything here uses ffmpeg (no GPU, no model downloads), so it runs on an
8 GB laptop. Frames are decoded tiny (64x36 grey) at a few fps, which is
enough to see cuts and motion but cheap to compute.

Outputs a ``VideoFeatures`` with:
  cuts            list of cut times (s)
  change          per-sample visual change score (0 = frozen frame)
  loudness_db     per-sample audio level
  captions        list of (start, end, text)
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

W, H = 64, 36


@dataclass
class Caption:
    start: float
    end: float
    text: str


@dataclass
class VideoFeatures:
    duration_s: float
    fps: float                           # sample rate of `change` / `loudness_db`
    change: np.ndarray                   # mean abs pixel diff between samples, 0..255
    loudness_db: np.ndarray              # RMS in dBFS per sample
    cuts: list[float] = field(default_factory=list)
    captions: list[Caption] = field(default_factory=list)

    # ---- queries used by the notes ---------------------------------------
    def _idx(self, t: float) -> int:
        return int(np.clip(round(t * self.fps), 0, len(self.change) - 1))

    def shot_at(self, t: float) -> tuple[float, float]:
        """(start, end) of the shot containing time t."""
        edges = [0.0] + self.cuts + [self.duration_s]
        for a, b in zip(edges, edges[1:]):
            if a <= t < b:
                return a, b
        return edges[-2], edges[-1]

    def static_run_at(self, t: float, thresh: float = 1.5) -> tuple[float, float]:
        """Longest stretch around t where the picture barely changes."""
        i = self._idx(t)
        if self.change[i] > thresh:
            return t, t
        a = b = i
        while a > 0 and self.change[a - 1] <= thresh:
            a -= 1
        while b < len(self.change) - 1 and self.change[b + 1] <= thresh:
            b += 1
        return a / self.fps, (b + 1) / self.fps

    def mean_change(self, a: float, b: float) -> float:
        return float(self.change[self._idx(a):max(self._idx(b), self._idx(a) + 1)].mean())

    def quiet_spans(self, a: float, b: float, db: float = -45, min_len: float = 0.6) -> list[tuple[float, float]]:
        """Near-silent stretches inside [a, b]."""
        out, start = [], None
        for i in range(self._idx(a), self._idx(b) + 1):
            q = self.loudness_db[i] < db
            if q and start is None:
                start = i
            if (not q or i == self._idx(b)) and start is not None:
                end = i if not q else i + 1
                if (end - start) / self.fps >= min_len:
                    out.append((start / self.fps, end / self.fps))
                start = None
        return out

    def words_in(self, a: float, b: float) -> str:
        return " ".join(c.text for c in self.captions if c.end > a and c.start < b).strip()

    def speech_rate(self, a: float, b: float) -> float:
        """Words per second in [a, b], counting only caption starts inside it."""
        words = sum(len(re.findall(r"[\w']+", c.text)) for c in self.captions
                    if a <= c.start < b and not c.text.startswith("["))
        return words / max(b - a, 1e-6)


# --------------------------------------------------------------------------
def probe_duration(video: str | Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(video)], capture_output=True, text=True, check=True)
    return float(json.loads(out.stdout)["format"]["duration"])


def visual_change(video: str | Path, fps: float = 4.0) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(video), "-vf",
           f"fps={fps},scale={W}:{H}:flags=area,format=gray", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(np.float32)
    diff = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    return np.concatenate([[diff[0] if len(diff) else 0.0], diff])


def detect_cuts(change: np.ndarray, fps: float, k: float = 6.0, floor: float = 12.0,
                min_gap: float = 0.5) -> list[float]:
    """A cut = a change spike far above the local typical change."""
    cuts: list[float] = []
    win = int(fps * 3)
    for i, v in enumerate(change):
        lo, hi = max(0, i - win), min(len(change), i + win + 1)
        local = np.median(change[lo:hi])
        if v > floor and v > k * max(local, 1.0):
            t = i / fps
            if not cuts or t - cuts[-1] >= min_gap:
                cuts.append(round(t, 2))
    return cuts


def detect_cuts_scenedetect(video: str | Path) -> Optional[list[float]]:
    """Content-aware cut detection (PySceneDetect). Handles moving stock footage
    much better than raw pixel change. Returns None if it is not installed."""
    try:
        from scenedetect import SceneManager, open_video
        from scenedetect.detectors import AdaptiveDetector, ContentDetector
    except ImportError:
        return None
    # Two detectors, merged: Adaptive copes with camera motion, Content catches
    # hard cuts that Adaptive misses after a fast-moving shot.
    v = open_video(str(video))
    sm = SceneManager()
    sm.auto_downscale = True
    sm.add_detector(AdaptiveDetector())
    sm.add_detector(ContentDetector(threshold=22, min_scene_len=8))
    sm.detect_scenes(v)
    secs = lambda tc: tc.seconds if hasattr(tc, "seconds") else tc.get_seconds()
    raw = sorted(secs(s[0]) for s in sm.get_scene_list()[1:])
    cuts: list[float] = []
    for c in raw:
        if not cuts or c - cuts[-1] >= 0.4:
            cuts.append(round(c, 2))
    return cuts


def loudness(video: str | Path, fps: float = 4.0, sr: int = 8000) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", str(sr),
           "-f", "s16le", "-"]
    pcm = np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.int16)
    hop = int(sr / fps)
    n = len(pcm) // hop
    blocks = pcm[: n * hop].astype(np.float32).reshape(n, hop) / 32768.0
    rms = np.sqrt((blocks ** 2).mean(axis=1)) + 1e-9
    return 20 * np.log10(rms)


# ---- captions ------------------------------------------------------------
def _ts(s: str) -> float:
    s = s.strip().replace(",", ".")
    parts = [float(p) for p in s.split(":")]
    v = 0.0
    for p in parts:
        v = v * 60 + p
    return v


def load_captions(path: str | Path, duration_s: Optional[float] = None) -> list[Caption]:
    """Read .srt / .vtt / .tsv (start<TAB>text) / TubeAlfred-style .json."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    caps: list[Caption] = []
    if path.suffix == ".json":
        data = json.loads(text)
        items = data.get("transcript") or data.get("data", {}).get("transcript") or data
        for it in items:
            caps.append(Caption(float(it["start_ms"]) / 1000, float(it["end_ms"]) / 1000, it["text"]))
    elif path.suffix in (".srt", ".vtt"):
        for block in re.split(r"\n\s*\n", text):
            m = re.search(r"([\d:.,]+)\s*-->\s*([\d:.,]+)", block)
            if m:
                body = block[m.end():].strip()
                caps.append(Caption(_ts(m.group(1)), _ts(m.group(2)), re.sub(r"<[^>]+>", "", body)))
    else:  # tsv: start<TAB>text, end = next start
        rows = [l.split("\t", 1) for l in text.splitlines() if "\t" in l]
        for i, (s, t) in enumerate(rows):
            end = float(rows[i + 1][0]) if i + 1 < len(rows) else (duration_s or float(s) + 3)
            caps.append(Caption(float(s), end, t.strip()))
    # Auto-captions overlap (rolling lines): clip each to the next start.
    caps.sort(key=lambda c: c.start)
    for a, b in zip(caps, caps[1:]):
        a.end = min(a.end, b.start) if b.start > a.start else a.end
    return caps


def extract(video: str | Path, captions: Optional[str | Path] = None, fps: float = 4.0) -> VideoFeatures:
    dur = probe_duration(video)
    ch = visual_change(video, fps)
    ld = loudness(video, fps)
    n = min(len(ch), len(ld))
    ch, ld = ch[:n], ld[:n]
    return VideoFeatures(
        duration_s=dur, fps=fps, change=ch, loudness_db=ld,
        cuts=detect_cuts_scenedetect(video) or detect_cuts(ch, fps),
        captions=load_captions(captions, dur) if captions else [],
    )


def grab_frame(video: str | Path, t: float, out: str | Path, width: int = 320) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(video),
                    "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(out)], check=True)
    return Path(out)

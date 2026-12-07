"""Find the windows where the curve falls more than expected, label them, and
write plain-language notes about what is on screen and being said.

Expected fall
-------------
Retention always slides down a bit. A window only counts as a drop when its
fall is bigger than the typical fall of its neighbours (rolling median over
about +/- 5 windows). ``excess`` is that difference, in share of audience.

Leave vs skip (needs Started/Stopped watching)
---------------------------------------------
  exit_rate  = stopped / seen   -> people ended the playback here
  entry_rate = started / seen   -> people jumped in here (seek target)

  LEFT     exit rate well above the video's typical exit rate
  SKIPPED  curve falls but exit rate is normal; viewers kept watching
           somewhere later (we point to the nearest entry spike after it)
  UNCLEAR  no entry/exit data, or neither signal stands out
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from dropmap.features import VideoFeatures
from dropmap.models import RetentionCurve, RetentionPoint

SECTION_RE = re.compile(r"\b(number\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b|#\s?\d+|"
                        r"next up|moving on|let'?s talk about|first of all|finally)", re.I)


def fmt(t: float) -> str:
    t = max(0, int(round(t)))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


@dataclass
class Drop:
    index: int
    point: RetentionPoint
    fall: float                 # share of audience lost in this window
    excess: float               # fall beyond the local expected fall
    kind: str                   # "LEFT" | "SKIPPED" | "UNCLEAR" | "INTRO" | "OUTRO"
    skip_to: Optional[float] = None
    notes: list[str] = field(default_factory=list)
    words: str = ""
    rank: int = 0
    jumped_in: bool = False     # entry spike in this or the previous 2 windows

    @property
    def start(self) -> float:
        return self.point.start_s

    @property
    def end(self) -> float:
        return self.point.end_s


def _falls(curve: RetentionCurve) -> np.ndarray:
    w = np.array([p.watch_ratio for p in curve.points])
    return np.concatenate([[1.0 - w[0] if w[0] < 1 else 0.0], w[:-1] - w[1:]])


def curve_median_exit(curve: RetentionCurve) -> float:
    n = len(curve.points)
    vals = [p.exit_rate for p in curve.points[int(n * 0.03): int(n * 0.95)] if p.exit_rate is not None]
    return float(np.median(vals)) if vals else float("nan")


def find_drops(curve: RetentionCurve, top: int = 8, half_window: int = 5,
               intro_pct: float = 0.03, outro_pct: float = 0.95) -> list[Drop]:
    pts = curve.points
    falls = _falls(curve)
    n = len(pts)
    expected = np.array([np.median(falls[max(0, i - half_window): i + half_window + 1]) for i in range(n)])
    excess = falls - expected

    exits = np.array([p.exit_rate if p.exit_rate is not None else np.nan for p in pts])
    entries = np.array([p.entry_rate if p.entry_rate is not None else np.nan for p in pts])
    has_rates = not np.all(np.isnan(exits))
    core = slice(int(n * intro_pct), int(n * outro_pct))
    med_exit = np.nanmedian(exits[core]) if has_rates else np.nan
    med_entry = np.nanmedian(entries[core]) if has_rates else np.nan

    # Candidates: biggest unexpected falls, plus windows where unusually many
    # playbacks END (a leave spot can hide in a gentle-looking stretch of curve).
    order = list(np.argsort(-excess))
    if has_rates:
        spikes = [i for i in np.argsort(-exits) if core.start <= i < core.stop and exits[i] >= 3 * med_exit]
        order = spikes[: max(2, top // 3)] + [i for i in order if i not in spikes[: max(2, top // 3)]]
    drops: list[Drop] = []
    for i in order:
        if len(drops) >= top:
            break
        if excess[i] <= 0 and not (has_rates and exits[i] >= 3 * med_exit):
            continue
        if any(abs(i - d.index) <= 1 for d in drops):   # merge neighbours into one drop
            continue
        ratio = pts[i].ratio
        if ratio <= intro_pct:
            kind = "INTRO"
        elif ratio > outro_pct:
            kind = "OUTRO"
        elif not has_rates:
            kind = "UNCLEAR"
        elif exits[i] >= 2.0 * med_exit:
            kind = "LEFT"
        else:
            kind = "SKIPPED" if exits[i] <= 1.4 * med_exit else "UNCLEAR"
        d = Drop(index=int(i), point=pts[i], fall=float(falls[i]), excess=float(excess[i]), kind=kind)
        if has_rates:
            d.jumped_in = bool(np.nanmax(entries[max(0, i - 2): i + 1]) >= 3 * med_entry)
        if kind == "SKIPPED":
            j = next((j for j in range(i + 1, min(n, i + 15)) if entries[j] >= 2.0 * med_entry), None)
            if j is not None:
                d.skip_to = pts[j].start_s
        drops.append(d)

    for r, d in enumerate(drops, 1):
        d.rank = r
    drops.sort(key=lambda d: d.start)
    return drops


def describe(drop: Drop, feats: Optional[VideoFeatures], curve: RetentionCurve) -> Drop:
    """Fill in words + diagnostic notes for one drop."""
    a, b = drop.start, drop.end
    p = drop.point
    n = drop.notes
    pct = lambda x: f"{x * 100:.1f}%"

    lead = {"LEFT": "viewers LEFT here",
            "SKIPPED": "viewers SKIPPED this part" + (f" (playbacks jump back in around {fmt(drop.skip_to)})" if drop.skip_to else ""),
            "UNCLEAR": "viewers dropped off (leave vs skip unclear)",
            "INTRO": "intro drop-off", "OUTRO": "end-screen / outro drop-off"}[drop.kind]
    if drop.excess > 0:
        n.append(f"Drop at {fmt(a)}–{fmt(b)}: {lead}. Lost {pct(drop.fall)} of the audience, "
                 f"{pct(drop.excess)} more than this part of the video usually loses.")
    else:
        shape = (f"lost only {pct(drop.fall)}" if drop.fall > 0
                 else "the curve even rises here, because viewers are jumping in")
        n.append(f"Exit spike at {fmt(a)}–{fmt(b)}: {lead}. The curve looks gentle ({shape}), "
                 f"but far more playbacks end here than elsewhere.")
    if drop.kind == "LEFT" and drop.jumped_in:
        n.append("Jump-and-leave: an unusual number of playbacks jump in just before or at this "
                 "part, then end here. Viewers came looking for something specific and left once they saw it.")
    if p.exit_rate is not None:
        n.append(f"{pct(p.exit_rate)} of viewings of this window ended here "
                 f"(typical for this video: {pct(curve_median_exit(curve))}).")
    if p.relative_performance is not None:
        n.append(f"Vs similar-length videos (API percentile): {p.relative_performance:.2f}.")
    if p.vs_typical is not None:
        n.append(f"Studio 'compared to other videos' here: {p.vs_typical:+.0f} (negative = below typical).")

    if feats is None:
        return drop

    s0, s1 = feats.shot_at((a + b) / 2)
    if s1 - s0 >= 8:
        n.append(f"Same shot for {s1 - s0:.0f} s ({fmt(s0)}–{fmt(s1)}): no cut or transition.")
    changes_in = [c for c in feats.shot_changes() if a <= c < b]
    if not changes_in and s1 - s0 < 8:
        n.append("No cut or transition inside this window.")
    for t, kind in feats.transitions:
        if a - 1 <= t < b:
            n.append(f"{kind.capitalize()} transition at {fmt(t)}.")
    run0, run1 = feats.static_run_at((a + b) / 2)
    if run1 - run0 >= 3:
        n.append(f"Picture almost frozen for {run1 - run0:.0f} s ({fmt(run0)}–{fmt(run1)}).")
    else:
        mc, vid = feats.mean_change(a, b), float(np.median(feats.change))
        if mc < 0.5 * vid:
            n.append(f"Low on-screen motion here ({mc / vid:.1f}× the video's usual).")

    quiet = feats.quiet_spans(max(0, a - 2), b)
    if quiet:
        q = max(quiet, key=lambda s: s[1] - s[0])
        n.append(f"Near-silence for {q[1] - q[0]:.1f} s at {fmt(q[0])}.")

    if feats.captions:
        drop.words = feats.words_in(a, b)
        if not drop.words or drop.words.strip("[] ").lower() == "music":
            n.append("No speech in this window (music or silence).")
        rate, typical = feats.speech_rate(a, b), feats.speech_rate(0, feats.duration_s)
        if drop.words and drop.words.strip("[] ").lower() != "music" and typical > 0:
            if rate < 0.6 * typical:
                n.append(f"Talking slows down: {rate:.1f} words/s vs {typical:.1f} usual.")
        # Section change just before / inside the window (list videos, chapters)
        caps = feats.captions
        for k, c in enumerate(caps):
            if c.end < a - 6 or c.start >= b:
                continue
            joined = " ".join(x.text for x in caps[k:k + 2])   # a phrase break can split "number | five"
            m = SECTION_RE.search(joined)
            if m and m.start() < len(c.text):
                t = c.time_of(m.start())
                if a - 6 <= t < b:
                    words = joined[m.start():].split()
                    n.append(f"New section starts at {fmt(t)}: “{' '.join(words[:5])}…”.")
                    break
    return drop


def analyse(curve: RetentionCurve, feats: Optional[VideoFeatures], top: int = 8) -> list[Drop]:
    return [describe(d, feats, curve) for d in find_drops(curve, top=top)]

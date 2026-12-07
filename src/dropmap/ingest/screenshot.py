"""Read a retention curve from a screenshot of the YouTube Studio graph.

For when all you have is an image: a client sends a screenshot, or it comes
from the Studio phone app. Exports and the API are more precise; use them
when you can.

How it works (no OCR, no model):
  1. Find the curve: the longest connected line of strongly coloured
     (blue / teal / violet) pixels. The grey "typical" band, grey gridlines,
     text and small legend dots are ignored.
  2. Find the horizontal gridlines inside the curve's span. The lowest one is 0%.
  3. You give the label of the TOP gridline (e.g. 105 or 120): one number,
     read off the image. Values are scaled linearly between 0% and that line.
  4. The curve's left and right ends are 0% and 100% of the video; read 100
     evenly spaced windows, like the API and the Studio export.

Precision depends on the image: about +/-1% of audience on a full-width
Advanced-mode chart, a few % on the small Engagement-tab card.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np

from dropmap.models import RetentionCurve, RetentionPoint


def _load(path: str | Path) -> np.ndarray:
    from PIL import Image
    return np.asarray(Image.open(path).convert("RGB")).astype(np.float32) / 255.0


def _curve_mask(img: np.ndarray) -> np.ndarray:
    r, g, b = img[..., 0], img[..., 1], img[..., 2]
    mx, mn = img.max(axis=2), img.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    # blue/teal/violet family: blue clearly above red. Loose on saturation
    # because thin anti-aliased / JPEG lines lose colour.
    return (sat > 0.15) & (mx > 0.35) & (b > 0.45) & (b >= g - 0.05) & (b > r + 0.1)


def _largest_span_component(mask: np.ndarray) -> np.ndarray:
    from scipy import ndimage
    # join small breaks along a thin line before picking the longest one
    joined = ndimage.binary_dilation(mask, structure=np.ones((3, 7)))
    lab, n = ndimage.label(joined, structure=np.ones((3, 3)))
    if n == 0:
        raise ValueError("No coloured curve found in the image.")
    best, best_span = 0, -1
    for k, sl in enumerate(ndimage.find_objects(lab), 1):
        span = sl[1].stop - sl[1].start
        if span > best_span:
            best, best_span = k, span
    return (lab == best) & mask


def _gridlines(img: np.ndarray, x0: int, x1: int, curve: np.ndarray) -> list[int]:
    """Candidate rows: a thin grey line darker than the rows above and below
    across much of the curve's width."""
    grey = img.mean(axis=2)
    sat = (img.max(axis=2) - img.min(axis=2))
    band = grey[:, x0:x1]
    w = x1 - x0
    rows = []
    for y in range(2, img.shape[0] - 2):
        line = band[y]
        # compare with rows 2 px away so 1-px and 2-px lines both count
        above, below = band[y - 2], band[y + 2]
        darker = (line < above - 0.015) & (line < below - 0.015) & (sat[y, x0:x1] < 0.12)
        if darker.sum() > 0.3 * w:
            rows.append(y)
    merged: list[int] = []
    for y in rows:                       # merge 2-px thick lines
        if merged and y - merged[-1] <= 2:
            continue
        merged.append(y)
    return merged


def _calibrate(cand: list[int], curve_bottom: int, curve_top: int) -> tuple[int, int]:
    """Pick the 0% line and the top gridline from candidate rows.

    Studio's gridlines are evenly spaced. The 0% line is the first candidate
    at or just below the curve's lowest point. The spacing is the most common
    gap from it to the lines above; lines that don't fall on that spacing
    (page dividers, card borders) are ignored, and a gridline hidden under the
    grey band is fine because multiples of the spacing still count.
    """
    below = [y for y in cand if y >= curve_bottom - 2]
    if not below:
        raise ValueError("Couldn't find the 0% line under the curve. Crop to the chart and try again.")
    zero = min(below)
    above = sorted([y for y in cand if 6 < zero - y], reverse=True)
    if not above:
        raise ValueError("Couldn't find gridlines above the curve. Crop to the chart and try again.")
    best = None
    for d in [zero - y for y in above[:4]]:     # try the nearest few lines as the spacing
        if d < 6:
            continue
        top, found, misses, k = zero, 0, 0, 1
        while misses < 2 and zero - k * d > -d:
            target = zero - k * d
            if any(abs(y - target) <= 3 for y in above):
                top, found, misses = min(above, key=lambda y: abs(y - target)), found + 1, 0
            else:
                misses += 1                      # one hidden line (e.g. under the grey band) is OK
            k += 1
        if top <= curve_top + 2 and (best is None or found > best[0]):
            best = (found, top, d)
    if best is None:
        raise ValueError("Couldn't find the top gridline above the curve. Crop to the chart and try again.")
    return best[1], zero


def trace(path: str | Path, top_value: float, debug: bool = False):
    img = _load(path)
    line = _largest_span_component(_curve_mask(img))
    ys, xs = np.nonzero(line)
    x0, x1 = int(xs.min()), int(xs.max())
    cand = _gridlines(img, x0, x1 + 1, line)
    y_top, y_zero = _calibrate(cand, curve_bottom=int(ys.max()), curve_top=int(ys.min()))
    # the curve lives between the top and bottom gridline; drop lines outside the chart
    vals = []
    for p in range(100):
        cx = x0 + (p + 0.5) / 100 * (x1 - x0)
        lo, hi = int(np.floor(cx - 1)), int(np.ceil(cx + 1))
        col = ys[(xs >= lo) & (xs <= hi)]
        if len(col) == 0:
            vals.append(np.nan)
            continue
        # the first window sits on the steep start of the curve: use its top
        y = float(col.min()) if p == 0 else float(np.median(col))
        vals.append((y_zero - y) / (y_zero - y_top) * top_value / 100.0)
    vals = np.array(vals)
    if np.isnan(vals).any():                       # fill small gaps
        idx = np.arange(100)
        ok = ~np.isnan(vals)
        vals = np.interp(idx, idx[ok], vals[ok])
    info = {"x0": x0, "x1": x1, "candidates": cand, "y_top": y_top, "y_zero": y_zero}
    return (vals, info) if debug else vals


def load_screenshot(path: str | Path, top_value: float, duration_s: float, video_id: str = "",
                    title: Optional[str] = None) -> RetentionCurve:
    vals = trace(path, top_value)
    pts = [RetentionPoint(ratio=(p + 1) / 100, start_s=round(p / 100 * duration_s, 3),
                          end_s=round((p + 1) / 100 * duration_s, 3), watch_ratio=float(v))
           for p, v in enumerate(vals)]
    return RetentionCurve(video_id=video_id, duration_s=duration_s, source="screenshot", title=title,
                          filters={"note": "traced from an image: approximate, no leave/skip data",
                                   "top_gridline": top_value},
                          points=pts)

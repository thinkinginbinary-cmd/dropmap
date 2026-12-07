"""Write the results: a self-contained HTML report and editor marker files."""

from __future__ import annotations

import base64
import html
import tempfile
from pathlib import Path
from typing import Optional

from dropmap.detect import Drop, fmt
from dropmap.features import VideoFeatures, grab_frame
from dropmap.models import RetentionCurve

COLORS = {"LEFT": "#d4380d", "SKIPPED": "#d48806", "UNCLEAR": "#7a7a7a",
          "INTRO": "#1d39c4", "OUTRO": "#531dab"}


def _img(path: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()


def _curve_svg(curve: RetentionCurve, drops: list[Drop], w: int = 900, h: int = 220) -> str:
    pad = 30
    top = max(1.05, max(p.watch_ratio for p in curve.points) * 1.05)
    X = lambda t: pad + (w - 2 * pad) * t / curve.duration_s
    Y = lambda v: h - pad - (h - 2 * pad) * v / top
    line = " ".join(f"{X((p.start_s + p.end_s) / 2):.1f},{Y(p.watch_ratio):.1f}" for p in curve.points)
    bands = "".join(
        f'<rect x="{X(d.start):.1f}" y="{pad}" width="{max(2, X(d.end) - X(d.start)):.1f}" '
        f'height="{h - 2 * pad}" fill="{COLORS[d.kind]}" opacity=".22"/>'
        f'<text x="{X(d.start):.1f}" y="{pad - 6}" font-size="11" fill="{COLORS[d.kind]}">#{d.rank}</text>'
        for d in drops)
    grid = "".join(f'<line x1="{pad}" x2="{w - pad}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#eee"/>'
                   f'<text x="2" y="{Y(v) + 4:.1f}" font-size="10" fill="#999">{int(v * 100)}%</text>'
                   for v in (0, .25, .5, .75, 1.0))
    ticks = "".join(f'<text x="{X(t):.1f}" y="{h - 8}" font-size="10" fill="#999" text-anchor="middle">{fmt(t)}</text>'
                    for t in [curve.duration_s * k / 6 for k in range(7)])
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="Retention curve">{grid}{bands}'
            f'<polyline fill="none" stroke="#1677ff" stroke-width="2" points="{line}"/>{ticks}</svg>')


def write_html(curve: RetentionCurve, drops: list[Drop], out: str | Path,
               video: Optional[str | Path] = None, feats: Optional[VideoFeatures] = None,
               frames_per_drop: int = 4) -> Path:
    out = Path(out)
    tmp = Path(tempfile.mkdtemp(prefix="dropmap_"))
    cards = []
    for d in sorted(drops, key=lambda d: d.rank):
        strip = ""
        if video:
            span = d.end - d.start
            times = [d.start + span * (k + 0.5) / frames_per_drop for k in range(frames_per_drop)]
            imgs = []
            for k, t in enumerate(times):
                f = grab_frame(video, t, tmp / f"d{d.rank}_{k}.jpg")
                imgs.append(f'<figure><img src="{_img(f)}" alt="Frame at {fmt(t)}"><figcaption>{fmt(t)}</figcaption></figure>')
            strip = f'<div class="strip">{"".join(imgs)}</div>'
        words = f'<blockquote>“{html.escape(d.words)}”</blockquote>' if d.words else ""
        notes = "".join(f"<li>{html.escape(n)}</li>" for n in d.notes)
        cards.append(f'''
<section class="card">
  <h2><span class="tag" style="background:{COLORS[d.kind]}">{d.kind}</span>
      #{d.rank} · {fmt(d.start)} – {fmt(d.end)}</h2>
  {strip}{words}<ul>{notes}</ul>
</section>''')

    cuts = f"{len(feats.cuts)} cuts detected" if feats else "no video analysed"
    meta = (f"{html.escape(curve.title or curve.video_id)} · {fmt(curve.duration_s)} · "
            f"source: {curve.source} · each window ≈ {curve.window_s:.1f} s · {cuts}")
    legend = " ".join(f'<span class="tag" style="background:{c}">{k}</span>' for k, c in COLORS.items())
    doc = f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>dropmap · {html.escape(curve.title or curve.video_id)}</title>
<style>
 body{{font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#1f1f1f}}
 h1{{font-size:22px;margin:0 0 4px}} .meta{{color:#666;font-size:13px;margin-bottom:12px}}
 .card{{border:1px solid #e5e5e5;border-radius:10px;padding:14px 16px;margin:16px 0}}
 .card h2{{font-size:17px;margin:0 0 10px}}
 .tag{{color:#fff;border-radius:4px;padding:1px 7px;font-size:12px;font-weight:600;vertical-align:2px}}
 .strip{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:6px}}
 figure{{margin:0}} figure img{{width:100%;border-radius:6px;display:block}}
 figcaption{{font-size:12px;color:#666;text-align:center}}
 blockquote{{margin:10px 0;padding:6px 12px;border-left:3px solid #1677ff;background:#f6f9ff;color:#333}}
 ul{{margin:6px 0 0;padding-left:20px}} li{{margin:2px 0}}
 .note{{color:#666;font-size:13px}}
</style></head><body>
<h1>Where viewers drop off</h1>
<div class="meta">{meta}</div>
{_curve_svg(curve, drops)}
<p class="note">{legend}<br>
LEFT = playbacks end here. SKIPPED = curve falls but viewers keep going, usually jumping ahead.
Windows come from YouTube's 100-point retention data, so a drop sits somewhere inside its window,
not on one exact frame. Cut, motion, silence and speech notes describe what is in that window;
they point at likely causes, they don't prove them.</p>
{"".join(cards)}
</body></html>'''
    out.write_text(doc, encoding="utf-8")
    return out


def write_edl(drops: list[Drop], out: str | Path, fps: int = 25, title: str = "dropmap") -> Path:
    """CMX3600 EDL with one marker per drop. Imports into DaVinci Resolve
    (Timeline → Import → Timeline Markers from EDL) and Premiere."""
    def tc(t: float) -> str:
        f = int(round(t * fps))
        return f"{f // (3600 * fps):02d}:{f // (60 * fps) % 60:02d}:{f // fps % 60:02d}:{f % fps:02d}"
    color = {"LEFT": "ResolveColorRed", "SKIPPED": "ResolveColorYellow", "UNCLEAR": "ResolveColorBlue",
             "INTRO": "ResolveColorCyan", "OUTRO": "ResolveColorPurple"}
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for k, d in enumerate(sorted(drops, key=lambda d: d.start), 1):
        a, b = tc(d.start), tc(d.start + 1 / fps)
        summary = d.notes[0].split(": ", 1)[-1][:120] if d.notes else d.kind
        lines += [f"{k:03d}  001      V     C        {a} {b} {a} {b}",
                  f" |C:{color[d.kind]} |M:#{d.rank} {d.kind} {summary} |D:{max(1, int(round((d.end - d.start) * fps)))}", ""]
    Path(out).write_text("\n".join(lines))
    return Path(out)

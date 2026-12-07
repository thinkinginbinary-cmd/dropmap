"""Drop detection, notes and report on synthetic data (no client data in the repo)."""
import subprocess

import numpy as np
import pytest

from dropmap.cli import main
from dropmap.detect import analyse, find_drops
from dropmap.features import Caption, VideoFeatures, load_captions
from dropmap.models import RetentionCurve, RetentionPoint
from dropmap.report import write_edl, write_html


def curve(cliff=40, exit_spike=None, skip=None, entry_spike=None, n=100, dur=600.0):
    pts = []
    w = 1.0
    for i in range(n):
        w -= 0.004
        stopped = 40
        if i == cliff:
            w -= 0.05
            stopped = 400                      # people leave at the cliff
        if skip is not None and i == skip:
            w -= 0.05                          # curve falls but nobody quits
        if exit_spike is not None and i == exit_spike:
            stopped = 500                      # leaving without a visible cliff
        started = 300 if (entry_spike is not None and i == entry_spike) else 10
        pts.append(RetentionPoint(ratio=(i + 1) / n, start_s=i * dur / n, end_s=(i + 1) * dur / n,
                                  watch_ratio=w, started_watching=started, stopped_watching=stopped,
                                  segment_impressions=10000))
    return RetentionCurve(video_id="t", duration_s=dur, source="test", points=pts)


def feats(dur=600.0, fps=4.0):
    n = int(dur * fps)
    change = np.full(n, 8.0)
    change[int(238 * fps):int(250 * fps)] = 0.2            # frozen picture 238-250 s
    loud = np.full(n, -18.0)
    loud[int(241 * fps):int(243 * fps)] = -60               # 2 s of silence
    caps = [Caption(t, t + 2, "word " * 5) for t in np.arange(0, dur, 2.0)]
    caps.append(Caption(239.0, 241.0, "number three the poodle"))
    caps.sort(key=lambda c: c.start)
    return VideoFeatures(duration_s=dur, fps=fps, change=change, loudness_db=loud,
                         cuts=[100.0, 230.0, 260.0], captions=caps)


def test_left_and_skipped():
    drops = {d.index: d for d in find_drops(curve(cliff=40, skip=60, entry_spike=66))}
    assert drops[40].kind == "LEFT"
    assert drops[60].kind == "SKIPPED" and drops[60].skip_to == pytest.approx(396)


def test_exit_spike_without_cliff():
    drops = {d.index: d for d in find_drops(curve(cliff=40, exit_spike=70))}
    assert drops[70].kind == "LEFT" and drops[70].excess <= 0.001


def test_no_rates_is_unclear():
    c = curve(cliff=40)
    for p in c.points:
        p.started_watching = p.stopped_watching = p.segment_impressions = None
    assert {d.index: d for d in find_drops(c)}[40].kind == "UNCLEAR"


def test_notes_from_video():
    d = next(d for d in analyse(curve(cliff=40), feats()) if d.index == 40)   # window 240-246 s
    text = " | ".join(d.notes)
    assert "LEFT" in text
    assert "Same shot for 30 s (3:50–4:20): no cut or transition" in text
    assert "Picture almost frozen for 12 s" in text
    assert "Near-silence for 2.0 s at 4:01" in text
    assert "New section starts at 3:59" in text
    assert "number three" in d.words


def test_captions_formats(tmp_path):
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,500\nhello <b>there</b>\n\n2\n00:00:03,000 --> 00:00:05,000\nworld\n")
    caps = load_captions(srt)
    assert [c.text for c in caps] == ["hello there", "world"] and caps[0].end == 3.0
    tsv = tmp_path / "a.tsv"
    tsv.write_text("0.5\tfirst\n2.0\tsecond\n")
    assert [(c.start, c.end) for c in load_captions(tsv, 4.0)] == [(0.5, 2.0), (2.0, 4.0)]


def test_report_and_edl(tmp_path):
    c = curve(cliff=40, skip=60, entry_spike=66)
    drops = analyse(c, feats())
    html = write_html(c, drops, tmp_path / "r.html").read_text()
    assert "Where viewers drop off" in html and "LEFT" in html and "<svg" in html
    edl = write_edl(drops, tmp_path / "m.edl").read_text()
    assert "TITLE:" in edl and "ResolveColorRed" in edl and "00:04:00:00" in edl


@pytest.mark.skipif(subprocess.run(["which", "ffmpeg"], capture_output=True).returncode != 0,
                    reason="needs ffmpeg")
def test_end_to_end_with_real_video_file(tmp_path, capsys):
    """Tiny generated video: 6 s colour + 6 s different colour with a tone, then silence."""
    vid = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=red:s=160x90:d=6:r=25",
                    "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=6:r=25",
                    "-f", "lavfi", "-i", "sine=f=440:d=9",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v];[2:a]apad=whole_dur=12[a]",
                    "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)], check=True)
    c = curve(cliff=40, dur=12.0)
    path = tmp_path / "c.json"
    c.save_json(path)
    main(["analyze", str(path), "--video", str(vid), "--html", str(tmp_path / "r.html"),
          "--edl", str(tmp_path / "m.edl")])
    html = (tmp_path / "r.html").read_text()
    assert "data:image/jpeg;base64" in html            # frames were grabbed
    assert "cuts detected" in html

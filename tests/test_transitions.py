"""Soft transitions (crossfade / blur / dip) built with ffmpeg's xfade filter."""
import shutil
import subprocess

import pytest

from dropmap.features import soft_transitions, tiny_frames

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

SOURCES = ["testsrc2=s=320x180:r=25:d=5", "mandelbrot=s=320x180:r=25,trim=duration=5,setpts=PTS-STARTPTS",
           "smptehdbars=s=320x180:r=25:d=5"]


def clip(tmp_path, transition, dur=1.2):
    out = tmp_path / f"{transition}.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", SOURCES[0],
                    "-f", "lavfi", "-i", SOURCES[1], "-filter_complex",
                    f"[0:v][1:v]xfade=transition={transition}:duration={dur}:offset=2.5,format=yuv420p",
                    "-c:v", "libx264", str(out)], check=True)
    return out


@pytest.mark.parametrize("transition,kind", [("fade", "crossfade"), ("fadeblack", "dip"), ("hblur", "blur")])
def test_finds_soft_transition(tmp_path, transition, kind):
    frames = tiny_frames(clip(tmp_path, transition), fps=4)
    found = soft_transitions(frames, fps=4, cuts=[])
    assert len(found) == 1, found
    t, k = found[0]
    assert 2.5 <= t <= 3.7 and k == kind


def test_ignores_hard_cut_and_static(tmp_path):
    out = tmp_path / "hard.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", SOURCES[0], "-f", "lavfi", "-i", SOURCES[2],
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1,format=yuv420p", "-c:v", "libx264", str(out)],
                   check=True)
    frames = tiny_frames(out, fps=4)
    # The hard cut at 5 s is reported by the cut detector, so it is excluded here.
    assert soft_transitions(frames, fps=4, cuts=[5.0]) == []

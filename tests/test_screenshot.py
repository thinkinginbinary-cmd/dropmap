"""Screenshot tracer on a drawn Studio-style chart with known values."""
import numpy as np
import pytest
from PIL import Image, ImageDraw

from dropmap.cli import main
from dropmap.ingest.screenshot import trace
from dropmap.models import RetentionCurve

TRUTH = np.array([0.99 * np.exp(-p / 60) + 0.12 - (0.06 if p >= 40 else 0) for p in range(100)])


def draw_chart(path, top=120, card=False, colour=(62, 166, 191), jpeg=False):
    W, H = 900, 420
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    x0, x1, y_top, y_zero = 60, 820, 120, 360
    d.line([(0, 60), (W, 60)], fill=(225, 225, 225), width=1)          # page divider, not a gridline
    d.text((20, 20), "Audience retention", fill=(30, 30, 30))
    for k in range(4):                                                  # gridlines: top .. 0%
        y = y_top + k * (y_zero - y_top) / 3
        d.line([(x0, y), (x1, y)], fill=(225, 225, 225) if k < 3 else (150, 150, 150), width=2)
        d.text((x1 + 8, y - 6), f"{int(top * (3 - k) / 3)}%", fill=(90, 90, 90))
    Y = lambda v: y_zero - v * 100 / top * (y_zero - y_top)
    X = lambda p: x0 + (p + 0.5) / 100 * (x1 - x0)
    if card:                                                            # grey "typical" band
        band = [(X(p), Y(v * 0.85 + 0.04)) for p, v in enumerate(TRUTH)] + \
               [(X(p), Y(v * 0.7)) for p, v in reversed(list(enumerate(TRUTH)))]
        d.polygon(band, fill=(232, 232, 232))
        d.ellipse([60, 390, 70, 400], fill=colour)                      # legend dot
    pts = [(x0, Y(TRUTH[0]))] + [(X(p), Y(v)) for p, v in enumerate(TRUTH)] + [(x1, Y(TRUTH[-1]))]
    d.line(pts, fill=colour, width=2)
    im.save(path, quality=70) if jpeg else im.save(path)
    return path


@pytest.mark.parametrize("card,colour,jpeg", [(False, (62, 166, 191), True), (True, (88, 92, 245), False)])
def test_trace_matches_truth(tmp_path, card, colour, jpeg):
    img = draw_chart(tmp_path / ("c.jpg" if jpeg else "c.png"), card=card, colour=colour, jpeg=jpeg)
    vals, info = trace(img, 120, debug=True)
    assert info["y_zero"] in range(358, 363) and info["y_top"] in range(118, 123)   # divider ignored
    err = np.abs(vals - TRUTH)
    assert err[1:].mean() < 0.01 and err.max() < 0.04


def test_cli(tmp_path):
    img = draw_chart(tmp_path / "c.png")
    out = tmp_path / "r.json"
    main(["screenshot", str(img), "--top", "120", "--duration", "10:00", "--out", str(out)])
    c = RetentionCurve.load_json(out)
    assert c.source == "screenshot" and len(c.points) == 100 and c.points[40].start_s == 240


def test_no_curve(tmp_path):
    p = tmp_path / "blank.png"
    Image.new("RGB", (200, 100), "white").save(p)
    with pytest.raises(ValueError):
        trace(p, 100)

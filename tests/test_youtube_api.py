import json

import pytest

from dropmap.cli import main
from dropmap.ingest.youtube_api import build_filters, parse_iso8601_duration, rows_to_points
from dropmap.models import RetentionCurve

HEADERS = [
    {"name": "elapsedVideoTimeRatio"},
    {"name": "audienceWatchRatio"},
    {"name": "relativeRetentionPerformance"},
    {"name": "startedWatching"},
    {"name": "stoppedWatching"},
    {"name": "totalSegmentImpressions"},
]


def fake_response(n=100):
    rows = []
    for i in range(1, n + 1):
        r = i / n
        watch = 1.0 - 0.5 * r - (0.08 if r >= 0.07 else 0)  # cliff at 7%
        stopped = 900 if abs(r - 0.07) < 1e-9 else 50
        rows.append([r, watch, 0.5, 10, stopped, 10000])
    rows.reverse()  # API order must not matter
    return {"columnHeaders": HEADERS, "rows": rows}


@pytest.mark.parametrize("value,expected", [
    ("PT10M", 600), ("PT1H2M3S", 3723), ("PT45S", 45), ("P1DT1S", 86401), ("PT0S", 0),
])
def test_duration(value, expected):
    assert parse_iso8601_duration(value) == expected


def test_duration_bad():
    with pytest.raises(ValueError):
        parse_iso8601_duration("10:00")


def test_filters():
    assert build_filters("abc") == "video==abc"
    assert build_filters("abc", "ORGANIC", "SUBSCRIBED") == \
        "video==abc;audienceType==ORGANIC;subscribedStatus==SUBSCRIBED"


def test_rows_to_points_windows_and_rates():
    pts = rows_to_points(fake_response(), duration_s=600)
    assert len(pts) == 100
    assert pts[0].start_s == 0 and pts[0].end_s == 6
    p7 = pts[6]
    assert (p7.start_s, p7.end_s) == (36, 42)
    assert p7.exit_rate == pytest.approx(0.09)
    assert p7.entry_rate == pytest.approx(0.001)
    assert isinstance(p7.stopped_watching, int)


def test_basic_metrics_only():
    resp = {"columnHeaders": HEADERS[:2], "rows": [[0.5, 0.6], [1.0, 0.3]]}
    pts = rows_to_points(resp, 100)
    assert pts[1].start_s == 50 and pts[1].exit_rate is None


def test_roundtrip_and_show(tmp_path, capsys):
    curve = RetentionCurve(video_id="vid", duration_s=600, source="analytics_api",
                           title="Test", points=rows_to_points(fake_response(), 600))
    assert curve.window_s == pytest.approx(6)
    path = tmp_path / "r.json"
    curve.save_json(path)
    curve.save_csv(tmp_path / "r.csv")
    assert RetentionCurve.load_json(path).points[6] == curve.points[6]
    assert json.loads(path.read_text())["points"][6]["exit_rate"] == pytest.approx(0.09)

    main(["show", str(path), "--top", "1"])
    out = capsys.readouterr().out
    assert "0:36 – 0:42" in out and "9.0%" in out


# ---- network layer with a fake Google service ---------------------------
class _Exec:
    def __init__(self, fn): self.fn = fn
    def execute(self): return self.fn()


class FakeAnalytics:
    def __init__(self, refuse_full=False):
        self.refuse_full, self.calls = refuse_full, []
    def reports(self): return self
    def query(self, **kw):
        self.calls.append(kw)
        def run():
            if self.refuse_full and "stoppedWatching" in kw["metrics"]:
                from googleapiclient.errors import HttpError
                class R(dict): status = 400; reason = "bad"
                raise HttpError(R(), b"{}")
            n = len(kw["metrics"].split(","))
            resp = fake_response()
            return {"columnHeaders": resp["columnHeaders"][: n + 1],
                    "rows": [r[: n + 1] for r in resp["rows"]]}
        return _Exec(run)


class FakeData:
    def videos(self): return self
    def list(self, **kw):
        return _Exec(lambda: {"items": [{"snippet": {"title": "Dog video", "publishedAt": "2026-11-01T10:00:00Z"},
                                         "contentDetails": {"duration": "PT10M"}}]})


@pytest.mark.parametrize("refuse", [False, True])
def test_load_retention(monkeypatch, refuse):
    from dropmap.ingest import youtube_api as m
    fa = FakeAnalytics(refuse_full=refuse)
    monkeypatch.setattr(m, "_services", lambda creds: (fa, FakeData()))
    curve = m.load_retention("vid", creds=object(), audience_type="ORGANIC", end_date="2026-12-01")
    assert curve.title == "Dog video" and curve.duration_s == 600
    assert curve.start_date == "2026-11-01"
    assert fa.calls[0]["filters"] == "video==vid;audienceType==ORGANIC"
    assert fa.calls[0]["ids"] == "channel==MINE"
    assert len(curve.points) == 100
    assert (curve.points[6].exit_rate is None) == refuse
    assert len(fa.calls) == (2 if refuse else 1)

"""Studio export parser. Uses a synthetic export with the real Studio headers."""
import zipfile

import pytest

from dropmap.cli import main
from dropmap.ingest.studio_csv import info_from_filename, load_studio_export, parse_duration
from dropmap.models import RetentionCurve


def make_export(tmp_path, name="Audience retention 2021-01-06_2026-12-07 My Dog Video (1).zip",
                detailed=True):
    files = {}
    files["All.csv"] = "Video position (%),Absolute audience retention (%)\n" + "\n".join(
        f"{p},{100 - p * 0.6 - (8 if p >= 7 else 0):.2f}" for p in range(100))
    files["Organic.csv"] = "Video position (%),Absolute audience retention (%),Compared to other videos (%)\n" + \
        "\n".join(f"{p},{99 - p * 0.6:.2f},{40 + p * 0.1:.2f}" for p in range(100))
    if detailed:
        files["Detailed activity.csv"] = ("Video position (%),Started watching,Stopped watching,"
                                          "Number of times that each moment was seen\n" + "\n".join(
            f"{p},{1000 if p == 0 else 10},{900 if p == 7 else 50},10000" for p in range(100)))
    files["Subscribers and non-subscribers.csv"] = \
        "Video position (%),Subscription status,Absolute audience retention (%)\n" + "\n".join(
            f"{p},Subscribed,{80 - p * 0.5:.2f}\n{p},Not subscribed,{98 - p * 0.6:.2f}" for p in range(100))
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as z:
        for k, v in files.items():
            z.writestr(k, "﻿" + v if k == "All.csv" else v)  # BOM on one file, like Excel exports
    return path


@pytest.mark.parametrize("v,s", [("11:20", 680), ("1:02:03", 3723), (680, 680), ("45", 45)])
def test_parse_duration(v, s):
    assert parse_duration(v) == s


def test_filename_info():
    i = info_from_filename("Audience retention 2021-01-06_2026-12-07 Top 10 Dogs _ Small Dogs (1).zip")
    assert i == {"start_date": "2021-01-06", "end_date": "2026-12-07", "title": "Top 10 Dogs _ Small Dogs"}


def test_load_export(tmp_path):
    c = load_studio_export(make_export(tmp_path), "10:00")
    assert c.source == "studio_csv" and c.title == "My Dog Video"
    assert len(c.points) == 100 and c.window_s == pytest.approx(6)
    p7 = c.points[7]
    assert (p7.start_s, p7.end_s) == (42, 48)
    assert p7.watch_ratio == pytest.approx(0.878)
    assert p7.vs_typical == pytest.approx(40.7) and p7.relative_performance is None
    assert p7.exit_rate == pytest.approx(0.09)
    assert set(c.segments) >= {"Subscribed", "Not subscribed", "Organic"}
    assert c.segments["Subscribed"][0] == pytest.approx(0.8)


def test_without_detailed(tmp_path):
    c = load_studio_export(make_export(tmp_path, detailed=False), 600)
    assert c.points[7].exit_rate is None


def test_folder_and_cli(tmp_path, capsys):
    z = make_export(tmp_path)
    folder = tmp_path / "unzipped"
    zipfile.ZipFile(z).extractall(folder)
    assert len(load_studio_export(folder, 600).points) == 100

    out = tmp_path / "r.json"
    main(["studio", str(z), "--duration", "10:00", "--out", str(out)])
    assert RetentionCurve.load_json(out).segments["Not subscribed"][0] == pytest.approx(0.98)
    main(["show", str(out), "--top", "1"])
    assert "0:42 – 0:48" in capsys.readouterr().out


def test_not_an_export(tmp_path):
    bad = tmp_path / "x.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("other.csv", "a,b\n1,2")
    with pytest.raises(ValueError, match="All.csv"):
        load_studio_export(bad, 600)

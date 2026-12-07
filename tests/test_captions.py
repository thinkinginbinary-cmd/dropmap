import json
import sys
import types

import pytest

from dropmap.captions import parse_json3, transcribe
from dropmap.features import load_captions, words_to_phrases

# Shape of a real YouTube auto-caption json3 file: one word per seg,
# offsets relative to the event start, newline-only "append" events between lines.
JSON3 = {
    "wireMagic": "pb3",
    "events": [
        {"tStartMs": 0, "dDurationMs": 690000, "id": 1, "wpWinPosId": 1, "wsWinStyleId": 1},
        {"tStartMs": 320, "dDurationMs": 4640, "wWinId": 1, "segs": [
            {"utf8": "you", "acAsrConf": 0}, {"utf8": " love", "tOffsetMs": 240},
            {"utf8": " dogs", "tOffsetMs": 520}, {"utf8": " and", "tOffsetMs": 960}]},
        {"tStartMs": 2550, "dDurationMs": 2410, "wWinId": 1, "aAppend": 1, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 2560, "dDurationMs": 4799, "wWinId": 1, "segs": [
            {"utf8": "number"}, {"utf8": " five", "tOffsetMs": 300},
            {"utf8": " bedlington", "tOffsetMs": 700}, {"utf8": " terrier", "tOffsetMs": 1400}]},
        {"tStartMs": 19270, "dDurationMs": 3089, "segs": [{"utf8": "[Music]"}]},
    ],
}


def test_parse_json3_word_level():
    w = parse_json3(JSON3)
    assert [x["text"] for x in w] == ["you", "love", "dogs", "and", "number", "five",
                                      "bedlington", "terrier", "[Music]"]
    assert w[1]["start"] == pytest.approx(0.56)
    assert w[1]["end"] == pytest.approx(0.84)          # ends where the next word starts
    assert w[3]["end"] == pytest.approx(2.28)          # last word of a line: capped at 1 s
    assert w[5]["start"] == pytest.approx(2.86)
    assert w[-1]["end"] <= 19.27 + 3.089 + 1e-6


def test_phrases_and_section_detection():
    from dropmap.detect import describe, find_drops
    from tests.test_analyze import curve
    import numpy as np
    from dropmap.features import VideoFeatures
    caps = words_to_phrases(parse_json3(JSON3))
    assert caps[-1].text == "[Music]"                  # big gap starts a new phrase
    # put a drop right after "number five ..." and check the section note fires
    c = curve(cliff=1, dur=300.0)                      # window 3-6 s
    f = VideoFeatures(duration_s=300, fps=4, change=np.full(1200, 8.0), loudness_db=np.full(1200, -18.0),
                      captions=caps)
    d = next(d for d in find_drops(c) if d.index == 1)
    assert any("New section starts at 0:03" in n and "number five bedlington terrier" in n for n in describe(d, f, c).notes)


def test_load_all_word_formats(tmp_path):
    (tmp_path / "a.json3").write_text(json.dumps(JSON3))
    (tmp_path / "b.json").write_text(json.dumps({"source": "x", "words": parse_json3(JSON3)}))
    for f in ("a.json3", "b.json"):
        caps = load_captions(tmp_path / f)
        assert caps[0].text.startswith("you love dogs")


def test_transcribe_uses_word_timestamps(tmp_path, monkeypatch):
    W = types.SimpleNamespace
    calls = {}

    class FakeModel:
        def __init__(self, name, **kw):
            calls["model"] = name

        def transcribe(self, path, **kw):
            calls.update(kw)
            seg = W(words=[W(start=1.0, end=1.4, word=" Hello"), W(start=1.4, end=1.9, word=" dogs")])
            return iter([seg]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    out = transcribe("v.mp4", tmp_path / "w.json", model="base")
    data = json.loads(out.read_text())
    assert calls["word_timestamps"] is True and calls["model"] == "base"
    assert data["words"] == [{"start": 1.0, "end": 1.4, "text": "Hello"},
                             {"start": 1.4, "end": 1.9, "text": "dogs"}]

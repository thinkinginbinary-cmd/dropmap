"""Get timestamped words for a video, cheapest source first.

1. YouTube's own auto-captions (``dropmap captions VIDEO_ID``)
   Almost every public video already has them, and YouTube's json3 format
   carries a timestamp for EVERY WORD. Free, instant, no GPU, no model.
   Uses yt-dlp, so it runs on your machine (any network that can open YouTube).

2. Whisper on the file (``dropmap captions --transcribe video.mp4``)
   For edits that aren't uploaded yet. Uses faster-whisper with word
   timestamps. The "base" model runs fine on an 8 GB laptop CPU;
   use Colab for "small"/"medium".

Both write a ``.json`` that ``dropmap analyze --captions`` reads, one entry per
word: {"words": [{"start": 12.34, "end": 12.61, "text": "dogs"}, ...]}.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional


def parse_json3(data: dict) -> list[dict]:
    """YouTube json3 captions -> word list with start/end seconds.

    Auto-captions put one word per seg with ``tOffsetMs`` from the event start.
    Manual captions usually have one seg per line and no offsets; those come
    back as one entry per line instead.
    """
    words: list[dict] = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs or "tStartMs" not in ev:
            continue
        t0 = ev["tStartMs"] / 1000
        dur = ev.get("dDurationMs", 0) / 1000
        for seg in segs:
            text = seg.get("utf8", "").strip()
            if not text or text == "\n":
                continue
            words.append({"start": round(t0 + seg.get("tOffsetMs", 0) / 1000, 3), "text": text,
                          "_event_end": t0 + dur})
    words.sort(key=lambda w: w["start"])
    for i, w in enumerate(words):
        nxt = words[i + 1]["start"] if i + 1 < len(words) else w["_event_end"]
        # A word ends where the next one starts, but the last word of a line has
        # no next word in that line, so cap any word at 1 s.
        w["end"] = round(max(w["start"] + 0.05, min(nxt, w["_event_end"], w["start"] + 1.0)), 3)
        del w["_event_end"]
    return words


def from_youtube(video: str, out: str | Path, lang: str = "en") -> Path:
    """Download YouTube's captions for a video ID or URL with yt-dlp."""
    if shutil.which("yt-dlp") is None:
        raise RuntimeError("yt-dlp not found. Install it with: pip install yt-dlp")
    url = video if video.startswith("http") else f"https://www.youtube.com/watch?v={video}"
    with tempfile.TemporaryDirectory() as tmp:
        cmd = ["yt-dlp", "--skip-download", "--write-subs", "--write-auto-subs",
               "--sub-langs", f"{lang}.*,{lang}", "--sub-format", "json3",
               "-o", f"{tmp}/cap.%(ext)s", url]
        r = subprocess.run(cmd, capture_output=True, text=True)
        files = sorted(Path(tmp).glob("cap*.json3"))
        if not files:
            raise RuntimeError("No captions found for this video.\n" + r.stderr[-800:])
        # Prefer the original-language auto track (word timings) over translations.
        files.sort(key=lambda f: (f".{lang}." not in f.name, len(f.name)))
        words = parse_json3(json.loads(files[0].read_text(encoding="utf-8")))
    return _write(words, out, source=f"youtube:{files[0].name}")


def transcribe(video: str | Path, out: str | Path, model: str = "base",
               language: Optional[str] = None) -> Path:
    """Transcribe a local file with faster-whisper (word timestamps)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError("Install the transcriber with: pip install 'dropmap[whisper]'") from e
    wm = WhisperModel(model, device="auto", compute_type="int8")
    segments, _info = wm.transcribe(str(video), word_timestamps=True, language=language,
                                    vad_filter=True)
    words = [{"start": round(w.start, 3), "end": round(w.end, 3), "text": w.word.strip()}
             for seg in segments for w in (seg.words or []) if w.word.strip()]
    return _write(words, out, source=f"whisper:{model}")


def _write(words: list[dict], out: str | Path, source: str) -> Path:
    out = Path(out)
    out.write_text(json.dumps({"source": source, "words": words}, ensure_ascii=False, indent=0))
    return out

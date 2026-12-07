# dropmap

Line up a YouTube retention curve with the video itself, and see the frames
and words behind every drop.

![dropmap report on a real 7.7M-view video](docs/report-screenshot.png)

*A real report: "Top 10 Dog Breeds That Don't Shed" on the Amazing Dogs channel
(shared with the channel's permission). Viewers jump straight to #1, watch it
and leave; earlier breeds get skipped rather than abandoned.*

```
0:36 – 0:42   fall 0.080   exit 9.0%   → viewers LEFT here
2:12 – 2:18   fall 0.050   exit 0.4%   entry later 6.1%  → viewers SKIPPED this part
```

## What makes it different

1. **Leave vs skip.** Most retention tools only read the curve. dropmap also
   pulls `startedWatching` / `stoppedWatching` from the YouTube Analytics API,
   so it can tell "people closed the video" apart from "people jumped ahead".
   They need different fixes.
2. **Honest precision.** YouTube gives at most 100 points per video. On a
   10-minute video that is one point per 6 seconds. dropmap shows the drop as a
   *window*, not a fake exact frame, then narrows it down with cut and
   word timestamps.
3. **Editor markers** *(planned)*. Export drops as EDL / FCPXML markers so they
   show up on your Premiere or DaVinci timeline.
4. **Channel rules** *(planned)*. Learn which patterns lose viewers on *your*
   channel across many videos, not guesses from a single one.

## Status

| Part | State |
|---|---|
| `ingest/studio_csv` — Studio Advanced mode export (works with Manager access) | ✅ done |
| `ingest/youtube_api` — retention from the Analytics API (channel Owner only) | ✅ done |
| `features`: cuts (PySceneDetect), motion, silence, captions | ✅ done |
| `detect`: expected-fall baseline, exit spikes, LEFT / SKIPPED / jump-and-leave | ✅ done |
| `report`: HTML with frame strips + EDL markers for Resolve / Premiere | ✅ done |
| auto-transcribe when there are no captions (faster-whisper) | planned |
| channel rules: learn what loses viewers across many videos | planned |
| `ingest/screenshot`: trace the graph from an image (last resort) | planned |

## Example

[`docs/example/`](docs/example) has the full real run behind the screenshot:

| File | What it is |
|---|---|
| `report.html` | the full report (download it and open it in a browser) |
| `retention.json` | the curve dropmap read from the Studio export |
| `captions.tsv` | the timestamped captions used |
| `markers.edl` | the drops as timeline markers |

Try the analysis without any video or setup:

```bash
pip install -e .
dropmap show docs/example/retention.json
dropmap analyze docs/example/retention.json --html my-report.html
```

## Install

```bash
pip install git+https://github.com/thinkinginbinary-cmd/dropmap
```

Needs Python 3.10+ and [ffmpeg](https://ffmpeg.org/download.html) on your PATH
(only for the video analysis). To work on the code: clone the repo, then
`pip install -e ".[dev]"` and `pytest`.

## Quick start: Studio export (no API, works for managers and editors)

1. YouTube Studio → your video → **Analytics** → **Advanced mode**
2. Report: **Audience retention** → download icon → **Comma-separated values (.csv)**
3. Run:

```bash
dropmap studio "Audience retention 2021-01-06_2026-12-07 My video.zip" --duration 11:20
dropmap show "Audience_retention_..._retention.json"
```

One zip gives you the curve, **Started / Stopped watching** for every window
(so leave vs skip works), the comparison to other videos, and per-audience
curves: new vs returning, subscribed vs not, organic vs ads.

Note: Studio only counts started/stopped watching for views from 3 January 2023
onward, while the curve covers all time. On older videos the two cover
different periods.

## Analyze: line the drops up with the video

```bash
dropmap analyze retention.json --video "my video.mp4" --captions subs.srt \
    --html report.html --edl markers.edl
```

- **Video file**: Studio → video → Details → ⋮ → **Download** works for managers too.
- **Captions**: `.srt`, `.vtt`, timestamped `.json`, or `start<TAB>text` lines.
  Optional, but without them there are no "what was being said" notes.
- **Output**: an HTML report (curve with numbered drops, 4 frames per drop,
  the words spoken, and notes) and an EDL of markers.
  To import the markers in DaVinci Resolve: right-click the timeline →
  Timelines → Import → Timeline Markers from EDL.

What the notes look for in each window: viewers leaving vs skipping, playbacks
that jump in and then quit (people hunting for one thing), long stretches
with no hard cut, a frozen picture, low motion, near-silence, no speech, slow
talking, and a new section starting (e.g. "number five ..." in list videos).
These point at likely causes. They don't prove them.

Runs on a normal laptop: an 11-minute 720p video takes about a minute and a half.

## API route (channel Owner only)

YouTube only gives API access to a channel's Owner. Managers and editors added
in Studio can't use it, so use the export above.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a
   project and enable **YouTube Analytics API** and **YouTube Data API v3**.
2. Set up the OAuth consent screen (External, add yourself as a test user).
3. Create an OAuth client ID of type **Desktop app** and download it as
   `client_secret.json` into this folder.

## Use

```bash
# Download the curve (opens a browser the first time to sign in)
dropmap fetch VIDEO_ID --csv retention.csv

# Organic views only, or subscribers vs non-subscribers
dropmap fetch VIDEO_ID --audience-type ORGANIC
dropmap fetch VIDEO_ID --subscribed UNSUBSCRIBED

# Print the biggest falls
dropmap show VIDEO_ID_retention.json --top 10
```

**Colab:** sign in once on your laptop, upload `~/.dropmap/token.json`, then run
`dropmap fetch VIDEO_ID --token token.json`.

You can only fetch videos on channels your Google account owns or manages.
Very new or low-view videos may not have retention data yet.

## Output format

`RetentionCurve` JSON, one entry per window:

| field | meaning |
|---|---|
| `start_s`, `end_s` | the window this point covers |
| `watch_ratio` | `audienceWatchRatio` (can go above 1.0 with rewatches) |
| `relative_performance` | vs similar-length videos: 0 worst, 0.5 median, 1 best |
| `started_watching` | playbacks that **began** in this window (skip/seek target) |
| `stopped_watching` | playbacks that **ended** in this window |
| `exit_rate` | `stopped_watching / segment_impressions`, the "left here" signal |
| `entry_rate` | `started_watching / segment_impressions`, the "jumped to here" signal |

Bucket edges are not documented by YouTube. dropmap treats each point as the
window that *ends* at its ratio.

## Tests

```bash
pytest
```

## License

MIT

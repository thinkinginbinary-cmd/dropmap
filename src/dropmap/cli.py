"""Command line entry point.

    dropmap studio EXPORT.zip --duration 11:20 [--out retention.json]
    dropmap screenshot chart.png --top 120 --duration 11:20    (when all you have is an image)
    dropmap captions VIDEO_ID_or_URL [--out words.json]        (YouTube's own word timings)
    dropmap captions --transcribe video.mp4 [--model base]     (Whisper, for unpublished edits)
    dropmap fetch VIDEO_ID [--out retention.json] [--csv retention.csv]
    dropmap show retention.json [--top 10]
    dropmap analyze retention.json [--video file.mp4] [--captions subs.srt] [--html report.html] [--edl markers.edl]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dropmap.models import RetentionCurve


def _fmt_t(s: float) -> str:
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def cmd_fetch(args: argparse.Namespace) -> int:
    from dropmap.ingest.youtube_api import TOKEN_PATH, get_credentials, load_retention

    creds = get_credentials(args.client_secret, Path(args.token) if args.token else TOKEN_PATH)
    curve = load_retention(
        args.video_id,
        start_date=args.start,
        end_date=args.end,
        audience_type=args.audience_type,
        subscribed_status=args.subscribed,
        duration_s=args.duration,
        creds=creds,
    )
    out = Path(args.out or f"{args.video_id}_retention.json")
    curve.save_json(out)
    if args.csv:
        curve.save_csv(args.csv)
    print(f"Saved {len(curve.points)} points for '{curve.title}' -> {out}")
    print(f"Precision: each point covers ~{curve.window_s:.1f} s of video.")
    return 0


def cmd_studio(args: argparse.Namespace) -> int:
    from dropmap.ingest.studio_csv import load_studio_export

    curve = load_studio_export(args.export, args.duration, video_id=args.video_id or "")
    out = Path(args.out or (Path(args.export).stem.replace(" ", "_")[:60] + "_retention.json"))
    curve.save_json(out)
    if args.csv:
        curve.save_csv(args.csv)
    print(f"Saved {len(curve.points)} points for '{curve.title}' -> {out}")
    print(f"Precision: each point covers ~{curve.window_s:.1f} s of video.")
    if curve.segments:
        print("Audience segments: " + ", ".join(curve.segments))
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    from dropmap.ingest.screenshot import load_screenshot
    from dropmap.ingest.studio_csv import parse_duration

    curve = load_screenshot(args.image, args.top, parse_duration(args.duration), video_id=args.video_id or "")
    out = Path(args.out or Path(args.image).with_suffix(".retention.json"))
    curve.save_json(out)
    print(f"Traced 100 points -> {out}")
    print("Traced from an image: about +/-1% per point on a full-size chart; no leave/skip data.")
    return 0


def cmd_captions(args: argparse.Namespace) -> int:
    from dropmap.captions import from_youtube, transcribe

    if args.transcribe:
        out = Path(args.out or Path(args.source).with_suffix(".words.json"))
        print(f"Transcribing with Whisper '{args.model}' (first run downloads the model)...")
        transcribe(args.source, out, model=args.model, language=args.lang)
    else:
        vid = args.source.rstrip("/").split("v=")[-1].split("/")[-1][:11]
        out = Path(args.out or f"{vid}.words.json")
        from_youtube(args.source, out, lang=args.lang or "en")
    import json
    n = len(json.loads(out.read_text())["words"])
    print(f"Saved {n} timed words -> {out}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    curve = RetentionCurve.load_json(args.path)
    pts = curve.points
    print(f"{curve.title or curve.video_id}  ({_fmt_t(curve.duration_s)}, "
          f"~{curve.window_s:.1f} s per window, source={curve.source})\n")

    # Biggest single-window falls in the curve (raw, no baseline yet)
    falls = []
    for prev, cur in zip(pts, pts[1:]):
        falls.append((prev.watch_ratio - cur.watch_ratio, cur))
    falls.sort(key=lambda x: x[0], reverse=True)

    has_exits = any(p.exit_rate is not None for p in pts)
    header = f"{'window':>15}  {'fall':>6}  {'watch':>6}"
    if has_exits:
        header += f"  {'exit%':>6}  {'entry%':>6}"
    print(header)
    for fall, p in falls[: args.top]:
        line = f"{_fmt_t(p.start_s):>6} – {_fmt_t(p.end_s):<6}  {fall:6.3f}  {p.watch_ratio:6.3f}"
        if has_exits:
            ex = f"{p.exit_rate * 100:5.1f}%" if p.exit_rate is not None else "   n/a"
            en = f"{p.entry_rate * 100:5.1f}%" if p.entry_rate is not None else "   n/a"
            line += f"  {ex:>6}  {en:>6}"
        print(line)
    if not has_exits:
        print("\n(No entry/exit data in this file, so leave-vs-skip can't be told apart.)")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    from dropmap.detect import analyse, fmt
    from dropmap.report import write_edl, write_html

    curve = RetentionCurve.load_json(args.path)
    feats = None
    if args.video:
        from dropmap.features import extract
        print("Reading video (cuts, motion, audio)...")
        feats = extract(args.video, args.captions)
        if abs(feats.duration_s - curve.duration_s) > 2:
            print(f"Note: video is {fmt(feats.duration_s)} but the curve says {fmt(curve.duration_s)}. "
                  f"Using the video's length.")
            scale = feats.duration_s / curve.duration_s
            for p in curve.points:
                p.start_s *= scale
                p.end_s *= scale
            curve.duration_s = feats.duration_s
    drops = analyse(curve, feats, top=args.top)
    for d in sorted(drops, key=lambda d: d.rank):
        print(f"\n#{d.rank} [{d.kind}]")
        for n in d.notes:
            print("   " + n)
    html_out = args.html or Path(args.path).with_suffix(".report.html")
    write_html(curve, drops, html_out, video=args.video, feats=feats)
    print(f"\nReport: {html_out}")
    if args.edl:
        write_edl(drops, args.edl, title=curve.title or curve.video_id)
        print(f"Markers: {args.edl}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dropmap", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="Download a retention curve from the YouTube Analytics API")
    f.add_argument("video_id")
    f.add_argument("--client-secret", default="client_secret.json")
    f.add_argument("--token", help="Path to a cached OAuth token (default ~/.dropmap/token.json)")
    f.add_argument("--start", help="YYYY-MM-DD (default: publish date)")
    f.add_argument("--end", help="YYYY-MM-DD (default: today)")
    f.add_argument("--audience-type", choices=["ORGANIC", "AD_INSTREAM", "AD_INDISPLAY"])
    f.add_argument("--subscribed", choices=["SUBSCRIBED", "UNSUBSCRIBED"])
    f.add_argument("--duration", type=float, help="Override video length in seconds")
    f.add_argument("--out", help="Output JSON path")
    f.add_argument("--csv", help="Also write a CSV")
    f.set_defaults(func=cmd_fetch)

    st = sub.add_parser("studio", help="Import a YouTube Studio 'Audience retention' export (zip or folder)")
    st.add_argument("export")
    st.add_argument("--duration", required=True, help="Video length, e.g. 11:20 or 680")
    st.add_argument("--video-id", help="Optional YouTube video ID to store with the curve")
    st.add_argument("--out", help="Output JSON path")
    st.add_argument("--csv", help="Also write a CSV")
    st.set_defaults(func=cmd_studio)

    sc = sub.add_parser("screenshot", help="Trace a retention curve from a Studio screenshot")
    sc.add_argument("image")
    sc.add_argument("--top", type=float, required=True,
                    help="Label of the TOP gridline in the image, e.g. 120 for '120%%'")
    sc.add_argument("--duration", required=True, help="Video length, e.g. 11:20")
    sc.add_argument("--video-id")
    sc.add_argument("--out")
    sc.set_defaults(func=cmd_screenshot)

    cp = sub.add_parser("captions", help="Get word-timed captions: from YouTube, or by transcribing a file")
    cp.add_argument("source", help="YouTube video ID/URL, or a video file with --transcribe")
    cp.add_argument("--transcribe", action="store_true", help="Transcribe a local file with Whisper")
    cp.add_argument("--model", default="base", help="Whisper model: tiny, base, small, medium (default base)")
    cp.add_argument("--lang", help="Caption / speech language code, e.g. en")
    cp.add_argument("--out", help="Output .json path")
    cp.set_defaults(func=cmd_captions)

    s = sub.add_parser("show", help="Print the biggest falls in a saved curve")
    s.add_argument("path")
    s.add_argument("--top", type=int, default=10)
    s.set_defaults(func=cmd_show)

    an = sub.add_parser("analyze", help="Find drops and explain them with the video's frames and words")
    an.add_argument("path", help="retention JSON from `dropmap studio` or `dropmap fetch`")
    an.add_argument("--video", help="The video file (enables frames, cuts, motion and audio notes)")
    an.add_argument("--captions", help=".srt / .vtt / .json / .tsv captions with timestamps")
    an.add_argument("--top", type=int, default=8)
    an.add_argument("--html", help="Report path (default: next to the JSON)")
    an.add_argument("--edl", help="Also write editor markers (CMX3600 EDL)")
    an.set_defaults(func=cmd_analyze)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

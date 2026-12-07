"""Load a video's audience retention curve from the YouTube Analytics API (v2).

Works for videos on channels you own or manage (OAuth as the channel owner).

What it asks for
----------------
dimensions = elapsedVideoTimeRatio            (up to 100 buckets, 0.01 .. 1.0)
metrics    = audienceWatchRatio, relativeRetentionPerformance,
             startedWatching, stoppedWatching, totalSegmentImpressions
filters    = video==<id> [;audienceType==ORGANIC] [;subscribedStatus==...]

``startedWatching`` / ``stoppedWatching`` are what let dropmap tell
"viewer left" apart from "viewer skipped ahead". If the API refuses them for
some request, the loader falls back to the two basic metrics and says so.

Setup
-----
1. Google Cloud console: create a project, enable "YouTube Analytics API"
   and "YouTube Data API v3".
2. Create an OAuth client of type "Desktop app", download it as
   ``client_secret.json``.
3. First run opens a browser to sign in; the token is cached in
   ``~/.dropmap/token.json``.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any, Optional

from dropmap.models import RetentionCurve, RetentionPoint

SCOPES = [
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/youtube.readonly",
]
TOKEN_PATH = Path.home() / ".dropmap" / "token.json"

FULL_METRICS = [
    "audienceWatchRatio",
    "relativeRetentionPerformance",
    "startedWatching",
    "stoppedWatching",
    "totalSegmentImpressions",
]
BASIC_METRICS = ["audienceWatchRatio", "relativeRetentionPerformance"]

_COLUMN_TO_FIELD = {
    "audienceWatchRatio": "watch_ratio",
    "relativeRetentionPerformance": "relative_performance",
    "startedWatching": "started_watching",
    "stoppedWatching": "stopped_watching",
    "totalSegmentImpressions": "segment_impressions",
}
_INT_FIELDS = {"started_watching", "stopped_watching", "segment_impressions"}


# --------------------------------------------------------------------------
# Pure helpers (no network) - unit tested
# --------------------------------------------------------------------------
def parse_iso8601_duration(value: str) -> float:
    """'PT1H2M3S' -> 3723.0 seconds. Handles days ('P1DT2H') too."""
    m = re.fullmatch(
        r"P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?",
        value,
    )
    if not m:
        raise ValueError(f"Not an ISO 8601 duration: {value!r}")
    parts = {k: float(v) if v else 0.0 for k, v in m.groupdict().items()}
    return parts["d"] * 86400 + parts["h"] * 3600 + parts["m"] * 60 + parts["s"]


def build_filters(video_id: str, audience_type: Optional[str] = None,
                  subscribed_status: Optional[str] = None) -> str:
    f = [f"video=={video_id}"]
    if audience_type:
        f.append(f"audienceType=={audience_type}")
    if subscribed_status:
        f.append(f"subscribedStatus=={subscribed_status}")
    return ";".join(f)


def rows_to_points(response: dict[str, Any], duration_s: float) -> list[RetentionPoint]:
    """Turn a reports.query response into RetentionPoints with time windows.

    Each bucket is treated as the window that ENDS at its ratio, i.e. ratio
    0.07 on a 600 s video -> 36.0 s .. 42.0 s. (YouTube does not document
    the exact bucket edges; this is the conservative reading.)
    """
    headers = [h["name"] for h in response.get("columnHeaders", [])]
    if "elapsedVideoTimeRatio" not in headers:
        raise ValueError("Response has no elapsedVideoTimeRatio column")
    rows = sorted(response.get("rows") or [], key=lambda r: float(r[headers.index("elapsedVideoTimeRatio")]))

    points: list[RetentionPoint] = []
    prev_ratio = 0.0
    for row in rows:
        rec = dict(zip(headers, row))
        ratio = float(rec["elapsedVideoTimeRatio"])
        kwargs: dict[str, Any] = {}
        for col, field_name in _COLUMN_TO_FIELD.items():
            if col in rec and rec[col] is not None:
                kwargs[field_name] = int(rec[col]) if field_name in _INT_FIELDS else float(rec[col])
        if "watch_ratio" not in kwargs:
            raise ValueError("Response has no audienceWatchRatio column")
        points.append(RetentionPoint(
            ratio=ratio,
            start_s=round(prev_ratio * duration_s, 3),
            end_s=round(ratio * duration_s, 3),
            **kwargs,
        ))
        prev_ratio = ratio
    return points


# --------------------------------------------------------------------------
# Network layer
# --------------------------------------------------------------------------
def get_credentials(client_secret: str | Path, token_path: Path = TOKEN_PATH):
    """OAuth installed-app flow with a cached, auto-refreshed token."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
        # Needs a local browser. For Colab: sign in once on your laptop, then
        # upload ~/.dropmap/token.json and pass --token to the CLI.
        creds = flow.run_local_server(port=0)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json())
    return creds


def _services(creds):
    from googleapiclient.discovery import build
    analytics = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
    data = build("youtube", "v3", credentials=creds, cache_discovery=False)
    return analytics, data


def fetch_video_meta(data_service, video_id: str) -> dict[str, Any]:
    resp = data_service.videos().list(part="contentDetails,snippet", id=video_id).execute()
    items = resp.get("items") or []
    if not items:
        raise LookupError(f"Video {video_id} not found or not visible to this account")
    item = items[0]
    return {
        "title": item["snippet"]["title"],
        "published_at": item["snippet"]["publishedAt"][:10],
        "duration_s": parse_iso8601_duration(item["contentDetails"]["duration"]),
    }


def query_retention(analytics_service, video_id: str, start_date: str, end_date: str,
                    audience_type: Optional[str] = None,
                    subscribed_status: Optional[str] = None) -> tuple[dict, list[str]]:
    """Run the report. Returns (response, metrics_used)."""
    from googleapiclient.errors import HttpError

    filters = build_filters(video_id, audience_type, subscribed_status)
    for metrics in (FULL_METRICS, BASIC_METRICS):
        try:
            resp = analytics_service.reports().query(
                ids="channel==MINE",
                startDate=start_date,
                endDate=end_date,
                metrics=",".join(metrics),
                dimensions="elapsedVideoTimeRatio",
                filters=filters,
                sort="elapsedVideoTimeRatio",
            ).execute()
            return resp, metrics
        except HttpError as e:
            if metrics is BASIC_METRICS or e.resp.status != 400:
                raise
            print("Note: API refused the entry/exit metrics for this request; "
                  "falling back to the basic curve (leave-vs-skip will be unavailable).",
                  file=sys.stderr)
    raise RuntimeError("unreachable")


def load_retention(video_id: str, client_secret: str | Path = "client_secret.json",
                   start_date: Optional[str] = None, end_date: Optional[str] = None,
                   audience_type: Optional[str] = None,
                   subscribed_status: Optional[str] = None,
                   duration_s: Optional[float] = None,
                   creds=None) -> RetentionCurve:
    """High-level entry point: video id in, RetentionCurve out."""
    creds = creds or get_credentials(client_secret)
    analytics, data = _services(creds)

    meta = fetch_video_meta(data, video_id)
    duration = duration_s or meta["duration_s"]
    start = start_date or meta["published_at"]
    end = end_date or dt.date.today().isoformat()

    resp, metrics_used = query_retention(analytics, video_id, start, end,
                                         audience_type, subscribed_status)
    points = rows_to_points(resp, duration)
    if not points:
        raise LookupError("No retention rows returned. Very new or low-view videos "
                          "often have no retention data yet.")

    return RetentionCurve(
        video_id=video_id,
        duration_s=duration,
        source="analytics_api",
        start_date=start,
        end_date=end,
        title=meta["title"],
        filters={k: v for k, v in {
            "audienceType": audience_type,
            "subscribedStatus": subscribed_status,
            "metrics": ",".join(metrics_used),
        }.items() if v},
        points=points,
    )

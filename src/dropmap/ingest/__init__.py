"""Ingest sources. Each one returns a dropmap.models.RetentionCurve.

- youtube_api   : YouTube Analytics API (primary, most precise, leave-vs-skip)
- studio_csv    : YouTube Studio export          (planned)
- screenshot    : trace the blue line from a PNG (planned, fallback only)
"""

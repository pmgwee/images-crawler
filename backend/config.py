"""Central configuration: paths, cache locations, and crawl defaults.

All runtime artifacts (thumbnails, session files) live under ``.cache`` and are
git-ignored. Downloads (if the optional zip endpoint is used) go to ``downloads``.
"""
from __future__ import annotations

from pathlib import Path

# Project root = parent of the ``backend`` package directory.
BASE_DIR = Path(__file__).resolve().parent.parent

FRONTEND_DIR = BASE_DIR / "frontend"
CACHE_DIR = BASE_DIR / ".cache"
THUMB_DIR = CACHE_DIR / "thumbnails"
SESSION_DIR = CACHE_DIR / "sessions"
CRAWL_CACHE_DIR = CACHE_DIR / "crawls"
DOWNLOADS_DIR = BASE_DIR / "downloads"

# How long a crawled post list stays valid on disk (seconds). A repeat crawl of
# the same profile inside this window is served from disk and skips Instagram
# entirely (no rate-limit hit). Instagram's throttle window is ~15-60 min, so
# 30 min keeps the cache roughly in step with when limits reset. Asking for a
# larger ``max_posts`` than the cached scan always forces a fresh scan.
CRAWL_CACHE_TTL = 30 * 60

# How many posts to *scan* per crawl by default. Kept modest on purpose:
# Instagram rate-limits aggressively, so smaller scans are safer.
DEFAULT_MAX_POSTS = 24

# Network timeout (seconds) for fetching media bytes from Instagram's CDN.
HTTP_TIMEOUT = 60

# Chunk size when streaming downloads (bytes).
STREAM_CHUNK = 64 * 1024


def ensure_dirs() -> None:
    """Create all cache/output directories if they do not yet exist."""
    for directory in (CACHE_DIR, THUMB_DIR, SESSION_DIR, CRAWL_CACHE_DIR, DOWNLOADS_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def session_file(username: str) -> Path:
    """Path to the saved instaloader session file for ``username``."""
    return SESSION_DIR / f"session-{username.lower()}"

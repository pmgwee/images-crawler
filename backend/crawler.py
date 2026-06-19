"""Instaloader wrapper.

Responsibilities:
  * Resolve a user-supplied target (URL / @handle / username / post URL).
  * List posts as "blocks" using metadata only (fast preview, fewer requests).
  * Categorise each block as post / video / reel.
  * Cache the resolved full-resolution media URLs so the thumbnail/download
    endpoints don't have to re-hit Instagram's GraphQL API.
  * Stream media bytes through unchanged (byte-identical, no re-encoding).

A single module-level Instaloader instance (``L``) is shared by the whole app
so that a logged-in session is reused across requests (see ``auth.py``).
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional, Tuple

import instaloader
import requests
from instaloader import Instaloader, Post

# Instagram's web app id, required on the /api/v1 web endpoints below. Without
# this header those endpoints reject the request with HTTP 400.
_IG_APP_ID = "936619743392459"

from . import config
from .models import Block, BlockType, Item

# --- Shared Instaloader instance -------------------------------------------
# We never let instaloader auto-download anything; we only use it to read
# metadata and resolve media URLs, then fetch bytes ourselves on demand.
L: Instaloader = Instaloader(
    quiet=True,
    download_pictures=False,
    download_videos=False,
    download_video_thumbnails=False,
    download_geotags=False,
    download_comments=False,
    save_metadata=False,
    compress_json=False,
)

# In-memory cache: shortcode -> resolved entry. Lets thumbnail/download endpoints
# avoid extra Instagram API calls. Lost on restart (rebuilt lazily on demand).
#   entry = {"username": str, "date": "YYYYMMDD", "items": [ItemMedia, ...]}
#   ItemMedia = {"kind": "image"|"video", "full_url": str, "thumb_url": str, "ext": str}
MEDIA_CACHE: Dict[str, dict] = {}

_POST_URL_RE = re.compile(r"instagram\.com/(?:p|reel|tv)/([^/?#]+)", re.IGNORECASE)
_PROFILE_URL_RE = re.compile(r"instagram\.com/([^/?#]+)", re.IGNORECASE)
# Instagram paths that are not user profiles.
_RESERVED = {"p", "reel", "reels", "tv", "explore", "stories", "accounts", "directory"}


def parse_target(target: str) -> Tuple[str, str]:
    """Return ``("post", shortcode)`` or ``("profile", username)``."""
    t = (target or "").strip()
    m = _POST_URL_RE.search(t)
    if m:
        return "post", m.group(1)
    m = _PROFILE_URL_RE.search(t)
    if m:
        username = m.group(1).lstrip("@").strip("/")
        if username.lower() not in _RESERVED:
            return "profile", username
    return "profile", t.lstrip("@").strip("/")


# --- Classification ---------------------------------------------------------

def _product_type(post: Post) -> Optional[str]:
    """Best-effort read of the raw ``product_type`` field ("clips" == reel)."""
    try:
        return post._node.get("product_type")  # noqa: SLF001 (instaloader has no public accessor)
    except Exception:
        return None


def classify(post: Post) -> BlockType:
    if post.typename in ("GraphImage", "GraphSidecar"):
        return "post"
    # GraphVideo: reel if product_type == "clips", otherwise a feed/IGTV video.
    return "reel" if _product_type(post) == "clips" else "video"


# --- URL resolution ---------------------------------------------------------

def _best_image_url(post: Post) -> str:
    """Largest available still image for a single-image post."""
    try:
        resources = post._node.get("display_resources") or []  # noqa: SLF001
        if resources:
            return max(resources, key=lambda r: r.get("config_width", 0))["src"]
    except Exception:
        pass
    return post.url


def _dimensions(post: Post) -> Tuple[Optional[int], Optional[int]]:
    try:
        dim = post._node.get("dimensions") or {}  # noqa: SLF001
        return dim.get("width"), dim.get("height")
    except Exception:
        return None, None


def build_block(post: Post) -> Block:
    """Build a Block from a Post and populate ``MEDIA_CACHE`` for it."""
    shortcode = post.shortcode
    btype = classify(post)
    items: List[Item] = []
    media: List[dict] = []

    if post.typename == "GraphSidecar":
        for idx, node in enumerate(post.get_sidecar_nodes()):
            is_video = node.is_video
            full = node.video_url if is_video else node.display_url
            media.append({
                "kind": "video" if is_video else "image",
                "full_url": full,
                "thumb_url": node.display_url,
                "ext": "mp4" if is_video else "jpg",
            })
            items.append(Item(
                index=idx,
                kind="video" if is_video else "image",
                thumbnail_url=f"/api/thumbnail/{shortcode}/{idx}",
                download_url=f"/api/download/{shortcode}/{idx}",
            ))
    else:
        is_video = post.is_video
        full = post.video_url if is_video else _best_image_url(post)
        width, height = _dimensions(post)
        media.append({
            "kind": "video" if is_video else "image",
            "full_url": full,
            "thumb_url": post.url,
            "ext": "mp4" if is_video else "jpg",
        })
        items.append(Item(
            index=0,
            kind="video" if is_video else "image",
            thumbnail_url=f"/api/thumbnail/{shortcode}/0",
            download_url=f"/api/download/{shortcode}/0",
            width=width,
            height=height,
        ))

    date_utc = post.date_utc.replace(tzinfo=timezone.utc)
    MEDIA_CACHE[shortcode] = {
        "username": post.owner_username,
        "date": date_utc.strftime("%Y%m%d"),
        "items": media,
    }

    return Block(
        shortcode=shortcode,
        type=btype,
        date=date_utc.isoformat(),
        caption=(post.caption or "")[:300],
        item_count=len(items),
        items=items,
    )


# --- Crawl result cache (disk) ----------------------------------------------
# Listing a profile is the expensive, rate-limit-prone step. We persist the
# resolved blocks AND their media URLs so a repeat crawl of the same profile
# (or an app restart) can skip Instagram entirely. Keyed by normalized target;
# a fresh scan is forced when the requested ``max_posts`` exceeds what was
# cached, or when the entry is older than ``config.CRAWL_CACHE_TTL``.

def _crawl_cache_path(normalized: str):
    safe = re.sub(r"[^a-z0-9_.-]", "_", normalized.lower()) or "_"
    return config.CRAWL_CACHE_DIR / f"{safe}.json"


def _load_crawl_cache(normalized: str) -> Optional[dict]:
    path = _crawl_cache_path(normalized)
    if not path.exists():
        return None
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    if time.time() - float(data.get("ts", 0)) > config.CRAWL_CACHE_TTL:
        return None
    return data


def _save_crawl_cache(normalized: str, username: str,
                      max_posts_scanned: int, blocks: List[Block]) -> None:
    config.ensure_dirs()
    media = {b.shortcode: MEDIA_CACHE[b.shortcode]
             for b in blocks if b.shortcode in MEDIA_CACHE}
    payload = {
        "username": username,
        "ts": time.time(),
        "max_posts_scanned": max_posts_scanned,
        "blocks": [b.model_dump() for b in blocks],
        "media": media,
    }
    try:
        with _crawl_cache_path(normalized).open("w", encoding="utf-8") as fh:
            json.dump(payload, fh)
    except Exception:
        pass  # best-effort: the live result is still returned to the caller


# --- Mobile/web API listing -------------------------------------------------
# instaloader 4.15.1's hardcoded GraphQL doc_id for profile timelines is rejected
# by Instagram ("400 Bad Request: invalid request"); the upstream fix (PR #2701)
# is unmerged and unreleased. So we list a profile's posts via Instagram's own
# web /api/v1 endpoints, reusing instaloader only for the authenticated session.
# Single-post (shortcode) reads still work through instaloader and are untouched.

def _ig_get(path: str) -> dict:
    """GET an instagram.com /api/v1 endpoint on the shared session, return JSON.

    Raises instaloader's ``QueryReturnedBadRequestException`` / ``TooManyRequestsException``
    so ``main._translate`` maps the status code exactly like the rest of the app.
    """
    url = f"https://www.instagram.com/{path}"
    resp = L.context._session.get(  # noqa: SLF001
        url,
        headers={"x-ig-app-id": _IG_APP_ID, "Accept": "*/*",
                 "X-Requested-With": "XMLHttpRequest"},
        timeout=config.HTTP_TIMEOUT,
    )
    if resp.status_code == 400:
        raise instaloader.exceptions.QueryReturnedBadRequestException(
            f'400 Bad Request when accessing {url}')
    if resp.status_code == 404:
        raise instaloader.exceptions.ProfileNotExistsException(f"Not found: {url}")
    if resp.status_code == 429:
        raise instaloader.exceptions.TooManyRequestsException(
            f'429 Too Many Requests when accessing {url}')
    resp.raise_for_status()
    return resp.json()


def _resolve_profile(username: str) -> dict:
    """Return the ``user`` dict from web_profile_info (id, privacy, counts...)."""
    data = _ig_get(f"api/v1/users/web_profile_info/?username={username}")
    user = (data.get("data") or {}).get("user")
    if user is None:
        raise instaloader.exceptions.ProfileNotExistsException(
            f"Profile {username} does not exist.")
    return user


def _largest(candidates: List[dict]) -> str:
    """URL of the highest-resolution image among image_versions2 candidates."""
    if not candidates:
        return ""
    return max(candidates, key=lambda c: c.get("width", 0) * c.get("height", 0))["url"]


def _block_from_feed_item(item: dict) -> Block:
    """Map one mobile-feed ``item`` to a Block and populate MEDIA_CACHE.

    media_type: 1=image, 2=video, 8=carousel. product_type=="clips" => reel.
    """
    shortcode = item["code"]
    media_type = item.get("media_type")
    if media_type == 2:
        btype: BlockType = "reel" if item.get("product_type") == "clips" else "video"
    else:
        btype = "post"

    children = item["carousel_media"] if media_type == 8 else [item]
    items: List[Item] = []
    media: List[dict] = []
    for idx, child in enumerate(children):
        is_video = child.get("media_type") == 2
        if is_video:
            vers = child.get("video_versions") or []
            full = vers[0]["url"] if vers else ""
        else:
            full = _largest(child.get("image_versions2", {}).get("candidates", []))
        thumb = _largest(child.get("image_versions2", {}).get("candidates", []))
        media.append({
            "kind": "video" if is_video else "image",
            "full_url": full,
            "thumb_url": thumb,
            "ext": "mp4" if is_video else "jpg",
        })
        items.append(Item(
            index=idx,
            kind="video" if is_video else "image",
            thumbnail_url=f"/api/thumbnail/{shortcode}/{idx}",
            download_url=f"/api/download/{shortcode}/{idx}",
            width=child.get("original_width"),
            height=child.get("original_height"),
        ))

    date_utc = datetime.fromtimestamp(item.get("taken_at", 0), tz=timezone.utc)
    MEDIA_CACHE[shortcode] = {
        "username": (item.get("user") or {}).get("username", ""),
        "date": date_utc.strftime("%Y%m%d"),
        "items": media,
    }
    caption = ((item.get("caption") or {}).get("text") or "")[:300]
    return Block(
        shortcode=shortcode,
        type=btype,
        date=date_utc.isoformat(),
        caption=caption,
        item_count=len(items),
        items=items,
    )


def _list_profile_blocks(username: str, cap: int) -> Tuple[str, List[Block]]:
    """List up to ``cap`` of a profile's posts via the mobile feed endpoint."""
    user = _resolve_profile(username)
    user_id = user["id"]
    resolved = user.get("username", username)

    blocks: List[Block] = []
    max_id: Optional[str] = None
    while len(blocks) < cap:
        path = f"api/v1/feed/user/{user_id}/?count=12"
        if max_id:
            path += f"&max_id={max_id}"
        data = _ig_get(path)
        for item in data.get("items", []):
            blocks.append(_block_from_feed_item(item))
            if len(blocks) >= cap:
                break
        if not data.get("more_available") or not data.get("next_max_id"):
            break
        max_id = data["next_max_id"]
    return resolved, blocks


# --- Listing ----------------------------------------------------------------

def list_blocks(
    target: str,
    max_posts: Optional[int] = None,
    types: Optional[List[BlockType]] = None,
) -> Tuple[str, List[Block]]:
    """Resolve ``target`` and return ``(username, blocks)``.

    ``max_posts`` caps how many posts are *scanned* (to limit Instagram
    requests); the optional ``types`` filter is applied afterward.
    """
    kind, value = parse_target(target)
    cap = max_posts or config.DEFAULT_MAX_POSTS

    if kind == "post":
        post = Post.from_shortcode(L.context, value)
        block = build_block(post)
        if types and block.type not in types:
            return post.owner_username, []
        return post.owner_username, [block]

    # Profile: prefer the on-disk cache to skip the rate-limit-prone live scan.
    normalized = value.lower()
    cached = _load_crawl_cache(normalized)
    if cached and cap <= int(cached.get("max_posts_scanned", 0)):
        username = cached["username"]
        blocks = [Block.model_validate(b) for b in cached["blocks"][:cap]]
        # Restore media URLs so thumbnail/download endpoints don't re-hit IG.
        for sc, entry in cached.get("media", {}).items():
            MEDIA_CACHE.setdefault(sc, entry)
    else:
        username, blocks = _list_profile_blocks(value, cap)  # caches ALL types
        _save_crawl_cache(normalized, username, cap, blocks)

    if types:
        blocks = [b for b in blocks if b.type in types]
    return username, blocks


# --- Media fetching ---------------------------------------------------------

def _ensure_cached(shortcode: str) -> dict:
    entry = MEDIA_CACHE.get(shortcode)
    if entry is None:
        build_block(Post.from_shortcode(L.context, shortcode))
        entry = MEDIA_CACHE[shortcode]
    return entry


def resolve_media(shortcode: str, index: int) -> Tuple[dict, dict]:
    """Return ``(entry, item_media)`` for one media file, resolving if needed."""
    entry = _ensure_cached(shortcode)
    items = entry["items"]
    if index < 0 or index >= len(items):
        raise IndexError(f"item {index} out of range for {shortcode}")
    return entry, items[index]


# Media lives on Instagram's CDN (fbcdn.net) behind PRE-SIGNED URLs. These must
# be fetched WITHOUT the logged-in instaloader cookies/headers — sending the
# authenticated session makes the CDN return "default_vip_404". So media bytes
# go through a plain, cookie-less session (kept separate from auth requests).
_cdn_session = requests.Session()


def fetch_bytes(url: str) -> bytes:
    """Fetch a (small) resource fully — used for thumbnails."""
    resp = _cdn_session.get(url, timeout=config.HTTP_TIMEOUT)
    resp.raise_for_status()
    return resp.content


def stream_bytes(url: str) -> Iterator[bytes]:
    """Stream a media file unchanged — byte-identical to what Instagram stored."""
    with _cdn_session.get(url, stream=True, timeout=config.HTTP_TIMEOUT) as resp:
        resp.raise_for_status()
        for chunk in resp.iter_content(chunk_size=config.STREAM_CHUNK):
            if chunk:
                yield chunk


def download_filename(entry: dict, item: dict, index: int, shortcode: str) -> str:
    user = re.sub(r"[^A-Za-z0-9_.-]", "_", entry.get("username") or "ig")
    return f"{user}_{entry.get('date', '')}_{shortcode}_{index}.{item['ext']}"

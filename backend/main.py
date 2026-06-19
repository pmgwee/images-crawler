"""FastAPI application: REST API + static frontend.

Run from the project root:
    uvicorn backend.main:app --reload
    # then open http://localhost:8000
"""
from __future__ import annotations

import io
import logging
import zipfile

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import auth, config, crawler
from .models import (
    CrawlRequest,
    CrawlResponse,
    LoginRequest,
    SimpleResponse,
    TwoFactorRequest,
)

config.ensure_dirs()

log = logging.getLogger("crawler")

app = FastAPI(title="Instagram Personal Media Crawler", version="1.0.0")


def _translate(exc: Exception) -> HTTPException:
    """Map instaloader/network errors to friendly HTTP errors."""
    name = type(exc).__name__
    msg = str(exc)
    if name == "ProfileNotExistsException":
        return HTTPException(404, "That profile doesn't exist.")
    if name == "PrivateProfileNotFollowedException":
        return HTTPException(
            403,
            "This profile is private and the logged-in account doesn't follow it.",
        )
    if name == "LoginRequiredException":
        return HTTPException(
            401, "Instagram requires login for this. Log in and try again."
        )
    # Checkpoint / behavioral block: Instagram wants you to act on your account.
    # AbortDownloadException is NOT an InstaloaderException, so match by name. It
    # carries "checkpoint_required" / "feedback_required" / "challenge_required".
    if name == "AbortDownloadException":
        return HTTPException(
            409,
            "Instagram needs you to verify activity on your account before it will "
            "serve this (checkpoint/challenge). Open the Instagram app or website, "
            f"clear any 'was this you?' / security prompt, wait, then retry. Details: {msg}",
        )
    # Genuine rate limit — HTTP 429. Instaloader already retried with backoff
    # before this surfaced, so waiting really is the remedy.
    if name == "TooManyRequestsException":
        return HTTPException(
            429,
            "Instagram is genuinely rate-limiting this session (HTTP 429). Pause ALL "
            "activity for ~15-60 minutes, then retry — a smaller 'max posts' helps.",
        )
    # HTTP 400 — DIFFERENT problem, previously mislabeled as rate-limiting. Usually
    # an automation/behavioral block on the account, or an out-of-date instaloader
    # whose posts query no longer matches Instagram. Waiting does NOT fix this.
    if name == "QueryReturnedBadRequestException":
        return HTTPException(
            400,
            "Instagram rejected the request (HTTP 400). This is usually an "
            "automation/behavioral block on the account, or an out-of-date crawler "
            "library — NOT a simple rate limit, so waiting won't help. Try the "
            f"browser-cookie import, or upgrade instaloader. Details: {msg}",
        )
    if name == "ConnectionException":
        low = msg.lower()
        if "login_required" in low or "401" in low:
            # Session-level rejection (expired / challenged), NOT a throttle.
            # Waiting won't help here — the fix is to re-authenticate.
            return HTTPException(
                401,
                "Your Instagram session needs re-authentication (it expired or was "
                "challenged). Log in again or use Import from browser for a more "
                f"trusted session. Details: {msg}",
            )
        if "wait a few minutes" in low:
            return HTTPException(
                429,
                "Instagram is rate-limiting requests. Wait a few minutes, then try "
                f"again — a smaller 'max posts' helps. Details: {msg}",
            )
        return HTTPException(502, f"Couldn't reach Instagram: {msg}")
    return HTTPException(500, f"{name}: {msg}")


# --- Auth -------------------------------------------------------------------

@app.get("/api/session", response_model=SimpleResponse)
def session() -> SimpleResponse:
    return auth.status()


@app.post("/api/login", response_model=SimpleResponse)
def login(req: LoginRequest) -> SimpleResponse:
    return auth.login(req.username, req.password)


@app.post("/api/login/2fa", response_model=SimpleResponse)
def login_2fa(req: TwoFactorRequest) -> SimpleResponse:
    return auth.two_factor(req.code)


@app.post("/api/login/cookies", response_model=SimpleResponse)
def login_cookies(browser: str = "firefox") -> SimpleResponse:
    return auth.import_browser_cookies(browser)


@app.post("/api/logout", response_model=SimpleResponse)
def logout() -> SimpleResponse:
    return auth.logout()


# --- Crawl ------------------------------------------------------------------

@app.post("/api/crawl", response_model=CrawlResponse)
def crawl(req: CrawlRequest) -> CrawlResponse:
    try:
        username, blocks = crawler.list_blocks(req.target, req.max_posts, req.types)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        # Diagnostic: log the REAL exception so the true HTTP status + Instagram
        # message is visible in the console, before we translate to a friendly error.
        log.warning("crawl failed for target=%r: %r", req.target, exc)
        raise _translate(exc)
    return CrawlResponse(username=username, count=len(blocks), blocks=blocks)


# --- Media ------------------------------------------------------------------

@app.get("/api/thumbnail/{shortcode}/{index}")
def thumbnail(shortcode: str, index: int):
    cache_path = config.THUMB_DIR / f"{shortcode}_{index}.jpg"
    if cache_path.exists():
        return FileResponse(cache_path, media_type="image/jpeg")
    try:
        _entry, item = crawler.resolve_media(shortcode, index)
        data = crawler.fetch_bytes(item["thumb_url"])
    except IndexError:
        raise HTTPException(404, "No such media item.")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc)
    try:
        cache_path.write_bytes(data)
    except Exception:
        pass
    return Response(content=data, media_type="image/jpeg")


@app.get("/api/download/{shortcode}/{index}")
def download(shortcode: str, index: int, inline: bool = False):
    """Stream one media file. ``inline=1`` lets the browser preview it
    (image lightbox / video playback) instead of forcing a download."""
    try:
        entry, item = crawler.resolve_media(shortcode, index)
    except IndexError:
        raise HTTPException(404, "No such media item.")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc)
    filename = crawler.download_filename(entry, item, index, shortcode)
    media_type = "video/mp4" if item["kind"] == "video" else "image/jpeg"
    disposition = "inline" if inline else "attachment"
    headers = {"Content-Disposition": f'{disposition}; filename="{filename}"'}
    return StreamingResponse(
        crawler.stream_bytes(item["full_url"]), media_type=media_type, headers=headers
    )


@app.get("/api/download-block/{shortcode}")
def download_block(shortcode: str):
    """Zip every media file in a block (no compression — media is already compressed)."""
    try:
        entry = crawler._ensure_cached(shortcode)  # noqa: SLF001
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for idx, item in enumerate(entry["items"]):
            zf.writestr(
                crawler.download_filename(entry, item, idx, shortcode),
                crawler.fetch_bytes(item["full_url"]),
            )
    headers = {"Content-Disposition": f'attachment; filename="{shortcode}.zip"'}
    return Response(content=buf.getvalue(), media_type="application/zip", headers=headers)


# --- Static frontend (mounted last so /api/* wins) --------------------------

if config.FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)

# Instagram Personal Media Crawler

A small **local** web app to browse your Instagram posts and download them
selectively — photos, videos, and reels — at Instagram's full stored quality,
without digging through your phone gallery or screenshotting (which loses quality).

It uses [instaloader](https://instaloader.github.io/) under the hood (free,
open-source) wrapped in a FastAPI backend + a plain HTML/JS frontend.

---

## Read this first (honest expectations)

- **Quality ceiling:** Instagram compresses and downscales every photo to
  ~1080px wide *when you upload it*. The true original from your phone is never
  stored on Instagram's servers. This tool downloads Instagram's stored file
  **byte-for-byte with no extra compression** — but no tool can give you better
  than what Instagram kept. For true originals, use your phone gallery or
  Instagram's official "Download your information" export.
- **Login is effectively required.** Instagram now needs a logged-in session to
  read even public profiles. Log in with **your own** account; the session is
  saved to `.cache/sessions/` and reused.
- **Rate limits / blocks.** Instagram throttles aggressively and can temporarily
  block or checkpoint an account. Keep *max posts* modest, reuse the saved
  session, and wait a few minutes if you get blocked.
- **Other people's accounts.** Supported for public profiles (personal use only —
  respect copyright, don't redistribute). Private accounts you don't follow are
  not accessible. This is a personal, local tool — **don't expose it publicly.**

---

## Setup

Requires Python 3.10+.

```powershell
# from the project root: C:\Users\quekm\Desktop\projects\images-crawler
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

(Optional — to enable "Import from browser" login:)

```powershell
pip install browser_cookie3
```

## Run

```powershell
venv\Scripts\activate.bat
uvicorn backend.main:app --reload 
uvicorn app.main:app --reload --port 8000 
# then open http://localhost:8000
```

(or `python -m backend.main`)

## Use

1. **Log in** (Account panel): enter your username + password, or leave the
   password blank to reuse a saved session, or click **Import from browser** if
   you're already logged into Instagram in Firefox/Chrome. 2FA is supported.
2. **Crawl:** paste a profile URL, `@handle`, username, or a single post/reel URL,
   set how many posts to scan, optionally filter by Posts / Videos / Reels, and
   click **Crawl**.
3. **Browse blocks:** each card is one post (a carousel is one block with several
   items). Click a card to open it.
4. **Download:** each photo/video has its own **Download** button; or grab the
   whole post with **Download all (zip)**.

---

## How content maps to "blocks"

| Instagram post     | instaloader `typename` | Category here |
|--------------------|------------------------|---------------|
| Single photo       | `GraphImage`           | **post**      |
| Carousel / album   | `GraphSidecar`         | **post** (multi-item block) |
| Reel               | `GraphVideo` (`product_type=clips`) | **reel** |
| Feed / long video  | `GraphVideo`           | **video**     |

## Project layout

```
backend/
  main.py     FastAPI app: routes + static serving
  crawler.py  instaloader wrapper: resolve, list blocks, stream media bytes
  auth.py     login / 2FA / session reuse / browser-cookie import
  models.py   pydantic models (Block, Item, requests/responses)
  config.py   paths, cache locations, crawl defaults
frontend/
  index.html, styles.css, app.js
.cache/       saved sessions + cached thumbnails   (git-ignored)
downloads/    (only used by the zip endpoint)       (git-ignored)
```

## API (for reference)

| Method | Path | Purpose |
|--------|------|---------|
| GET  | `/api/session` | current login status |
| POST | `/api/login` | log in (username + optional password) |
| POST | `/api/login/2fa` | submit 2FA code |
| POST | `/api/login/cookies?browser=firefox` | import browser session |
| POST | `/api/logout` | drop in-memory session |
| POST | `/api/crawl` | `{target, max_posts?, types?}` → blocks |
| GET  | `/api/thumbnail/{shortcode}/{index}` | cached preview image |
| GET  | `/api/download/{shortcode}/{index}` | full-res media (`?inline=1` to preview) |
| GET  | `/api/download-block/{shortcode}` | zip of all items in a post |

## Verifying download quality

To confirm there's **no extra compression**, compare a file downloaded by this
app against one downloaded directly by the instaloader CLI:

```powershell
instaloader --no-metadata-json --no-compress-json -- -<SHORTCODE>   # CLI download
Get-FileHash .\<app_download>.jpg, .\<cli_download>.jpg              # hashes match
```

## Troubleshooting

- **"Instagram requires login" / 401 / "wait a few minutes":** log in, lower
  *max posts*, and retry after a short wait. Reuse the saved session.
- **Login fails with a checkpoint:** use **Import from browser** instead of
  username/password.
- **Thumbnails/downloads fail after a while:** Instagram CDN URLs expire — just
  re-crawl to refresh them.

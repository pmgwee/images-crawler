# Instagram Personal Media Crawler — Plan

## Context

**Goal:** A local web app to browse and selectively download media you've posted to Instagram (your own accounts, and also other public accounts), grouped by post, at full stored resolution — so you don't have to dig through your phone gallery or screenshot (which loses quality).

**Why these choices (from research):**
- **Firecrawl is out** — it deliberately blocks Instagram/TikTok/YouTube and is paid. Wrong tool.
- **instaloader** (free, open-source, actively maintained — v4.15) is purpose-built: it lists posts/reels/carousels with metadata and downloads media at Instagram's full *stored* resolution. Its post model maps 1:1 to your "block" idea.
- **Runs locally** as a personal tool (your machine only) → no handling of other people's credentials, far lower abuse/legal exposure.

**Hard truth to keep in mind (expectation-setting, not a bug):** Instagram **compresses + downscales every photo to ~1080px wide at upload**. The true phone original is never stored on its servers. So "same quality as uploaded" = Instagram's stored 1080px JPEG. This tool guarantees **no *extra* compression** (byte-identical download of the stored file) but cannot exceed Instagram's own version. The only source of true originals is your phone.

**Risk to design around:** Instagram rate-limits aggressively (≈1–2 req/30s anonymous) and can temporarily block/checkpoint accounts — especially when crawling large or non-owned profiles. Mitigations are built into the plan (logged-in session reuse, throttling, local caching). Downloading accounts you don't own is for personal use only — respect copyright; don't redistribute.

---

## Architecture

Local **FastAPI** backend (Python) wrapping **instaloader** as the crawler + a lightweight **vanilla HTML/JS/CSS** frontend served by the same server (no Node build step — one command to run on Windows).

```
images-crawler/
  backend/
    main.py        # FastAPI app + routes + static serving
    crawler.py     # instaloader wrapper: resolve profile, list blocks, fetch item bytes
    models.py      # pydantic: Block, Item
    auth.py        # login / session save+reuse / browser-cookie import
    cache.py       # local thumbnail + metadata cache
    config.py      # cache dir, session path, rate-limit + page-size settings
  frontend/
    index.html
    app.js
    styles.css
  downloads/       # (gitignored) optional saved files
  .cache/          # (gitignored) thumbnails + session files
  requirements.txt
  README.md
  .gitignore
```

**Dependencies:** `fastapi`, `uvicorn[standard]`, `instaloader`, `httpx`, `pydantic`, `python-multipart`.

**Run:** `pip install -r requirements.txt` → `uvicorn backend.main:app --reload` → open `http://localhost:8000`.

---

## Data model — the "Block"

```
Block { shortcode, type: "post"|"video"|"reel", date, caption, item_count, items[] }
Item  { index, kind: "image"|"video", thumbnail_url, download_url, width, height }
```

**Category mapping (your 3 buckets)** — reuse instaloader's `Post` fields, don't re-scrape:
- `Post.typename == "GraphImage"` → **post** (single photo)
- `Post.typename == "GraphSidecar"` → **post** (carousel = one block, multiple items via `Post.get_sidecar_nodes()`)
- `Post.typename == "GraphVideo"` → **reel** if raw `product_type == "clips"`, else **video**
  - *Implementation note:* confirm `product_type` access on the installed instaloader version (likely `Post._node.get("product_type")`); fall back to treating all `GraphVideo` as "video" if unavailable.

---

## Backend endpoints (`backend/main.py`)

1. `POST /api/login` *(optional but recommended)* — log in with your own account OR import browser cookies; save a reusable session file. Improves reliability and reduces blocking. Reuse instaloader: `L.login()`, `L.save_session_to_file()`, `L.load_session_from_file()`.
2. `POST /api/crawl` — body `{ target, max_posts?, types? }`. Resolve username from a profile URL/handle, then iterate `Profile.from_username(...).get_posts()` and build **metadata-only** blocks (no full-media download yet — fast preview). Supports a `max_posts` cap + later "load more".
3. `GET /api/thumbnail/{shortcode}/{index}` — proxy + cache a small preview image (avoids CDN CORS/expiry; keeps Instagram hits down).
4. `GET /api/download/{shortcode}/{index}` — stream the **full-resolution original** with `Content-Disposition: attachment`. Pick the **largest** entry in `display_resources` for images; `video_url` for video. Stream raw bytes (no PIL/re-encode) → byte-identical.
5. `POST /api/download-block/{shortcode}` *(optional)* — zip all items in a block.
6. Static serving for `frontend/`.

**Crawler internals (`crawler.py`)** reuse these instaloader objects (no custom HTTP scraping): `Instaloader()`, `Profile.from_username`, `profile.get_posts()`, and per-post `shortcode`, `typename`, `date_utc`, `caption`, `is_video`, `url`, `video_url`, `mediacount`, `get_sidecar_nodes()`.

**Rate-limit / blocking mitigations:** reuse one logged-in session across runs; conservative request pacing (instaloader's built-in rate control + small added delays); cache metadata + thumbnails so re-previewing doesn't re-hit Instagram; surface a clear "you may be temporarily rate-limited" state instead of crashing.

---

## Frontend (`frontend/`)

- Input row: profile URL/handle, optional max-posts, type filter checkboxes (post / video / reel), **Crawl** button.
- Results: grid of **block cards** (thumbnail + type badge + date + item count).
- Click a block → **expand** to list each item with its own preview + **Download** button (carousels show all children). Optional "Download all in block".
- Small persistent notice: quality ceiling (1080px) + rate-limit/own-content guidance.
- States: loading, empty, private/inaccessible, rate-limited/blocked, error.

---

## Build order (incremental)

1. Scaffold project, `requirements.txt`, `.gitignore`, `README` (incl. expectation notes).
2. `crawler.py`: resolve target → list blocks (metadata) → print JSON via a small `__main__` test.
3. FastAPI: `/api/crawl`, `/api/thumbnail`, `/api/download` + static serving.
4. Frontend: input → block grid → expand → per-item download.
5. `auth.py`: login + session reuse + cookie import; wire rate-limit config + caching.
6. Polish: type filters, download-all-zip, error/blocked/empty states, quality notice.
7. Verify E2E + byte-for-byte quality check.

---

## Verification

- **Crawl JSON:** run backend, `POST /api/crawl` with your own handle → confirm blocks returned with correct categories and carousel children expanded.
- **E2E in browser:** open `http://localhost:8000`, crawl your account, expand a carousel, download one image and one video; confirm files open and dimensions look right.
- **Quality (the key requirement):** download the same post via the `instaloader` CLI directly, then hash-compare (`Get-FileHash` / `certutil`) the CLI file vs. the app's downloaded file → must be **byte-identical** (proves no extra compression).
- **Session reuse:** second crawl does not re-login (session file loaded); confirm throttling delays apply.
- **Edge cases:** private/non-followed account → graceful "inaccessible" message; a non-owned public account → still lists blocks (with rate-limit caution).

---

## Open notes / caveats to revisit during build

- Verify exact `product_type` access for reel-vs-video on the installed instaloader version.
- Browser-cookie import is the most reliable auth if username/password triggers 2FA/checkpoint.
- Keep request volume modest; large/non-owned profiles carry the highest block risk.
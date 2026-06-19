"""Pydantic request/response models shared between the API and the crawler."""
from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel

MediaKind = Literal["image", "video"]
BlockType = Literal["post", "video", "reel"]


class Item(BaseModel):
    """A single downloadable media file inside a block."""

    index: int
    kind: MediaKind
    thumbnail_url: str
    download_url: str
    width: Optional[int] = None
    height: Optional[int] = None


class Block(BaseModel):
    """One Instagram post. A carousel is one block with several items."""

    shortcode: str
    type: BlockType
    date: str  # ISO 8601, UTC
    caption: str = ""
    item_count: int
    items: List[Item]


class CrawlRequest(BaseModel):
    target: str  # profile URL, @handle, bare username, or a /p//reel/ URL
    max_posts: Optional[int] = None
    types: Optional[List[BlockType]] = None  # filter to these categories


class CrawlResponse(BaseModel):
    username: str
    count: int
    blocks: List[Block]


class LoginRequest(BaseModel):
    username: str
    password: Optional[str] = None  # omit to load a previously saved session


class TwoFactorRequest(BaseModel):
    code: str


class SimpleResponse(BaseModel):
    ok: bool
    status: str  # "ok" | "2fa_required" | "error" | "logged_out"
    message: str = ""
    user: Optional[str] = None

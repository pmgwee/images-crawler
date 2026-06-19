"""Authentication for the shared instaloader instance.

Instagram now requires a logged-in session for almost all profile/post reads,
so logging in with *your own* account is effectively required even to view
public profiles. Sessions are saved to ``.cache/sessions`` and reused.

Three ways to authenticate:
  * username + password (with a 2FA round-trip if enabled)
  * username only -> load a previously saved session file
  * import cookies from your logged-in browser (optional, needs browser_cookie3)
"""
from __future__ import annotations

from typing import Optional

import instaloader

from . import config, crawler
from .models import SimpleResponse

# Remembers which user is mid-2FA so we can save the session after the code step.
_pending_2fa_user: Optional[str] = None


def status() -> SimpleResponse:
    """Report whether we currently have a working logged-in session."""
    try:
        user = crawler.L.test_login()
    except Exception:
        user = None
    if user:
        return SimpleResponse(ok=True, status="ok", user=user,
                              message=f"Logged in as {user}.")
    return SimpleResponse(ok=False, status="logged_out",
                          message="Not logged in.")


def login(username: str, password: Optional[str]) -> SimpleResponse:
    """Log in. With no password, try to load a saved session instead."""
    global _pending_2fa_user
    username = username.strip().lstrip("@")
    L = crawler.L

    if not password:
        return _load_session(username)

    try:
        L.login(username, password)
    except instaloader.exceptions.TwoFactorAuthRequiredException:
        _pending_2fa_user = username
        return SimpleResponse(ok=False, status="2fa_required",
                              message="Two-factor code required.")
    except instaloader.exceptions.BadCredentialsException:
        return SimpleResponse(ok=False, status="error",
                              message="Incorrect username or password.")
    except instaloader.exceptions.ConnectionException as exc:
        return SimpleResponse(ok=False, status="error",
                              message=f"Instagram refused the login (often a "
                                      f"temporary checkpoint/rate-limit). "
                                      f"Try browser-cookie import. Details: {exc}")
    except Exception as exc:  # pragma: no cover - defensive
        return SimpleResponse(ok=False, status="error", message=str(exc))

    return _finish_login(username)


def two_factor(code: str) -> SimpleResponse:
    """Complete a pending 2FA login with the user's authenticator code."""
    global _pending_2fa_user
    if not _pending_2fa_user:
        return SimpleResponse(ok=False, status="error",
                              message="No login is awaiting a 2FA code.")
    try:
        crawler.L.two_factor_login(code.strip())
    except Exception as exc:
        return SimpleResponse(ok=False, status="error",
                              message=f"2FA failed: {exc}")
    user = _pending_2fa_user
    _pending_2fa_user = None
    return _finish_login(user)


def import_browser_cookies(browser: str = "firefox") -> SimpleResponse:
    """Import an existing Instagram session from a logged-in browser.

    Requires the optional ``browser_cookie3`` package.
    """
    try:
        import browser_cookie3  # type: ignore
    except ImportError:
        return SimpleResponse(
            ok=False, status="error",
            message="Install browser_cookie3 first:  pip install browser_cookie3",
        )

    loader = getattr(browser_cookie3, browser.lower(), None)
    if loader is None:
        return SimpleResponse(ok=False, status="error",
                              message=f"Unknown browser '{browser}'.")
    try:
        jar = loader(domain_name="instagram.com")
        crawler.L.context._session.cookies.update(jar)  # noqa: SLF001
        user = crawler.L.test_login()
    except Exception as exc:
        low = str(exc).lower()
        if "admin" in low or "shadow" in low:
            # Windows VSS path (Chrome/Edge app-bound cookie encryption) needs admin.
            return SimpleResponse(
                ok=False, status="error",
                message=(
                    f"Reading {browser}'s cookies needs Administrator rights on Windows "
                    "(recent Chrome/Edge encrypt cookies with app-bound encryption, so a "
                    "Volume Shadow Copy is required). Easiest fix: log into instagram.com in "
                    "Firefox, then Import from browser -> firefox (no admin needed). To keep "
                    f"using {browser}: fully close it and restart this app as Administrator, "
                    f"then retry. Details: {exc}"
                ),
            )
        return SimpleResponse(ok=False, status="error",
                              message=f"Cookie import failed: {exc}")
    if not user:
        return SimpleResponse(
            ok=False, status="error",
            message=f"No active Instagram session found in {browser}. "
                    f"Log into instagram.com in {browser} first.",
        )
    crawler.L.context.username = user
    # The bare ``cookies.update(jar)`` above leaves the context only partially
    # configured (no X-CSRFToken header, no request-timeout wrapper). Persist the
    # cookies, then reload through instaloader's own loader so the session is set
    # up identically to a saved-session login. Fall back to the working in-memory
    # session if the round-trip fails (e.g. browser jar lacks a csrftoken cookie).
    _save(user)
    try:
        crawler.L.load_session_from_file(user, str(config.session_file(user)))
    except Exception:
        pass
    return SimpleResponse(ok=True, status="ok", user=user,
                          message=f"Imported session from {browser}: {user}.")


def logout() -> SimpleResponse:
    """Drop the in-memory session (saved session files are left on disk)."""
    crawler.L.context._session.cookies.clear()  # noqa: SLF001
    crawler.L.context.username = None
    return SimpleResponse(ok=True, status="logged_out", message="Logged out.")


# --- internals --------------------------------------------------------------

def _finish_login(username: str) -> SimpleResponse:
    _save(username)
    return SimpleResponse(ok=True, status="ok", user=username,
                          message=f"Logged in as {username}.")


def _save(username: str) -> None:
    config.ensure_dirs()
    try:
        crawler.L.save_session_to_file(str(config.session_file(username)))
    except Exception:
        pass  # session still usable in-memory even if it can't be persisted


def _load_session(username: str) -> SimpleResponse:
    path = config.session_file(username)
    if not path.exists():
        return SimpleResponse(
            ok=False, status="error",
            message=f"No saved session for '{username}'. Log in with a password "
                    f"or import browser cookies first.",
        )
    try:
        crawler.L.load_session_from_file(username, str(path))
        user = crawler.L.test_login()
    except Exception as exc:
        return SimpleResponse(ok=False, status="error",
                              message=f"Could not load saved session: {exc}")
    if not user:
        return SimpleResponse(ok=False, status="error",
                              message="Saved session has expired. Log in again.")
    return SimpleResponse(ok=True, status="ok", user=user,
                          message=f"Loaded saved session: {user}.")

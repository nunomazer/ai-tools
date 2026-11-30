"""
Claude subscription quota: credentials, shared cache and fetch policy.

Shared by the status line (one account) and claude-usage (all accounts).
Never refreshes OAuth tokens: only Claude Code does that.
"""

import hashlib
import json
import os
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

CACHE_ROOT      = Path("/tmp/claude-statusline-cache")
QUOTA_CACHE_TTL = 60   # seconds — back off from API
USAGE_URL       = "https://api.anthropic.com/api/oauth/usage"
CACHE_FILE_NAME = "quota.json"
FETCHED_AT_KEY  = "_fetched_at"
BACKOFF_MARK_SECONDS = 1   # mtime this far past _fetched_at means a failed attempt touched the file


@dataclass(frozen=True)
class Credentials:
    access_token: str | None
    expires_at: float | None
    subscription_type: str | None

    def is_expired(self, now: float) -> bool:
        return self.expires_at is not None and self.expires_at <= now


@dataclass(frozen=True)
class QuotaResult:
    data: dict | None
    fetched_at: float | None
    source: str
    token_expired: bool


def read_credentials(config_dir: Path) -> Credentials | None:
    try:
        raw = json.loads((config_dir / ".credentials.json").read_text())
    except (OSError, ValueError):
        return None
    oauth = raw.get("claudeAiOauth") if isinstance(raw, dict) else None
    if not isinstance(oauth, dict):
        return None
    expires_ms = oauth.get("expiresAt")
    return Credentials(
        access_token=oauth.get("accessToken"),
        expires_at=expires_ms / 1000 if isinstance(expires_ms, (int, float)) else None,
        subscription_type=oauth.get("subscriptionType"),
    )


def cache_dir_for(config_dir: Path, cache_root: Path | None = None) -> Path:
    """Per-account cache dir; the hash must stay stable to reuse existing caches."""
    account_id = hashlib.sha1(str(config_dir).encode()).hexdigest()[:12]
    d = (cache_root or CACHE_ROOT) / account_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def fetch_usage(token: str) -> dict | None:
    try:
        req = urllib.request.Request(
            USAGE_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "anthropic-beta": "oauth-2025-04-20",
                "Content-Type": "application/json",
                "User-Agent": "claude-code/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                return json.loads(resp.read())
    except Exception:
        pass
    return None


def _read_cache(cache_file: Path) -> tuple[dict, float, float] | None:
    """Return (data, fetched_at, mtime), or None when missing or unreadable."""
    try:
        mtime = cache_file.stat().st_mtime
        data = json.loads(cache_file.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    fetched_at = data.get(FETCHED_AT_KEY)
    if not isinstance(fetched_at, (int, float)):
        fetched_at = mtime
    return data, fetched_at, mtime


def _write_cache_atomic(cache_file: Path, data: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=cache_file.parent, prefix=".quota-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as tmp:
            json.dump(data, tmp)
        os.replace(tmp_name, cache_file)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def get_quota(
    config_dir: Path,
    now: float | None = None,
    fetcher: Callable[[str], dict | None] = fetch_usage,
    cache_root: Path | None = None,
) -> QuotaResult:
    """
    Cache mtime marks the last attempt (backoff); "_fetched_at" marks the data's age.
    An expired token is never used and never refreshed.
    """
    now = time.time() if now is None else now
    cache_file = cache_dir_for(config_dir, cache_root) / CACHE_FILE_NAME
    cached = _read_cache(cache_file)

    if cached and now - cached[2] < QUOTA_CACHE_TTL:
        data, fetched_at, mtime = cached
        touched_after_failure = FETCHED_AT_KEY in data and mtime - fetched_at > BACKOFF_MARK_SECONDS
        return QuotaResult(data, fetched_at, "stale" if touched_after_failure else "cache", False)

    creds = read_credentials(config_dir)
    token_usable = bool(creds and creds.access_token and not creds.is_expired(now))

    if token_usable:
        data = fetcher(creds.access_token)
        if data:
            stamped = {**data, FETCHED_AT_KEY: now}
            _write_cache_atomic(cache_file, stamped)
            os.utime(cache_file, (now, now))   # mtime == _fetched_at marks a successful fetch
            return QuotaResult(stamped, now, "api", False)
        if cached:
            cache_file.touch()
            return QuotaResult(cached[0], cached[1], "stale", False)
        return QuotaResult(None, None, "none", False)

    if cached:
        return QuotaResult(cached[0], cached[1], "stale", True)
    return QuotaResult(None, None, "none", creds is not None)

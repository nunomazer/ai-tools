"""ANSI colors, bars and time formatting shared by the status line and claude-usage."""

import re
import unicodedata
from datetime import datetime, timezone

from i18n import t, weekday_abbr

RESET  = "\033[0m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
CYAN   = "\033[36m"
GREEN  = "\033[32m"
YELLOW = "\033[33m"
RED    = "\033[31m"

FILL  = "█"
EMPTY = "░"
SEP   = f" {DIM}·{RESET} "

ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def color_for(pct: float) -> str:
    if pct >= 80:
        return RED
    if pct >= 50:
        return YELLOW
    return GREEN


def bar(pct: float, width: int = 10) -> str:
    pct = max(0.0, min(100.0, float(pct)))
    filled = round(pct / 100 * width)
    c = color_for(pct)
    return f"{c}{FILL * filled}{DIM}{EMPTY * (width - filled)}{RESET}"


def time_until(iso: str, show_clock: bool = False) -> str:
    try:
        target = datetime.fromisoformat(iso)
        delta = int((target - datetime.now(timezone.utc)).total_seconds())
        if delta <= 0:
            return t("age.now")
        h, m = delta // 3600, (delta % 3600) // 60
        remaining = f"{h}h{m:02d}m" if h else f"{m}m"
        if show_clock:
            local = target.astimezone().strftime("%H:%M")
            return f"{remaining} ({local})"
        return remaining
    except Exception:
        return "?"


def expires_at(iso: str) -> str:
    """Return weekday + local time for the expiration timestamp."""
    try:
        dt = datetime.fromisoformat(iso).astimezone()
        return f"{weekday_abbr(dt.weekday())} {dt.strftime('%H:%M')}"
    except Exception:
        return "?"


def local_clock(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%H:%M")
    except (TypeError, ValueError):
        return "—"


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def visible_len(s: str) -> int:
    """Terminal columns taken by s: ANSI codes count 0, wide (CJK, emoji) 2, combining marks 0."""
    return sum(_char_width(ch) for ch in ANSI_RE.sub("", s))


def truncate(text: str, width: int) -> str:
    """Cut plain text to at most width terminal columns, ending with an ellipsis when cut."""
    if visible_len(text) <= width:
        return text
    out, used = "", 0
    for ch in text:
        w = _char_width(ch)
        if used + w > width - 1:
            break
        out, used = out + ch, used + w
    return out + "…"


def pad(s: str, width: int) -> str:
    return s + " " * max(0, width - visible_len(s))

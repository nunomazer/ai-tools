#!/usr/bin/env python3
"""
Claude Code Status Line — multi-line
Line 1: model · effort · dir · git · context · api time · cost · lines
Line 2: quota bars — 5h · 7d · per-model · extra usage
"""

import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import quota
from i18n import t
from termfmt import (
    BOLD, CYAN, DIM, RESET, SEP, YELLOW,
    bar, color_for, expires_at, time_until,
)

# Force UTF-8 output (required for block chars on some terminals)
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ── Config ────────────────────────────────────────────────────────────────────

def get_config_dir() -> Path:
    """Resolve the active Claude config dir (per-account when CLAUDE_CONFIG_DIR is set)."""
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env) if env else Path.home() / ".claude"


CACHE_DIR = quota.cache_dir_for(get_config_dir())


# ── Helpers ───────────────────────────────────────────────────────────────────

def read_json_input() -> dict:
    try:
        return json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return {}


def cache_get(key: str, ttl: int) -> str | None:
    f = CACHE_DIR / f"{key}.cache"
    if f.exists() and (time.time() - f.stat().st_mtime) < ttl:
        return f.read_text().strip()
    return None


def cache_set(key: str, value: str) -> None:
    (CACHE_DIR / f"{key}.cache").write_text(value)


def cache_touch(key: str) -> None:
    f = CACHE_DIR / f"{key}.cache"
    if f.exists():
        f.touch()


def fmt_cost(v: float | str) -> str:
    try:
        f = float(v)
        return f"{f:.2f}" if f > 0.001 else "—"
    except (ValueError, TypeError):
        return "—"


def fmt_duration(total_seconds: int) -> str:
    """Format seconds into human-readable h m s."""
    if total_seconds < 1:
        return ""
    h, rem = divmod(total_seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def fmt_ms(ms: int | str) -> str:
    try:
        v = int(ms)
        if v <= 0:
            return "—"
        secs = v // 1000
        dur = fmt_duration(secs)
        return dur if dur else f"{v}ms"
    except (ValueError, TypeError):
        return "—"


def fmt_pct(v: float) -> str:
    return f"{v:.0f}%"


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


# ── Session data ──────────────────────────────────────────────────────────────

def get_git_info(cwd: str) -> str:
    try:
        subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            cwd=cwd, capture_output=True, check=True, timeout=2,
        )
        branch = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=cwd, capture_output=True, text=True, timeout=2,
        ).stdout.strip()
        if not branch:
            return ""
        raw = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=cwd, capture_output=True, text=True, timeout=2,
        ).stdout.strip()
        count = len(raw.splitlines()) if raw else 0
        suffix = f"±{count}" if count else ""
        return f"🌿 {branch}{suffix}"
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError, FileNotFoundError):
        return ""


def get_output_style(data: dict) -> str:
    """Return output style name from statusline input (e.g. 'fast', 'default')."""
    style = data.get("output_style", {}).get("name", "")
    return style if style and style != "default" else ""


def get_bedrock_target() -> tuple[str, str] | None:
    """Return (AWS profile, region) when the session runs on Amazon Bedrock, else None."""
    if os.environ.get("CLAUDE_CODE_USE_BEDROCK", "").lower() not in ("1", "true"):
        return None
    profile = os.environ.get("AWS_PROFILE") or "default"
    region  = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "?"
    return profile, region


# ── Quota ─────────────────────────────────────────────────────────────────────

def quota_from_input(data: dict) -> dict | None:
    """
    Build a minimal quota dict from the session's rate_limits input.

    Used as a last-resort fallback when the API is unreachable and no cache
    exists — the shape mirrors what fetch_usage_api() returns so build_line2
    can consume either source uniformly.
    """
    rl = data.get("rate_limits") or {}
    if not rl:
        return None
    result: dict = {}
    for key in ("five_hour", "seven_day"):
        entry = rl.get(key)
        if not entry:
            continue
        resets_at = entry.get("resets_at")
        iso = ""
        if resets_at:
            try:
                iso = datetime.fromtimestamp(int(resets_at), tz=timezone.utc).isoformat()
            except (ValueError, TypeError, OSError):
                iso = ""
        result[key] = {
            "utilization": entry.get("used_percentage", 0),
            "resets_at":   iso,
        }
    return result or None


# ── Lines ─────────────────────────────────────────────────────────────────────

def build_line1(data: dict) -> str:
    model  = data.get("model", {}).get("display_name", "Model")
    cwd    = data.get("workspace", {}).get("current_dir", os.getcwd())
    cost   = data.get("cost", {})
    ctx    = data.get("context_window", {})

    git   = get_git_info(cwd)
    style = get_output_style(data)

    ctx_pct = ctx.get("used_percentage")
    ctx_str = f"{color_for(ctx_pct)}{ctx_pct}%{RESET}" if ctx_pct is not None else "?"

    style_str = ""
    if style:
        style_str = f" {YELLOW}{style}{RESET}"

    lines_added   = cost.get("total_lines_added", 0)
    lines_removed = cost.get("total_lines_removed", 0)
    changes_str   = f" 📝 +{lines_added}−{lines_removed}" if (lines_added or lines_removed) else ""

    dir_str = f"📁 {Path(cwd).name}"
    if git:
        dir_str += f"  {git}{changes_str}"
    elif changes_str:
        dir_str += changes_str

    tok_in  = ctx.get("total_input_tokens", 0)
    tok_out = ctx.get("total_output_tokens", 0)
    tok_str = f"{fmt_tokens(tok_in)}↓ {fmt_tokens(tok_out)}↑"

    parts = [
        f"{CYAN}{model}{RESET}{style_str}",
        dir_str,
        f"{BOLD}{CYAN}⏩{RESET} {fmt_ms(cost.get('total_api_duration_ms', 0))}",
        f"📊 {ctx_str}",
        f"🧩 {tok_str}",
        f"💲 {fmt_cost(cost.get('total_cost_usd', 0))}",
    ]
    return SEP.join(parts)


def build_line2(usage: dict | None) -> str:
    if not usage:
        return f"{DIM}{t('sl.quota_unavailable')}{RESET}"

    segments = []

    # 5-hour window
    fh = usage.get("five_hour")
    if fh:
        u = fh["utilization"]
        segments.append(
            f"{BOLD}{CYAN}⏰{RESET} {t('sl.session')} ↺{time_until(fh.get('resets_at', ''), show_clock=True)} {bar(u)} {color_for(u)}{fmt_pct(u)}{RESET}"
        )

    # 7-day total
    sd = usage.get("seven_day")
    if sd:
        u = sd["utilization"]
        segments.append(
            f"📅 {t('sl.week')} ↺{expires_at(sd.get('resets_at', ''))} {bar(u)} {color_for(u)}{fmt_pct(u)}{RESET}"
        )

    # Per-model 7-day (only non-null entries)
    per_model = {
        "seven_day_opus":       "opus",
        "seven_day_sonnet":     "sonnet",
        "seven_day_haiku":      "haiku",
        "seven_day_oauth_apps": "apps",
        "seven_day_cowork":     "cowork",
    }
    for key, label in per_model.items():
        entry = usage.get(key)
        if entry:
            u = entry["utilization"]
            segments.append(f"{label} {bar(u, 6)} {color_for(u)}{fmt_pct(u)}{RESET}")

    # iguana_necktie — unknown internal feature, show if populated
    iguana = usage.get("iguana_necktie")
    if iguana:
        u = iguana.get("utilization", 0)
        segments.append(f"🦎 {bar(u, 6)} {color_for(u)}{fmt_pct(u)}{RESET}")

    # Extra usage (pay-as-you-go credits) — only when enabled; amounts come in minor units
    extra = usage.get("extra_usage") or {}
    if extra.get("is_enabled"):
        scale = 10 ** (extra.get("decimal_places") or 0)
        u     = extra.get("utilization") or 0
        used  = (extra.get("used_credits") or 0) / scale
        limit = (extra.get("monthly_limit") or 0) / scale
        segments.append(
            f"extra {bar(u, 6)} {color_for(u)}{fmt_pct(u)}{RESET} "
            f"{DIM}${used:.2f}/${limit:.2f}{RESET}"
        )

    return SEP.join(segments) if segments else f"{DIM}{t('sl.no_data')}{RESET}"


def build_line2_bedrock(profile: str, region: str) -> str:
    """Bedrock sessions bill the AWS account, so the subscription quota does not apply."""
    return SEP.join([f"☁️  {BOLD}Bedrock{RESET}", profile, region, f"{DIM}{t('sl.no_plan_quota')}{RESET}"])


def main() -> None:
    data  = read_json_input()
    # Save input for debugging
    (CACHE_DIR / "debug_input.json").write_text(json.dumps(data, indent=2))
    print(build_line1(data))
    bedrock = get_bedrock_target()
    if bedrock:
        print(build_line2_bedrock(*bedrock))
        return
    usage = quota.get_quota(get_config_dir()).data or quota_from_input(data)
    print(build_line2(usage))


if __name__ == "__main__":
    main()

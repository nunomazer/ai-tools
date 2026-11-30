#!/usr/bin/env python3
"""
claude-usage — 5h and weekly quota of every Claude Code account, side by side.

Accounts are the subfolders of CLAUDE_USAGE_ACCOUNTS_DIR (or --accounts-dir)
that hold a .credentials.json. Reads the status line's shared cache and only
calls the API with a still-valid token; it never refreshes tokens.
"""

import argparse
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

import quota
import sessions
from i18n import t, tn
from quota import Credentials, QuotaResult
from sessions import Session, SessionSummary
from termfmt import BOLD, DIM, GREEN, RED, RESET, YELLOW, bar, color_for, expires_at, local_clock, pad, truncate, visible_len

ACCOUNTS_ENV = "CLAUDE_USAGE_ACCOUNTS_DIR"
DEFAULT_WATCH_SECONDS = 30
PLAN_WIDTH = 5
FULL_BAR_WIDTH = 10
NARROW_BAR_WIDTH = 5
FIVE_HOUR_EXTRA = 11    # space + "100%" + space + "HH:MM"
WEEKLY_EXTRA = 15       # space + "100%" + space + "sáb HH:MM"
FALLBACK_TERMINAL_SIZE = (140, 40)
COLUMN_GAP = "  "
SESSION_STATE_WIDTH = 7
SESSION_KIND_WIDTH = 11
SESSION_NAME_WIDTH = 20       # default when rendering a block on its own
SESSION_NAME_MIN_WIDTH = 12
SESSION_MEMORY_WIDTH = 7      # "999 MB" / "1,6 GB"
SESSION_PROJECT_WIDTH = 18
SESSION_IDLE_WIDTH = 9
SESSION_OPENED_WIDTH = 16
CLEAR_SCREEN = "\033[H\033[2J"


@dataclass(frozen=True)
class Layout:
    bar_width: int
    compact_sessions: bool

    @property
    def five_hour_width(self) -> int:
        return self.bar_width + FIVE_HOUR_EXTRA

    @property
    def weekly_width(self) -> int:
        return self.bar_width + WEEKLY_EXTRA


FULL_LAYOUT = Layout(FULL_BAR_WIDTH, compact_sessions=False)
LAYOUTS = (FULL_LAYOUT, Layout(NARROW_BAR_WIDTH, False), Layout(NARROW_BAR_WIDTH, True))


@dataclass(frozen=True)
class Account:
    label: str
    config_dir: Path


@dataclass(frozen=True)
class AccountStatus:
    account: Account
    credentials: Credentials | None
    result: QuotaResult
    sessions: list[Session] | None = None


def label_for(dirname: str) -> str:
    label = dirname.removeprefix("claude-").removesuffix("-account")
    return label or dirname


def resolve_accounts_dir(cli_value: str | None, env: Mapping[str, str]) -> Path | None:
    value = cli_value or env.get(ACCOUNTS_ENV)
    return Path(value).expanduser() if value else None


def _has_credentials(d: Path) -> bool:
    try:
        return d.is_dir() and (d / ".credentials.json").is_file()
    except OSError:
        return False


def discover_accounts(base: Path) -> list[Account]:
    accounts = [Account(label_for(d.name), d) for d in base.iterdir() if _has_credentials(d)]
    return sorted(accounts, key=lambda a: a.label)


def _status_for(
    account: Account,
    now: float,
    get_quota: Callable[..., QuotaResult],
    load_sessions: Callable[[Path], list[Session]] | None,
) -> AccountStatus:
    try:
        credentials = quota.read_credentials(account.config_dir)
    except Exception:
        credentials = None
    try:
        result = get_quota(account.config_dir, now=now)
    except Exception:
        result = QuotaResult(None, None, "none", False)
    live_sessions = None
    if load_sessions is not None:
        try:
            live_sessions = load_sessions(account.config_dir)
        except Exception:
            live_sessions = None
    return AccountStatus(account, credentials, result, live_sessions)


def collect(
    accounts: list[Account],
    now: float,
    get_quota: Callable[..., QuotaResult] = quota.get_quota,
    load_sessions: Callable[[Path], list[Session]] | None = None,
) -> list[AccountStatus]:
    if not accounts:
        return []
    with ThreadPoolExecutor(max_workers=len(accounts)) as pool:
        return list(pool.map(lambda a: _status_for(a, now, get_quota, load_sessions), accounts))


def fmt_duration(seconds: float) -> str:
    """How long a session has been in its current state ("for 4d" / "há 4d")."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return t("age.now")
    if seconds < 3600:
        return t("dur.minutes", n=seconds // 60)
    if seconds < 86400:
        return t("dur.hours", n=seconds // 3600)
    return t("dur.days", n=seconds // 86400)


def fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return t("age.now")
    if seconds < 3600:
        return t("age.minutes", n=seconds // 60)
    if seconds < 86400:
        return t("age.hours", n=seconds // 3600)
    return t("age.days", n=seconds // 86400)


def plan_label(subscription_type: str | None) -> str:
    if subscription_type is None:
        return "—"
    return "ent" if subscription_type == "enterprise" else subscription_type


def _reset_timestamp(entry: dict | None) -> float | None:
    if not entry or not entry.get("resets_at"):
        return None
    try:
        return datetime.fromisoformat(entry["resets_at"]).timestamp()
    except (TypeError, ValueError):
        return None


def render_window(entry: dict | None, now: float, weekly: bool, bar_width: int = FULL_BAR_WIDTH) -> str:
    if entry is None:
        return ""
    reset_ts = _reset_timestamp(entry)
    if reset_ts is not None and reset_ts <= now:
        return f"{DIM}{t('window.reset')}{RESET}"
    utilization = float(entry.get("utilization") or 0)
    reset = entry.get("resets_at") or ""
    reset_text = (expires_at(reset) if reset else "—") if weekly else local_clock(reset)
    return f"{bar(utilization, bar_width)} {color_for(utilization)}{utilization:>3.0f}%{RESET} {reset_text}"


def _compact_session_summary(summary: SessionSummary) -> str:
    parts = []
    if summary.running:
        parts.append(f"{summary.running}▶")
    if summary.idle:
        parts.append(f"{summary.idle}‖")
    text = " ".join(parts)
    if summary.forgotten:
        color = RED if summary.long_forgotten else YELLOW
        text += f" {color}({summary.forgotten}!){RESET}"
    return text


def fmt_session_summary(summary: SessionSummary | None, compact: bool = False) -> str:
    if summary is None or summary.running + summary.idle == 0:
        return "—"
    if compact:
        return _compact_session_summary(summary)
    parts = []
    if summary.running:
        parts.append(t("summary.running", n=summary.running))
    if summary.idle:
        parts.append(tn("summary.idle", summary.idle))
    text = " · ".join(parts)
    if summary.forgotten:
        color = RED if summary.long_forgotten else YELLOW
        label = tn("summary.forgotten", summary.forgotten)
        text += f" {color}({label}){RESET}"
    return text


def _session_summary_text(status: AccountStatus, now: float, compact: bool = False) -> str:
    if status.sessions is None:
        return fmt_session_summary(None)
    return fmt_session_summary(sessions.summarize(status.sessions, now), compact)


def fmt_bytes(n: int | None) -> str:
    if n is None:
        return "—"
    if n < 1024**3:
        return f"{n / 1024**2:.0f} MB"
    return f"{n / 1024**3:.1f} GB".replace(".", ",")


def _session_row(session: Session, now: float, name_width: int = SESSION_NAME_WIDTH) -> str:
    running = sessions.is_running(session)
    state = f"{GREEN}{t('session.running')}{RESET}" if running else t("session.idle")
    idle = sessions.idle_seconds(session, now)
    idle_text = "—" if idle is None else fmt_duration(idle)
    if sessions.is_long_forgotten(session, now):
        idle_text = f"{RED}{idle_text}{RESET}"
    elif sessions.is_forgotten(session, now):
        idle_text = f"{YELLOW}{idle_text}{RESET}"
    opened = "—" if session.started_at is None else t("session.opened", age=fmt_age(now - session.started_at))
    columns = [
        pad(state, SESSION_STATE_WIDTH),
        pad(idle_text, SESSION_IDLE_WIDTH),
        pad(t("kind.interactive") if session.kind == "interactive" else session.kind, SESSION_KIND_WIDTH),
        pad(truncate(session.name, name_width), name_width),
        pad(truncate(session.project, SESSION_PROJECT_WIDTH), SESSION_PROJECT_WIDTH),
        pad(opened, SESSION_OPENED_WIDTH),
        fmt_bytes(session.rss_bytes),
    ]
    return "  " + COLUMN_GAP.join(columns)


def render_session_block(
    status: AccountStatus, now: float, max_rows: int | None = None, name_width: int = SESSION_NAME_WIDTH,
) -> list[str]:
    if not status.sessions:
        return []
    count = len(status.sessions)
    known_rss = [s.rss_bytes for s in status.sessions if s.rss_bytes is not None]
    total = sum(known_rss) if known_rss else None
    header = f"{BOLD}{status.account.label}{RESET} · {tn('block.sessions', count)} · {fmt_bytes(total)}"
    ordered = sessions.sort_sessions(status.sessions, now)
    rows = [_session_row(s, now, name_width) for s in ordered[:max_rows]]
    hidden = len(ordered) - len(rows)
    if hidden:
        rows.append(f"{DIM}  {tn('block.more', hidden)}{RESET}")
    return [header] + rows


def _age_text(result: QuotaResult, now: float) -> str:
    if result.fetched_at is None:
        return ""
    age = fmt_age(now - result.fetched_at)
    if result.token_expired:
        return f"{DIM}{age} · {t('data.token_expired')}{RESET}"
    if result.source == "stale":
        return f"{DIM}{age} · {t('data.fetch_failed')}{RESET}"
    return age


def render_row(
    status: AccountStatus,
    now: float,
    is_current: bool,
    label_width: int = 0,
    sessions_width: int = 0,
    layout: Layout = FULL_LAYOUT,
) -> str:
    result = status.result
    data = result.data
    plan = plan_label(status.credentials.subscription_type if status.credentials else None)
    windows_width = layout.five_hour_width + len(COLUMN_GAP) + layout.weekly_width
    if result.source == "none" or data is None:
        body = pad(f"{DIM}{t('row.no_data')}{RESET}", windows_width)
    elif data.get("five_hour") is None and data.get("seven_day") is None:
        body = pad(f"{DIM}{t('row.no_windows')}{RESET}", windows_width)
    else:
        body = (
            pad(render_window(data.get("five_hour"), now, False, layout.bar_width), layout.five_hour_width)
            + COLUMN_GAP
            + pad(render_window(data.get("seven_day"), now, True, layout.bar_width), layout.weekly_width)
        )
    marker = f"{BOLD}▶{RESET} " if is_current else "  "
    label = f"{BOLD}{status.account.label}{RESET}" if is_current else status.account.label
    return (
        marker
        + pad(label, label_width)
        + COLUMN_GAP
        + pad(plan, PLAN_WIDTH)
        + COLUMN_GAP
        + body
        + COLUMN_GAP
        + pad(_session_summary_text(status, now, layout.compact_sessions), sessions_width)
        + COLUMN_GAP
        + _age_text(result, now)
    ).rstrip()


def sort_by_weekly_reset(statuses: list[AccountStatus], now: float) -> list[AccountStatus]:
    """Soonest weekly reset first: that account's remaining quota is lost soonest."""
    def key(status: AccountStatus) -> tuple[int, float, str]:
        data = status.result.data or {}
        reset_ts = _reset_timestamp(data.get("seven_day"))
        if reset_ts is None or reset_ts <= now:
            return (1, 0.0, status.account.label)
        return (0, reset_ts, status.account.label)

    return sorted(statuses, key=key)


def _same_dir(a: Path, b: Path | None) -> bool:
    if b is None:
        return False
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def _table_lines(
    statuses: list[AccountStatus],
    now: float,
    current_dir: Path | None,
    interval: int | None,
    layout: Layout,
) -> list[str]:
    label_width = max([visible_len(s.account.label) for s in statuses] + [visible_len(t("col.account"))])
    sessions_width = max(
        [visible_len(_session_summary_text(s, now, layout.compact_sessions)) for s in statuses] + [visible_len(t("col.sessions"))]
    )
    header_columns = (
        "  "
        + pad(t("col.account"), label_width) + COLUMN_GAP
        + pad(t("col.plan"), PLAN_WIDTH) + COLUMN_GAP
        + pad(t("col.five_hour"), layout.five_hour_width) + COLUMN_GAP
        + pad(t("col.week"), layout.weekly_width) + COLUMN_GAP
        + pad(t("col.sessions"), sessions_width) + COLUMN_GAP
        + t("col.data")
    )
    clock = datetime.fromtimestamp(now).strftime("%H:%M")
    right = f"{clock} · ↻ {interval}s" if interval else clock
    title = f"{BOLD}Claude · quotas{RESET}"
    gap = max(2, visible_len(header_columns) - visible_len(title) - len(right))
    lines = [
        title + " " * gap + f"{DIM}{right}{RESET}",
        f"{DIM}{header_columns}{RESET}",
    ]
    lines += [
        render_row(s, now, _same_dir(s.account.config_dir, current_dir), label_width, sessions_width, layout)
        for s in statuses
    ]
    return lines


def _fit_layout(
    statuses: list[AccountStatus], now: float, current_dir: Path | None, interval: int | None, columns: int,
) -> list[str]:
    """First layout whose lines fit the terminal width; the most compact one otherwise."""
    lines: list[str] = []
    for layout in LAYOUTS:
        lines = _table_lines(statuses, now, current_dir, interval, layout)
        if max(visible_len(line) for line in lines) <= columns:
            break
    return lines


def _session_row_caps(row_counts: list[int], available_lines: int) -> list[int | None]:
    """
    Rows to show per block so all blocks fit in available_lines (None = every row).

    Each block costs a blank line and a header, plus a "… +N" line while rows are hidden.
    Rows are handed out round-robin so every block shows its top (running or most
    forgotten) sessions first; revealing the last hidden row is free because it
    replaces the "… +1" line.
    """
    full_cost = sum(2 + n for n in row_counts)
    if full_cost <= available_lines:
        return [None] * len(row_counts)
    caps = [0] * len(row_counts)
    budget = available_lines - sum(2 + (1 if n else 0) for n in row_counts)
    progress = True
    while budget >= 0 and progress:
        progress = False
        for i, n in enumerate(row_counts):
            if caps[i] >= n:
                continue
            cost = 0 if n - caps[i] == 1 else 1
            if cost <= budget:
                caps[i] += 1
                budget -= cost
                progress = True
    return caps


def _session_fixed_width() -> int:
    """Columns a session row takes besides the name: indent, other columns and gaps."""
    others = [
        SESSION_STATE_WIDTH, SESSION_IDLE_WIDTH, SESSION_KIND_WIDTH,
        SESSION_PROJECT_WIDTH, SESSION_OPENED_WIDTH, SESSION_MEMORY_WIDTH,
    ]
    return 2 + sum(others) + len(COLUMN_GAP) * len(others)


def _session_name_width(statuses: list[AccountStatus], columns: int | None) -> int:
    """Longest session name, shrunk only as much as the terminal width requires."""
    longest = max((visible_len(s.name) for st in statuses for s in st.sessions or []), default=0)
    width = max(SESSION_NAME_MIN_WIDTH, longest)
    if columns is not None:
        width = min(width, max(SESSION_NAME_MIN_WIDTH, columns - _session_fixed_width()))
    return width


def render_table(
    statuses: list[AccountStatus],
    now: float,
    current_dir: Path | None,
    interval: int | None,
    show_sessions: bool = False,
    size: tuple[int, int] | None = None,
    fit_height: bool = False,
) -> str:
    """size = (columns, lines) of the terminal; None renders the full layout with every session row."""
    if size is None:
        lines = _table_lines(statuses, now, current_dir, interval, FULL_LAYOUT)
    else:
        lines = _fit_layout(statuses, now, current_dir, interval, size[0])
    if show_sessions:
        with_sessions = [s for s in statuses if s.sessions]
        name_width = _session_name_width(with_sessions, size[0] if size else None)
        caps: list[int | None] = [None] * len(with_sessions)
        if size is not None and fit_height and with_sessions:
            available = size[1] - 1 - len(lines)
            caps = _session_row_caps([len(s.sessions) for s in with_sessions], available)
        for status, cap in zip(with_sessions, caps):
            lines += [""] + render_session_block(status, now, cap, name_width)
    return "\n".join(lines)


def _build_table(
    base: Path,
    current_dir: Path | None,
    interval: int | None,
    show_sessions: bool = False,
    fit_height: bool = False,
) -> str | None:
    accounts = discover_accounts(base)
    if not accounts:
        return None
    now = time.time()
    load_sessions = None
    if sessions.PROC_ROOT.is_dir():
        pid_domain = sessions.current_pid_domain()
        load_sessions = lambda config_dir: sessions.list_sessions(config_dir, pid_domain)  # noqa: E731
    statuses = sort_by_weekly_reset(collect(accounts, now, load_sessions=load_sessions), now)
    size = tuple(shutil.get_terminal_size(FALLBACK_TERMINAL_SIZE))
    return render_table(statuses, now, current_dir, interval, show_sessions, size, fit_height)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="claude-usage", description=t("cli.description"))
    parser.add_argument("--accounts-dir", help=t("cli.accounts_dir", env=ACCOUNTS_ENV))
    parser.add_argument("--watch", nargs="?", const=DEFAULT_WATCH_SECONDS, type=int, metavar="N",
                        help=t("cli.watch", n=DEFAULT_WATCH_SECONDS))
    parser.add_argument("--sessions", action="store_true", help=t("cli.sessions"))
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    base = resolve_accounts_dir(args.accounts_dir, os.environ)
    if base is None:
        print(t("err.unconfigured", env=ACCOUNTS_ENV), file=sys.stderr)
        return 2
    if not base.is_dir():
        print(t("err.missing_dir"), file=sys.stderr)
        return 2

    current = os.environ.get("CLAUDE_CONFIG_DIR")
    current_dir = Path(current) if current else None

    table = _build_table(base, current_dir, args.watch, args.sessions, fit_height=bool(args.watch))
    if table is None:
        print(t("err.no_accounts"), file=sys.stderr)
        return 1
    if not args.watch:
        print(table)
        return 0

    try:
        while True:
            sys.stdout.write(CLEAR_SCREEN + table + "\n")
            sys.stdout.flush()
            time.sleep(args.watch)
            try:
                table = _build_table(base, current_dir, args.watch, args.sessions, fit_height=True) or table
            except Exception:
                pass  # transient (e.g. Insync mid-sync): keep showing the previous table
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())

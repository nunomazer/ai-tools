"""
Live Claude Code sessions of one account, read from <config_dir>/sessions/*.json.

A session counts as live only when its process still exists on this machine
with the same start time (/proc), so stale files, reused PIDs and files synced
from another machine are left out. Linux only; read-only.
"""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

PROC_ROOT = Path("/proc")
MACHINE_ID_FILE = Path("/etc/machine-id")

FORGOTTEN_AFTER = 24 * 3600
LONG_FORGOTTEN_AFTER = 72 * 3600

STAT_STARTTIME_INDEX = 19   # field 22 of /proc/<pid>/stat, counted after the "(comm)" field

TITLE_CHUNK_BYTES = 64 * 1024
TITLE_MAX_BYTES = 8 * 1024 * 1024   # transcripts can reach hundreds of MB; the title is repeated near the end
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]+$")


@dataclass(frozen=True)
class Session:
    pid: int
    name: str
    project: str
    kind: str
    status: str
    started_at: float | None
    updated_at: float | None
    rss_bytes: int | None


@dataclass(frozen=True)
class SessionSummary:
    running: int
    idle: int
    forgotten: int
    long_forgotten: int
    rss_bytes: int


def is_running(session: Session) -> bool:
    return session.status == "busy"


def idle_seconds(session: Session, now: float) -> float | None:
    return None if session.updated_at is None else now - session.updated_at


def is_forgotten(session: Session, now: float) -> bool:
    idle = idle_seconds(session, now)
    return not is_running(session) and idle is not None and idle > FORGOTTEN_AFTER


def is_long_forgotten(session: Session, now: float) -> bool:
    idle = idle_seconds(session, now)
    return not is_running(session) and idle is not None and idle > LONG_FORGOTTEN_AFTER


def current_pid_domain(proc_root: Path = PROC_ROOT, machine_id_file: Path = MACHINE_ID_FILE) -> str | None:
    """Mirrors Claude Code's pidDomain: linux:<machine-id>:<pid namespace>."""
    try:
        machine_id = machine_id_file.read_text().strip()
        pid_ns = os.readlink(proc_root / "self" / "ns" / "pid")
    except (OSError, ValueError):
        return None
    return f"linux:{machine_id}:{pid_ns}" if machine_id else None


def process_start(pid: int, proc_root: Path = PROC_ROOT) -> str | None:
    try:
        text = (proc_root / str(pid) / "stat").read_text(errors="replace")
    except (OSError, ValueError):
        return None
    fields = text.rpartition(")")[2].split()
    return fields[STAT_STARTTIME_INDEX] if len(fields) > STAT_STARTTIME_INDEX else None


def process_rss(pid: int, proc_root: Path = PROC_ROOT) -> int | None:
    try:
        lines = (proc_root / str(pid) / "status").read_text().splitlines()
    except (OSError, ValueError):
        return None
    for line in lines:
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) * 1024
    return None


def _ms_to_seconds(value: object) -> float | None:
    return value / 1000 if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _text(value: object) -> str:
    """Strip control characters so a session name cannot move the cursor or clear the screen."""
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127)


def _parse_ai_title(line: bytes) -> str | None:
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict) or record.get("type") != "ai-title":
        return None
    title = _text(record.get("aiTitle"))
    return title or None


def read_ai_title(config_dir: Path, session_id: object) -> str | None:
    """
    Latest "ai-title" record of the session transcript: the title Claude Code shows in the terminal.
    Reads the transcript backwards in chunks, up to TITLE_MAX_BYTES.
    """
    if not isinstance(session_id, str) or not SESSION_ID_RE.match(session_id):
        return None
    try:
        transcript = next((config_dir / "projects").glob(f"*/{session_id}.jsonl"), None)
        if transcript is None:
            return None
        with transcript.open("rb") as f:
            position = f.seek(0, os.SEEK_END)
            carry, scanned = b"", 0
            while position > 0 and scanned < TITLE_MAX_BYTES:
                step = min(TITLE_CHUNK_BYTES, position)
                position -= step
                f.seek(position)
                lines = (f.read(step) + carry).split(b"\n")
                scanned += step
                carry = lines[0] if position > 0 else b""
                complete = lines[1:] if position > 0 else lines
                for line in reversed(complete):
                    if b'"ai-title"' in line:
                        title = _parse_ai_title(line)
                        if title:
                            return title
    except OSError:
        return None
    return None


def _read_session(path: Path, pid_domain: str | None, proc_root: Path) -> Session | None:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    pid = raw.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    domain = raw.get("pidDomain")
    if pid_domain is not None and domain is not None and domain != pid_domain:
        return None
    proc_start = raw.get("procStart")
    if proc_start is None or process_start(pid, proc_root) != str(proc_start):
        return None
    cwd = _text(raw.get("cwd"))
    name = _text(raw.get("name"))
    if raw.get("nameSource") == "derived":
        name = read_ai_title(path.parent.parent, raw.get("sessionId")) or name
    return Session(
        pid=pid,
        name=name,
        project=Path(cwd).name if cwd else "",
        kind=_text(raw.get("kind")),
        status=_text(raw.get("status")),
        started_at=_ms_to_seconds(raw.get("startedAt")),
        updated_at=_ms_to_seconds(raw.get("updatedAt")),
        rss_bytes=process_rss(pid, proc_root),
    )


def list_sessions(config_dir: Path, pid_domain: str | None, proc_root: Path = PROC_ROOT) -> list[Session]:
    try:
        files = sorted((config_dir / "sessions").glob("*.json"))
    except OSError:
        return []
    found = (_read_session(f, pid_domain, proc_root) for f in files)
    return [s for s in found if s is not None]


def sort_sessions(sessions: list[Session], now: float) -> list[Session]:
    """Running first; then idle sessions with the longest inactivity on top."""
    def key(session: Session) -> tuple[int, float, str]:
        if is_running(session):
            return (0, 0.0, session.name)
        if session.updated_at is None:
            return (2, 0.0, session.name)
        return (1, session.updated_at, session.name)

    return sorted(sessions, key=key)


def summarize(sessions: list[Session], now: float) -> SessionSummary:
    return SessionSummary(
        running=sum(1 for s in sessions if is_running(s)),
        idle=sum(1 for s in sessions if not is_running(s)),
        forgotten=sum(1 for s in sessions if is_forgotten(s, now)),
        long_forgotten=sum(1 for s in sessions if is_long_forgotten(s, now)),
        rss_bytes=sum(s.rss_bytes for s in sessions if s.rss_bytes is not None),
    )

import json
import os
import tempfile
import unittest
from pathlib import Path

import sessions
from sessions import (
    Session, SessionSummary, current_pid_domain, is_forgotten, is_long_forgotten, list_sessions,
    sort_sessions, summarize,
)

DOMAIN = "linux:abc:pid:[1]"
NOW = 1_800_000_000.0
HOUR = 3600


def fake_process(proc_root: Path, pid: int, start: str, comm: str = "claude", rss_kb: int | None = 1000) -> None:
    d = proc_root / str(pid)
    d.mkdir(parents=True)
    fields = ["0"] * 50
    fields[19] = start
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields))
    if rss_kb is not None:
        (d / "status").write_text(f"Name:\t{comm}\nVmRSS:\t{rss_kb} kB\n")


def write_session(config_dir: Path, pid: int, **overrides) -> Path:
    d = config_dir / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": pid,
        "procStart": "100",
        "pidDomain": DOMAIN,
        "name": "s",
        "cwd": "/w/proj",
        "kind": "interactive",
        "status": "idle",
        "startedAt": int((NOW - 9 * 24 * HOUR) * 1000),
        "updatedAt": int((NOW - HOUR) * 1000),
        "peerToken": "SECRET",
    }
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not ...}
    f = d / f"{pid}.json"
    f.write_text(json.dumps(payload))
    return f


def session(name: str = "s", status: str = "idle", idle_hours: float | None = 1, rss: int | None = None) -> Session:
    return Session(
        pid=1, name=name, project="p", kind="interactive", status=status,
        started_at=NOW - 10 * 24 * HOUR,
        updated_at=None if idle_hours is None else NOW - idle_hours * HOUR,
        rss_bytes=rss,
    )


class SessionsFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.cfg = base / "cfg"
        self.cfg.mkdir()
        self.proc = base / "proc"
        self.proc.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def listed(self, domain: str | None = DOMAIN) -> list[Session]:
        return list_sessions(self.cfg, domain, self.proc)


class ListSessionsTests(SessionsFixture):
    def test_lists_live_session_with_fields(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10)

        self.assertEqual(self.listed(), [Session(
            pid=10, name="s", project="proj", kind="interactive", status="idle",
            started_at=NOW - 9 * 24 * HOUR, updated_at=NOW - HOUR, rss_bytes=1000 * 1024,
        )])

    def test_reused_pid_is_excluded(self):
        fake_process(self.proc, 10, "999")
        write_session(self.cfg, 10)

        self.assertEqual(self.listed(), [])

    def test_other_machine_is_excluded(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, pidDomain="linux:other:pid:[1]")

        self.assertEqual(self.listed(), [])

    def test_missing_pid_domain_is_accepted(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, pidDomain=...)

        self.assertEqual(len(self.listed()), 1)

    def test_none_domain_skips_domain_check(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, pidDomain="linux:whatever:pid:[9]")

        self.assertEqual(len(self.listed(domain=None)), 1)

    def test_dead_process_is_excluded(self):
        write_session(self.cfg, 10)

        self.assertEqual(self.listed(), [])

    def test_missing_status_file_gives_none_rss(self):
        fake_process(self.proc, 10, "100", rss_kb=None)
        write_session(self.cfg, 10)

        self.assertIsNone(self.listed()[0].rss_bytes)

    def test_comm_with_spaces_and_parens(self):
        fake_process(self.proc, 10, "100", comm="my (odd) name")
        write_session(self.cfg, 10)

        self.assertEqual(len(self.listed()), 1)

    def test_corrupt_files_are_skipped(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10)
        d = self.cfg / "sessions"
        (d / "20.json").write_text("{bad")
        (d / "21.json").write_bytes(b"\xff\xfe")
        (d / "22.json").write_text("[1,2]")
        (d / "23.json").write_text(json.dumps({"pid": "x", "procStart": "100"}))
        (d / "24.json").write_text("{}")

        self.assertEqual([s.pid for s in self.listed()], [10])

    def test_deeply_nested_file_does_not_hide_other_sessions(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10)
        (self.cfg / "sessions" / "30.json").write_text("[" * 100000)

        self.assertEqual([s.pid for s in self.listed()], [10])

    def test_control_characters_are_stripped(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="a\x1b[2J\nb\x7f", cwd="/w/pr\x1boj")

        listed = self.listed()[0]
        self.assertEqual(listed.name, "a[2Jb")
        self.assertEqual(listed.project, "proj")

    def test_invalid_utf8_comm_keeps_session(self):
        fake_process(self.proc, 10, "100")
        stat = self.proc / "10" / "stat"
        stat.write_bytes(stat.read_bytes().replace(b"(claude)", b"(cl\xffaude)"))
        write_session(self.cfg, 10)

        self.assertEqual(len(self.listed()), 1)

    def test_ignores_non_json_files(self):
        fake_process(self.proc, 10, "100")
        f = write_session(self.cfg, 10)
        f.rename(f.with_name("10.c3ff.key"))

        self.assertEqual(self.listed(), [])

    def test_missing_sessions_dir_returns_empty(self):
        self.assertEqual(self.listed(), [])

    def test_never_exposes_full_cwd(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, cwd="/secret/path/proj")

        self.assertNotIn("/secret", repr(self.listed()))


def write_transcript(config_dir: Path, session_id: str, lines: list[str], folder: str = "-w-proj") -> Path:
    d = config_dir / "projects" / folder
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{session_id}.jsonl"
    f.write_text("\n".join(lines) + "\n")
    return f


def ai_title(title: str, session_id: str = "abc") -> str:
    return json.dumps({"type": "ai-title", "aiTitle": title, "sessionId": session_id})


class SessionTitleTests(SessionsFixture):
    def test_derived_name_uses_latest_ai_title(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="realwired-13", nameSource="derived", sessionId="abc")
        write_transcript(self.cfg, "abc", [ai_title("Old title"), '{"type":"user"}', ai_title("Painel de fila de reviews de PRs")])

        self.assertEqual(self.listed()[0].name, "Painel de fila de reviews de PRs")

    def test_user_name_wins_over_ai_title(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="OP-2040", nameSource="user", sessionId="abc")
        write_transcript(self.cfg, "abc", [ai_title("Something else")])

        self.assertEqual(self.listed()[0].name, "OP-2040")

    def test_auto_name_wins_over_ai_title(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="Painel de consumo", nameSource="auto", sessionId="abc")
        write_transcript(self.cfg, "abc", [ai_title("Something else")])

        self.assertEqual(self.listed()[0].name, "Painel de consumo")

    def test_derived_name_without_transcript_is_kept(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="hubrasil-f2", nameSource="derived", sessionId="abc")

        self.assertEqual(self.listed()[0].name, "hubrasil-f2")

    def test_title_found_across_read_chunks(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="x-1", nameSource="derived", sessionId="abc")
        filler = [json.dumps({"type": "user", "text": "y" * 1000})] * 300
        write_transcript(self.cfg, "abc", [ai_title("Early title")] + filler)

        self.assertEqual(self.listed()[0].name, "Early title")

    def test_corrupt_title_lines_are_ignored(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="x-1", nameSource="derived", sessionId="abc")
        write_transcript(self.cfg, "abc", [ai_title("Good"), '{"type":"ai-title", broken', '{"type":"ai-title","aiTitle":42}'])

        self.assertEqual(self.listed()[0].name, "Good")

    def test_title_control_characters_are_stripped(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="x-1", nameSource="derived", sessionId="abc")
        write_transcript(self.cfg, "abc", [ai_title("Bad\x1b[2Jtitle")])

        self.assertEqual(self.listed()[0].name, "Bad[2Jtitle")

    def test_session_id_with_path_characters_is_ignored(self):
        fake_process(self.proc, 10, "100")
        write_session(self.cfg, 10, name="x-1", nameSource="derived", sessionId="../../etc")

        self.assertEqual(self.listed()[0].name, "x-1")


class PidDomainTests(unittest.TestCase):
    def test_current_pid_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            machine_id = base / "machine-id"
            machine_id.write_text("abc\n")
            ns = base / "proc" / "self" / "ns"
            ns.mkdir(parents=True)
            os.symlink("pid:[1]", ns / "pid")

            self.assertEqual(current_pid_domain(base / "proc", machine_id), "linux:abc:pid:[1]")

    def test_current_pid_domain_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            self.assertIsNone(current_pid_domain(base / "proc", base / "machine-id"))


class ClassificationTests(unittest.TestCase):
    def test_forgotten_thresholds(self):
        self.assertFalse(is_forgotten(session(idle_hours=23), NOW))
        self.assertTrue(is_forgotten(session(idle_hours=25), NOW))
        self.assertFalse(is_long_forgotten(session(idle_hours=25), NOW))
        self.assertTrue(is_long_forgotten(session(idle_hours=73), NOW))
        self.assertFalse(is_forgotten(session(status="busy", idle_hours=100), NOW))
        self.assertFalse(is_forgotten(session(idle_hours=None), NOW))

    def test_sort_running_first_then_longest_idle(self):
        ordered = sort_sessions([
            session("x", idle_hours=1),
            session("z", idle_hours=None),
            session("b", status="busy"),
            session("y", idle_hours=5 * 24),
        ], NOW)

        self.assertEqual([s.name for s in ordered], ["b", "y", "x", "z"])

    def test_summarize(self):
        summary = summarize([
            session(status="busy", rss=1),
            session(idle_hours=1, rss=2),
            session(idle_hours=25, rss=None),
            session(idle_hours=80, rss=4),
        ], NOW)

        self.assertEqual(summary, SessionSummary(running=1, idle=3, forgotten=2, long_forgotten=1, rss_bytes=7))

    def test_constants(self):
        self.assertEqual(sessions.FORGOTTEN_AFTER, 24 * HOUR)
        self.assertEqual(sessions.LONG_FORGOTTEN_AFTER, 72 * HOUR)


if __name__ == "__main__":
    unittest.main()

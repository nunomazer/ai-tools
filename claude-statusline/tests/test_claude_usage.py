import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import claude_usage
import i18n
import quota
from claude_usage import (
    ACCOUNTS_ENV, Account, AccountStatus, collect, discover_accounts, fmt_age, fmt_bytes, fmt_session_summary,
    label_for, render_session_block, truncate,
    plan_label, render_row, render_table, render_window, resolve_accounts_dir, sort_by_weekly_reset,
)
from quota import Credentials, QuotaResult
from sessions import Session, SessionSummary
from termfmt import ANSI_RE, EMPTY, FILL, RED, YELLOW, visible_len

NOW = 1_800_000_000.0


def setUpModule() -> None:
    i18n.set_active_lang("pt-BR")


def tearDownModule() -> None:
    i18n.set_active_lang(None)


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def status(label: str, data: dict | None = None, source: str = "cache", fetched_at: float | None = NOW,
           token_expired: bool = False, plan: str | None = "team",
           sessions: list[Session] | None = None) -> AccountStatus:
    return AccountStatus(
        Account(label, Path(f"/acc/claude-{label}-account")),
        Credentials("t", NOW + 3600, plan),
        QuotaResult(data, fetched_at if data is not None else None, source, token_expired),
        sessions,
    )


def live_session(name: str = "s", status: str = "idle", idle_hours: float = 1, started_hours: float = 10,
                 project: str = "proj", kind: str = "interactive", rss: int | None = 100 * 1024**2) -> Session:
    return Session(
        pid=1, name=name, project=project, kind=kind, status=status,
        started_at=NOW - started_hours * 3600, updated_at=NOW - idle_hours * 3600, rss_bytes=rss,
    )


def windows(five_util: float = 10, five_reset: float | None = NOW + 3600,
            week_util: float = 20, week_reset: float | None = NOW + 86400) -> dict:
    return {
        "five_hour": {"utilization": five_util, "resets_at": iso(five_reset) if five_reset else None},
        "seven_day": {"utilization": week_util, "resets_at": iso(week_reset) if week_reset else None},
    }


def make_account_dir(base: Path, name: str, credentials_name: str | None = ".credentials.json") -> Path:
    d = base / name
    d.mkdir()
    if credentials_name:
        (d / credentials_name).write_text("{}")
    return d


class LabelTests(unittest.TestCase):
    def test_label_for(self):
        self.assertEqual(label_for("claude-personal-account"), "personal")
        self.assertEqual(label_for("claude-work-account-cto"), "work-account-cto")
        self.assertEqual(label_for("foo"), "foo")


class ResolveTests(unittest.TestCase):
    def test_resolve_prefers_cli(self):
        self.assertEqual(resolve_accounts_dir("/a", {ACCOUNTS_ENV: "/b"}), Path("/a"))

    def test_resolve_env(self):
        self.assertEqual(resolve_accounts_dir(None, {ACCOUNTS_ENV: "/b"}), Path("/b"))

    def test_resolve_none(self):
        self.assertIsNone(resolve_accounts_dir(None, {}))

    def test_resolve_expands_user(self):
        self.assertEqual(resolve_accounts_dir("~/x", {}), Path.home() / "x")


class DiscoverTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_discover_only_dirs_with_credentials(self):
        a = make_account_dir(self.base, "claude-a-account")
        make_account_dir(self.base, "claude-b-account", credentials_name=None)
        make_account_dir(self.base, "claude-c-account", credentials_name=".credentials (2).json")
        (self.base / "arquivo.txt").write_text("x")

        self.assertEqual(discover_accounts(self.base), [Account("a", a)])

    def test_discover_skips_unreadable_subfolder(self):
        a = make_account_dir(self.base, "claude-a-account")
        locked = make_account_dir(self.base, "claude-locked-account")
        locked.chmod(0)
        try:
            self.assertEqual(discover_accounts(self.base), [Account("a", a)])
        finally:
            locked.chmod(0o755)

    def test_discover_sorted_by_label(self):
        make_account_dir(self.base, "claude-zeta-account")
        make_account_dir(self.base, "claude-alpha-account")

        self.assertEqual([a.label for a in discover_accounts(self.base)], ["alpha", "zeta"])


class CollectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.accounts = [Account("a", Path("/acc/a")), Account("b", Path("/acc/b")), Account("c", Path("/acc/c"))]

    def test_collect_isolates_failures(self):
        ok = QuotaResult({"seven_day": None}, 1.0, "cache", False)

        def fake_get_quota(config_dir: Path, now: float) -> QuotaResult:
            if config_dir.name == "b":
                raise RuntimeError("boom")
            return ok

        statuses = collect(self.accounts, now=10.0, get_quota=fake_get_quota)

        self.assertEqual(statuses[0].result, ok)
        self.assertEqual(statuses[1].result.source, "none")
        self.assertIsNone(statuses[1].result.data)
        self.assertEqual(statuses[2].result, ok)

    def test_collect_preserves_order(self):
        def fake_get_quota(config_dir: Path, now: float) -> QuotaResult:
            return QuotaResult({"label": config_dir.name}, now, "cache", False)

        statuses = collect(self.accounts, now=10.0, get_quota=fake_get_quota)

        self.assertEqual([s.account.label for s in statuses], ["a", "b", "c"])
        self.assertEqual([s.result.data["label"] for s in statuses], ["a", "b", "c"])

    def test_collect_reads_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "claude-x-account"
            d.mkdir()
            (d / ".credentials.json").write_text('{"claudeAiOauth": {"subscriptionType": "max"}}')

            statuses = collect(
                [Account("x", d)], now=1.0,
                get_quota=lambda config_dir, now: QuotaResult(None, None, "none", False),
            )

        self.assertEqual(statuses[0].credentials.subscription_type, "max")

    def test_collect_survives_invalid_utf8_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "claude-bad-account"
            bad.mkdir()
            (bad / ".credentials.json").write_bytes(b"\xff\xfe")

            statuses = collect(
                [Account("bad", bad)], now=1.0,
                get_quota=lambda config_dir, now: QuotaResult(None, None, "none", False),
            )

        self.assertIsNone(statuses[0].credentials)
        self.assertEqual(statuses[0].result.source, "none")

    def test_collect_empty(self):
        self.assertEqual(collect([], now=1.0), [])


class FormatTests(unittest.TestCase):
    def test_fmt_age(self):
        self.assertEqual(fmt_age(0), "agora")
        self.assertEqual(fmt_age(59), "agora")
        self.assertEqual(fmt_age(60), "há 1min")
        self.assertEqual(fmt_age(3599), "há 59min")
        self.assertEqual(fmt_age(3600), "há 1h")
        self.assertEqual(fmt_age(86400), "há 1d")

    def test_plan_label(self):
        self.assertEqual(plan_label("enterprise"), "ent")
        self.assertEqual(plan_label(None), "—")
        self.assertEqual(plan_label("team"), "team")


class WindowTests(unittest.TestCase):
    def test_window_already_reset_shows_reiniciou(self):
        out = strip_ansi(render_window({"utilization": 90, "resets_at": iso(NOW - 60)}, NOW, weekly=True))

        self.assertIn("reiniciou", out)
        self.assertNotIn("%", out)

    def test_window_null_resets_at_shows_dash(self):
        out = strip_ansi(render_window({"utilization": 0, "resets_at": None}, NOW, weekly=False))

        self.assertIn("0%", out)
        self.assertIn("—", out)

    def test_window_null_utilization_is_zero(self):
        out = strip_ansi(render_window({"utilization": None, "resets_at": iso(NOW + 60)}, NOW, weekly=False))

        self.assertIn("0%", out)

    def test_window_none_is_empty(self):
        self.assertEqual(render_window(None, NOW, weekly=True), "")

    def test_weekly_window_shows_weekday(self):
        out = strip_ansi(render_window({"utilization": 73, "resets_at": iso(NOW + 86400)}, NOW, weekly=True))

        self.assertRegex(out, r"73% (seg|ter|qua|qui|sex|sáb|dom) \d{2}:\d{2}")


class RowTests(unittest.TestCase):
    def test_row_no_data(self):
        self.assertIn("sem dados", strip_ansi(render_row(status("a", None, source="none"), NOW, False)))

    def test_row_no_windows(self):
        row = render_row(status("a", {"five_hour": None, "seven_day": None}), NOW, False)

        self.assertIn("sem limite de janela", strip_ansi(row))

    def test_row_token_expired(self):
        row = render_row(status("a", windows(), source="stale", fetched_at=NOW - 7200, token_expired=True), NOW, False)

        self.assertIn("há 2h · token vencido", strip_ansi(row))

    def test_row_fetch_failed(self):
        row = render_row(status("a", windows(), source="stale", fetched_at=NOW - 120), NOW, False)

        self.assertIn("falha na consulta", strip_ansi(row))

    def test_row_current_marker(self):
        self.assertTrue(strip_ansi(render_row(status("a", windows()), NOW, True)).startswith("▶ "))
        self.assertTrue(strip_ansi(render_row(status("a", windows()), NOW, False)).startswith("  a"))


class TableTests(unittest.TestCase):
    def test_table_columns_aligned(self):
        table = render_table(
            [status("a", windows()), status("much-longer-label", windows())], NOW, None, None,
        )
        rows = [strip_ansi(line) for line in table.splitlines() if FILL in line or EMPTY in line]

        self.assertEqual(len(rows), 2)
        offsets = {min(i for i, ch in enumerate(r) if ch in (FILL, EMPTY)) for r in rows}
        self.assertEqual(len(offsets), 1)

    def test_table_marks_current_dir(self):
        table = strip_ansi(render_table(
            [status("a", windows()), status("b", windows())], NOW, Path("/acc/claude-b-account"), 30,
        ))

        self.assertIn("▶ b", table)
        self.assertIn("↻ 30s", table)

    def test_sort_by_weekly_reset(self):
        statuses = [
            status("e", None, source="none"),
            status("d", windows(week_reset=NOW - 60)),
            status("b", {"five_hour": None, "seven_day": None}),
            status("a", windows(week_reset=NOW + 3 * 86400)),
            status("c", windows(week_reset=NOW + 86400)),
        ]

        self.assertEqual([s.account.label for s in sort_by_weekly_reset(statuses, NOW)], ["c", "a", "b", "d", "e"])


class SessionSummaryTests(unittest.TestCase):
    def test_session_summary_none_is_dash(self):
        self.assertEqual(fmt_session_summary(None), "—")

    def test_session_summary_empty_is_dash(self):
        self.assertEqual(fmt_session_summary(SessionSummary(0, 0, 0, 0, 0)), "—")

    def test_session_summary_full(self):
        out = fmt_session_summary(SessionSummary(1, 8, 5, 0, 0))

        self.assertEqual(strip_ansi(out), "1 rodando · 8 paradas (5 esquecidas)")

    def test_session_summary_singular(self):
        self.assertEqual(strip_ansi(fmt_session_summary(SessionSummary(0, 1, 1, 0, 0))), "1 parada (1 esquecida)")

    def test_session_summary_running_only(self):
        self.assertEqual(strip_ansi(fmt_session_summary(SessionSummary(2, 0, 0, 0, 0))), "2 rodando")

    def test_session_summary_long_forgotten_is_red(self):
        self.assertIn(RED, fmt_session_summary(SessionSummary(0, 2, 2, 1, 0)))

    def test_session_summary_forgotten_is_yellow(self):
        out = fmt_session_summary(SessionSummary(0, 2, 2, 0, 0))

        self.assertIn(YELLOW, out)
        self.assertNotIn(RED, out)


class CollectSessionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.accounts = [Account("a", Path("/acc/a"))]
        self.quota_result = QuotaResult({"seven_day": None}, 1.0, "cache", False)

    def fake_get_quota(self, config_dir: Path, now: float) -> QuotaResult:
        return self.quota_result

    def test_collect_loads_sessions(self):
        found = [live_session()]

        statuses = collect(self.accounts, now=NOW, get_quota=self.fake_get_quota, load_sessions=lambda d: found)

        self.assertEqual(statuses[0].sessions, found)

    def test_collect_without_loader_has_no_sessions(self):
        statuses = collect(self.accounts, now=NOW, get_quota=self.fake_get_quota)

        self.assertIsNone(statuses[0].sessions)

    def test_collect_session_failure_gives_none(self):
        def failing(config_dir: Path) -> list[Session]:
            raise OSError("boom")

        statuses = collect(self.accounts, now=NOW, get_quota=self.fake_get_quota, load_sessions=failing)

        self.assertIsNone(statuses[0].sessions)
        self.assertEqual(statuses[0].result, self.quota_result)


class SessionsColumnTests(unittest.TestCase):
    def test_table_has_sessions_column_aligned(self):
        table = render_table([
            status("a", windows(), sessions=[live_session(idle_hours=30)] * 8 + [live_session(status="busy")]),
            status("much-longer-label", windows(), sessions=[]),
        ], NOW, None, None)
        lines = [strip_ansi(line) for line in table.splitlines()]

        self.assertIn("SESSÕES", lines[1])
        rows = [line for line in lines if FILL in line or EMPTY in line]
        self.assertEqual(len({r.index("agora") for r in rows}), 1)
        self.assertIn("1 rodando · 8 paradas (8 esquecidas)", rows[0])


class SessionBlockTests(unittest.TestCase):
    def test_fmt_bytes(self):
        self.assertEqual(fmt_bytes(None), "—")
        self.assertEqual(fmt_bytes(380 * 1024**2), "380 MB")
        self.assertEqual(fmt_bytes(int(1.6 * 1024**3)), "1,6 GB")

    def test_truncate(self):
        self.assertEqual(truncate("abcdef", 4), "abc…")
        self.assertEqual(truncate("abc", 4), "abc")

    def test_session_block_empty(self):
        self.assertEqual(render_session_block(status("x", windows(), sessions=[]), NOW), [])
        self.assertEqual(render_session_block(status("x", windows(), sessions=None), NOW), [])

    def test_session_block_header(self):
        block = render_session_block(status("x", windows(), sessions=[
            live_session(rss=100 * 1024**2), live_session(rss=200 * 1024**2),
        ]), NOW)

        self.assertEqual(strip_ansi(block[0]), "x · 2 sessões · 300 MB")

    def test_session_block_header_unknown_memory(self):
        block = render_session_block(status("x", windows(), sessions=[live_session(rss=None)]), NOW)

        self.assertEqual(strip_ansi(block[0]), "x · 1 sessão · —")

    def test_session_block_running_reads_as_running_for(self):
        block = render_session_block(status("x", windows(), sessions=[
            live_session(status="busy", idle_hours=26),
        ]), NOW)

        self.assertRegex(strip_ansi(block[1]), r"^  rodando\s+há 1d\s+interativa")

    def test_session_block_singular_header(self):
        block = render_session_block(status("x", windows(), sessions=[live_session()]), NOW)

        self.assertIn("· 1 sessão ·", strip_ansi(block[0]))

    def test_session_block_row_fields(self):
        block = render_session_block(status("x", windows(), sessions=[live_session(
            name="checkout-3d", project="checkout", idle_hours=4 * 24, started_hours=9 * 24,
            rss=380 * 1024**2,
        )]), NOW)
        row = strip_ansi(block[1])

        expected = ["parada", "há 4d", "interativa", "checkout-3d", "checkout", "aberta há 9d", "380 MB"]
        positions = [row.index(part, row.index(expected[i - 1]) + len(expected[i - 1]) if i else 0)
                     for i, part in enumerate(expected)]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(row.startswith("  "))

    def test_session_block_long_forgotten_red(self):
        block = render_session_block(status("x", windows(), sessions=[live_session(idle_hours=4 * 24)]), NOW)

        self.assertIn(RED, block[1])

    def test_session_block_forgotten_yellow(self):
        block = render_session_block(status("x", windows(), sessions=[live_session(idle_hours=30)]), NOW)

        self.assertIn(YELLOW, block[1])

    def test_session_block_running_first(self):
        block = render_session_block(status("x", windows(), sessions=[
            live_session(name="idle-one", idle_hours=50), live_session(name="busy-one", status="busy"),
        ]), NOW)

        self.assertIn("busy-one", block[1])
        self.assertIn("rodando", strip_ansi(block[1]))
        self.assertIn("idle-one", block[2])

    def test_session_block_bg_kind(self):
        block = render_session_block(status("x", windows(), sessions=[live_session(kind="bg")]), NOW)

        self.assertIn(" bg ", strip_ansi(block[1]))

    def test_table_without_flag_has_no_block(self):
        table = render_table([status("a", windows(), sessions=[live_session()])], NOW, None, None)

        self.assertNotIn("sessão ·", strip_ansi(table))

    def test_table_with_flag_has_blocks_in_table_order(self):
        table = strip_ansi(render_table([
            status("zeta", windows(), sessions=[live_session()]),
            status("alpha", windows(), sessions=[]),
            status("beta", windows(), sessions=[live_session(), live_session()]),
        ], NOW, None, None, show_sessions=True))

        self.assertLess(table.index("zeta · 1 sessão"), table.index("beta · 2 sessões"))
        self.assertNotIn("alpha ·", table)

    def test_block_never_prints_full_cwd(self):
        block = render_session_block(status("x", windows(), sessions=[live_session(project="proj")]), NOW)

        self.assertNotIn("/", strip_ansi("\n".join(block)).replace("/acc", ""))


def bar_cells(line: str) -> int:
    return sum(1 for ch in strip_ansi(line) if ch in (FILL, EMPTY))


def fit_statuses() -> list[AccountStatus]:
    many = [live_session(name=f"s{i}", idle_hours=30 + i) for i in range(9)] + [live_session(status="busy")]
    return [
        status("alpha", windows(), sessions=many),
        status("beta", windows(), sessions=[live_session(name=f"b{i}", idle_hours=2 + i) for i in range(5)]),
    ]


def max_width(table: str) -> int:
    return max(visible_len(line) for line in table.splitlines())


class FitToTerminalTests(unittest.TestCase):
    def test_full_layout_when_wide(self):
        table = render_table(fit_statuses(), NOW, None, None, size=(300, 50))
        rows = [line for line in table.splitlines() if FILL in line or EMPTY in line]

        self.assertEqual({bar_cells(r) for r in rows}, {20})
        self.assertIn("esquecidas", strip_ansi(table))

    def test_shrinks_bars_before_compacting_summary(self):
        full = max_width(render_table(fit_statuses(), NOW, None, None))
        table = render_table(fit_statuses(), NOW, None, None, size=(full - 5, 50))
        rows = [line for line in table.splitlines() if FILL in line or EMPTY in line]

        self.assertEqual({bar_cells(r) for r in rows}, {10})
        self.assertIn("esquecidas", strip_ansi(table))
        self.assertLessEqual(max_width(table), full - 5)

    def test_compacts_summary_when_still_too_wide(self):
        full = max_width(render_table(fit_statuses(), NOW, None, None))
        table = render_table(fit_statuses(), NOW, None, None, size=(full - 25, 50))

        self.assertIn("1▶ 9‖ (9!)", strip_ansi(table))
        self.assertLessEqual(max_width(table), full - 25)

    def test_tiny_terminal_uses_most_compact_layout(self):
        table = strip_ansi(render_table(fit_statuses(), NOW, None, None, size=(40, 50)))

        self.assertIn("1▶ 9‖ (9!)", table)

    def test_height_caps_session_blocks(self):
        table = render_table(fit_statuses(), NOW, None, None, show_sessions=True, size=(300, 16), fit_height=True)
        lines = strip_ansi(table).splitlines()

        self.assertLessEqual(len(lines), 15)
        self.assertIn("alpha · 10 sessões", "\n".join(lines))
        self.assertIn("beta · 5 sessões", "\n".join(lines))
        self.assertTrue(any(line.strip().startswith("… +") for line in lines))
        self.assertTrue(any("rodando" in line for line in lines))

    def test_height_never_hides_a_single_row(self):
        statuses = [status("a", windows(), sessions=[live_session(name=n) for n in ("x", "y", "z")])]
        for lines in range(4, 12):
            table = strip_ansi(render_table(statuses, NOW, None, None, show_sessions=True,
                                            size=(300, lines), fit_height=True))

            self.assertNotIn("… +1 sessão", table)

    def test_height_uses_leftover_lines_across_blocks(self):
        statuses = [
            status(name, windows(), sessions=[live_session(name=f"{name}{i}") for i in range(3)])
            for name in ("a", "b", "c", "d", "e")
        ]
        limit = 9 + 15 + 2
        table = strip_ansi(render_table(statuses, NOW, None, None, show_sessions=True,
                                        size=(300, limit), fit_height=True))
        lines = table.splitlines()

        self.assertLessEqual(len(lines), limit - 1)
        self.assertIn("a0", table)
        self.assertIn("b0", table)

    def test_height_untouched_when_it_fits(self):
        table = render_table(fit_statuses(), NOW, None, None, show_sessions=True, size=(300, 100), fit_height=True)

        self.assertNotIn("… +", strip_ansi(table))
        self.assertIn("s0", strip_ansi(table))

    def test_height_ignored_without_fit_height(self):
        table = render_table(fit_statuses(), NOW, None, None, show_sessions=True, size=(300, 10))

        self.assertNotIn("… +", strip_ansi(table))


LONG_NAME = "Painel de consumo de tokens por conta"


class SessionNameWidthTests(unittest.TestCase):
    def session_rows(self, table: str) -> list[str]:
        return [line for line in strip_ansi(table).splitlines() if line.startswith("  parada") or line.startswith("  rodando")]

    def test_full_name_when_terminal_is_wide(self):
        table = render_table([status("a", windows(), sessions=[live_session(name=LONG_NAME)])],
                             NOW, None, None, show_sessions=True, size=(200, 100))

        self.assertIn(LONG_NAME, strip_ansi(table))

    def test_full_name_without_terminal_size(self):
        table = render_table([status("a", windows(), sessions=[live_session(name=LONG_NAME)])],
                             NOW, None, None, show_sessions=True)

        self.assertIn(LONG_NAME, strip_ansi(table))

    def test_name_cut_to_fit_narrow_terminal(self):
        table = render_table([status("a", windows(), sessions=[live_session(name=LONG_NAME)])],
                             NOW, None, None, show_sessions=True, size=(110, 100))
        rows = self.session_rows(table)

        self.assertNotIn(LONG_NAME, rows[0])
        self.assertIn("Painel de consumo", rows[0])
        self.assertLessEqual(visible_len(rows[0]), 110)

    def test_names_aligned_across_blocks(self):
        table = render_table([
            status("a", windows(), sessions=[live_session(name=LONG_NAME, project="alpha")]),
            status("b", windows(), sessions=[live_session(name="short", project="beta")]),
        ], NOW, None, None, show_sessions=True, size=(200, 100))
        rows = self.session_rows(table)

        self.assertEqual(rows[0].index("alpha"), rows[1].index("beta"))


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name) / "accounts"
        self.base.mkdir()
        self.cache_root = Path(self._tmp.name) / "cache"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_main(self, argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=True), \
                mock.patch.object(quota, "CACHE_ROOT", self.cache_root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = claude_usage.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_main_unconfigured_exits_2(self):
        code, _, err = self.run_main([])

        self.assertEqual(code, 2)
        self.assertIn(ACCOUNTS_ENV, err)

    def test_main_missing_dir_exits_2(self):
        code, _, _ = self.run_main(["--accounts-dir", str(self.base / "nope")])

        self.assertEqual(code, 2)

    def test_main_no_accounts_exits_1(self):
        code, _, _ = self.run_main(["--accounts-dir", str(self.base)])

        self.assertEqual(code, 1)

    def test_watch_survives_failed_refresh(self):
        make_account_dir(self.base, "claude-x-account")
        builds = mock.Mock(side_effect=["TABLE-1", OSError("insync"), "TABLE-3"])
        with mock.patch.object(claude_usage, "_build_table", builds), \
                mock.patch.object(claude_usage.time, "sleep", side_effect=[None, None, KeyboardInterrupt]):
            code, out, _ = self.run_main(["--watch", "5", "--accounts-dir", str(self.base)])

        self.assertEqual(code, 0)
        self.assertEqual(out.count("TABLE-1"), 2)
        self.assertIn("TABLE-3", out)

    def test_main_sessions_flag(self):
        d = self.base / "claude-x-account"
        d.mkdir()
        (d / ".credentials.json").write_text("{}")
        cache = quota.cache_dir_for(d, self.cache_root) / "quota.json"
        cache.write_text(json.dumps(windows(week_reset=time.time() + 86400)))
        fake_proc = Path(self._tmp.name) / "proc"
        fake_proc.mkdir()
        with mock.patch.object(claude_usage.sessions, "PROC_ROOT", fake_proc), \
                mock.patch.object(claude_usage.sessions, "list_sessions", return_value=[live_session()]):
            code, out, _ = self.run_main(["--sessions"], env={ACCOUNTS_ENV: str(self.base)})

        self.assertEqual(code, 0)
        self.assertIn("x · 1 sessão", strip_ansi(out))

    def test_main_fits_terminal_width(self):
        d = self.base / "claude-x-account"
        d.mkdir()
        (d / ".credentials.json").write_text("{}")
        cache = quota.cache_dir_for(d, self.cache_root) / "quota.json"
        cache.write_text(json.dumps(windows(week_reset=time.time() + 86400)))
        with mock.patch.object(claude_usage.shutil, "get_terminal_size", return_value=os.terminal_size((75, 40))):
            code, out, _ = self.run_main([], env={ACCOUNTS_ENV: str(self.base)})

        self.assertEqual(code, 0)
        rows = [line for line in out.splitlines() if FILL in line or EMPTY in line]
        self.assertEqual({bar_cells(r) for r in rows}, {10})

    def test_main_never_prints_token(self):
        d = self.base / "claude-x-account"
        d.mkdir()
        creds = {"claudeAiOauth": {"accessToken": "SECRET123", "expiresAt": int((time.time() + 3600) * 1000),
                                   "subscriptionType": "max"}}
        (d / ".credentials.json").write_text(json.dumps(creds))
        cache = quota.cache_dir_for(d, self.cache_root) / "quota.json"
        cache.write_text(json.dumps(windows(week_reset=time.time() + 86400)))

        code, out, _ = self.run_main([], env={ACCOUNTS_ENV: str(self.base)})

        self.assertEqual(code, 0)
        self.assertIn("x", strip_ansi(out))
        self.assertNotIn("SECRET123", out)


class EnglishOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n.set_active_lang("en")

    def tearDown(self) -> None:
        i18n.set_active_lang("pt-BR")

    def test_en_headers(self):
        header = strip_ansi(render_table([status("a", windows(), sessions=[])], NOW, None, None).splitlines()[1])

        for word in ("ACCOUNT", "PLAN", "5H", "WEEK", "SESSIONS", "DATA"):
            self.assertIn(word, header)

    def test_en_age(self):
        self.assertEqual(fmt_age(7200), "2h ago")
        self.assertEqual(fmt_age(0), "now")

    def test_en_summary(self):
        self.assertEqual(strip_ansi(fmt_session_summary(SessionSummary(1, 8, 5, 0, 0))), "1 running · 8 idle (5 forgotten)")

    def test_en_session_row(self):
        block = render_session_block(status("x", windows(), sessions=[
            live_session(idle_hours=4 * 24, started_hours=9 * 24),
        ]), NOW)
        row = strip_ansi(block[1])
        parts = ["idle", "for 4d", "interactive", "opened 9d ago"]

        self.assertEqual([row.index(p) for p in parts], sorted(row.index(p) for p in parts))
        self.assertEqual(strip_ansi(block[0]), "x · 1 session · 100 MB")

    def test_en_block_alignment(self):
        block = render_session_block(status("x", windows(), sessions=[
            live_session(name="first", idle_hours=59 / 60, started_hours=59 / 60),
            live_session(name="second", status="busy", idle_hours=0, started_hours=48),
        ]), NOW)
        rows = [strip_ansi(line) for line in block[1:]]

        self.assertEqual(rows[0].index("second") if "second" in rows[0] else rows[1].index("second"),
                         rows[1].index("first") if "first" in rows[1] else rows[0].index("first"))
        self.assertEqual(len({visible_len(r.split("MB")[0]) for r in rows}), 1)

    def test_en_running_reads_as_duration(self):
        block = render_session_block(status("x", windows(), sessions=[
            live_session(status="busy", idle_hours=2 / 60),
        ]), NOW)

        self.assertRegex(strip_ansi(block[1]), r"^  running\s+for 2min\s")

    def test_pt_duration_unchanged(self):
        i18n.set_active_lang("pt-BR")
        block = render_session_block(status("x", windows(), sessions=[live_session(idle_hours=4 * 24)]), NOW)

        self.assertRegex(strip_ansi(block[1]), r"^  parada\s+há 4d\s")

    def test_en_errors(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"AI_TOOLS_CONFIG": "/nonexistent"}, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = claude_usage.main([])

        self.assertEqual(code, 2)
        self.assertIn("Set CLAUDE_USAGE_ACCOUNTS_DIR", err.getvalue())


if __name__ == "__main__":
    unittest.main()

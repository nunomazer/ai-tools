import unittest
from datetime import datetime, timedelta

import i18n
from termfmt import expires_at, GREEN, RED, RESET, YELLOW, bar, color_for, local_clock, pad, truncate, visible_len


class TermfmtTests(unittest.TestCase):
    def test_color_bands(self):
        self.assertEqual(color_for(49.9), GREEN)
        self.assertEqual(color_for(50), YELLOW)
        self.assertEqual(color_for(79.9), YELLOW)
        self.assertEqual(color_for(80), RED)

    def test_bar_clamps(self):
        self.assertEqual(visible_len(bar(150, 10)), 10)
        self.assertEqual(visible_len(bar(-5, 10)), 10)

    def test_visible_len_ignores_ansi(self):
        self.assertEqual(visible_len(f"{RED}abc{RESET}"), 3)

    def test_visible_len_counts_wide_and_combining(self):
        self.assertEqual(visible_len("日本"), 4)
        self.assertEqual(visible_len("🚀x"), 3)
        self.assertEqual(visible_len("a\u0301"), 1)
        self.assertEqual(visible_len("ação"), 4)

    def test_truncate_by_display_width(self):
        out = truncate("日本語テキスト", 6)

        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(visible_len(out), 6)
        self.assertEqual(truncate("abcdef", 4), "abc…")
        self.assertEqual(truncate("日本", 4), "日本")

    def test_pad_uses_visible_width(self):
        self.assertEqual(visible_len(pad(f"{RED}ab{RESET}", 6)), 6)

    def test_pad_never_truncates(self):
        self.assertEqual(pad("abcdef", 3), "abcdef")

    def test_local_clock_invalid(self):
        self.assertEqual(local_clock(""), "—")
        self.assertEqual(local_clock("lixo"), "—")

    def test_expires_at_follows_language(self):
        day = datetime(2099, 1, 1, 12, 0).astimezone()
        while day.weekday() != 4:
            day += timedelta(days=1)
        try:
            i18n.set_active_lang("pt-BR")
            self.assertTrue(expires_at(day.isoformat()).startswith("sex "))
            i18n.set_active_lang("en")
            self.assertTrue(expires_at(day.isoformat()).startswith("fri "))
        finally:
            i18n.set_active_lang(None)

    def test_local_clock_valid(self):
        self.assertRegex(local_clock("2099-01-01T00:00:00+00:00"), r"^\d{2}:\d{2}$")


if __name__ == "__main__":
    unittest.main()

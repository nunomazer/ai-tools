import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import i18n
from i18n import MESSAGES, config_path, read_config, resolve_lang, set_active_lang, t, tn, weekday_abbr


class ResolveLangTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config = Path(self._tmp.name) / "config"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def env(self, file_lang: str | None = None, **values: str) -> dict[str, str]:
        if file_lang is not None:
            self.config.write_text(f"lang = {file_lang}\n")
        return {"AI_TOOLS_CONFIG": str(self.config), **values}

    def test_env_wins_over_file(self):
        self.assertEqual(resolve_lang(self.env("pt-BR", AI_TOOLS_LANG="en")), "en")

    def test_file_wins_over_system(self):
        self.assertEqual(resolve_lang(self.env("pt_BR", LANG="en_US.UTF-8")), "pt-BR")

    def test_system_language_list(self):
        self.assertEqual(resolve_lang(self.env(LANGUAGE="pt_BR:en")), "pt-BR")

    def test_system_order(self):
        self.assertEqual(resolve_lang(self.env(LC_ALL="pt_BR.UTF-8", LANG="en_US")), "pt-BR")
        self.assertEqual(resolve_lang(self.env(LANGUAGE="en_US", LC_ALL="pt_BR.UTF-8")), "en")

    def test_c_locale_is_english(self):
        for value in ("C", "POSIX", "C.UTF-8"):
            self.assertEqual(resolve_lang(self.env(LANG=value)), "en")

    def test_default_is_english(self):
        self.assertEqual(resolve_lang(self.env()), "en")

    def test_empty_values_fall_through(self):
        self.assertEqual(resolve_lang(self.env("pt", AI_TOOLS_LANG="")), "pt-BR")

    def test_unknown_language_is_english(self):
        self.assertEqual(resolve_lang(self.env(AI_TOOLS_LANG="fr")), "en")


class ConfigFileTests(unittest.TestCase):
    def test_config_path_default_and_xdg(self):
        self.assertEqual(config_path({}), Path.home() / ".config" / "ai-tools" / "config")
        self.assertEqual(config_path({"XDG_CONFIG_HOME": "/x"}), Path("/x/ai-tools/config"))
        self.assertEqual(config_path({"AI_TOOLS_CONFIG": "/c", "XDG_CONFIG_HOME": "/x"}), Path("/c"))

    def test_read_config_tolerates_garbage(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "config"
            f.write_text("# c\n\nlang = pt-BR\nnoequals\nOTHER = 1\n")
            self.assertEqual(read_config(f), {"lang": "pt-BR", "other": "1"})

            f.write_bytes(b"\xff\xfe")
            self.assertEqual(read_config(f), {})

            self.assertEqual(read_config(Path(tmp) / "missing"), {})

    def test_read_config_strips_quotes_and_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "config"
            f.write_bytes("\ufefflang = \"pt-BR\"\n".encode("utf-8"))
            self.assertEqual(read_config(f), {"lang": "pt-BR"})

            f.write_text("lang = 'pt-BR'\n")
            self.assertEqual(read_config(f), {"lang": "pt-BR"})


class CatalogTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_active_lang(None)

    def test_catalogs_have_same_keys(self):
        self.assertEqual(set(MESSAGES["en"]), set(MESSAGES["pt-BR"]))

    def test_t_and_tn(self):
        set_active_lang("pt-BR")
        self.assertEqual(t("age.minutes", n=5), "há 5min")
        self.assertEqual(tn("summary.idle", 1), "1 parada")
        self.assertEqual(tn("summary.idle", 3), "3 paradas")
        self.assertEqual(weekday_abbr(5), "sáb")

        set_active_lang("en")
        self.assertEqual(tn("block.sessions", 2), "2 sessions")
        self.assertEqual(weekday_abbr(4), "fri")

    def test_active_lang_resolves_once(self):
        set_active_lang(None)
        with mock.patch.dict(os.environ, {"AI_TOOLS_CONFIG": "/nonexistent/config", "AI_TOOLS_LANG": "pt"}, clear=True):
            first = i18n.active_lang()
        with mock.patch.dict(os.environ, {"AI_TOOLS_LANG": "en"}, clear=True):
            second = i18n.active_lang()

        self.assertEqual((first, second), ("pt-BR", "pt-BR"))


if __name__ == "__main__":
    unittest.main()

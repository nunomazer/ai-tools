import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import quota

STATUSLINE = Path(__file__).resolve().parent.parent / "statusline.py"


def friday_noon_local_iso() -> str:
    day = datetime(2099, 1, 1, 12, 0).astimezone()
    while day.weekday() != 4:
        day += timedelta(days=1)
    return day.isoformat()


class StatuslineOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.config_dir = base / "cfg"
        self.config_dir.mkdir()
        self.tools_config = base / "ai-tools-config"
        account_id = hashlib.sha1(str(self.config_dir).encode()).hexdigest()[:12]
        self.cache_dir = quota.CACHE_ROOT / account_id
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        for f in self.cache_dir.iterdir():
            f.unlink()
        self.cache_dir.rmdir()
        self._tmp.cleanup()

    def run_statusline(self, usage: dict, **env_overrides: str) -> str:
        (self.cache_dir / "quota.json").write_text(json.dumps(usage))
        env = {k: v for k, v in os.environ.items()
               if k not in ("CLAUDE_CODE_USE_BEDROCK", "AI_TOOLS_LANG", "LANGUAGE", "LC_ALL", "LC_MESSAGES")}
        env.update({"CLAUDE_CONFIG_DIR": str(self.config_dir), "AI_TOOLS_CONFIG": str(self.tools_config), "LANG": "C"})
        env.update(env_overrides)
        return subprocess.run(
            [sys.executable, str(STATUSLINE)], input="{}", env=env,
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout

    def test_windowless_quota_says_quota_no_data(self):
        out = self.run_statusline({"five_hour": None, "seven_day": None}, AI_TOOLS_LANG="en")

        self.assertIn("quota: no data", out)

    def test_statusline_reads_language_from_config_file(self):
        self.tools_config.write_text("lang = pt-BR\n")

        out = self.run_statusline({"five_hour": {"utilization": 10, "resets_at": "2099-01-01T00:00:00+00:00"}})

        self.assertIn("Sessão", out)

    def test_statusline_english_weekday(self):
        out = self.run_statusline(
            {"seven_day": {"utilization": 10, "resets_at": friday_noon_local_iso()}}, AI_TOOLS_LANG="en",
        )

        self.assertIn("Week ↺fri", out)


if __name__ == "__main__":
    unittest.main()

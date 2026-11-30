import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import quota


class FakeFetcher:
    def __init__(self, response: dict | None):
        self.response = response
        self.calls: list[str] = []

    def __call__(self, token: str) -> dict | None:
        self.calls.append(token)
        return self.response


class QuotaTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.config_dir = base / "cfg"
        self.config_dir.mkdir()
        self.cache_root = base / "cache"
        self.now = time.time()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_credentials(self, expires_at: float, token: str = "t") -> None:
        payload = {
            "claudeAiOauth": {
                "accessToken": token,
                "expiresAt": int(expires_at * 1000),
                "subscriptionType": "team",
            }
        }
        (self.config_dir / ".credentials.json").write_text(json.dumps(payload))

    def cache_file(self) -> Path:
        return quota.cache_dir_for(self.config_dir, self.cache_root) / "quota.json"

    def write_cache(self, data: dict | str, mtime: float) -> Path:
        f = self.cache_file()
        f.write_text(data if isinstance(data, str) else json.dumps(data))
        os.utime(f, (mtime, mtime))
        return f

    def get(self, fetcher: FakeFetcher) -> quota.QuotaResult:
        return quota.get_quota(
            self.config_dir, now=self.now, fetcher=fetcher, cache_root=self.cache_root
        )


class GetQuotaTests(QuotaTestCase):
    def test_fresh_cache_skips_fetch(self):
        self.write_credentials(self.now + 3600)
        self.write_cache({"seven_day": {"utilization": 10}}, self.now - 10)
        fetcher = FakeFetcher({"seven_day": {"utilization": 99}})

        result = self.get(fetcher)

        self.assertEqual(result.source, "cache")
        self.assertEqual(result.data["seven_day"]["utilization"], 10)
        self.assertEqual(fetcher.calls, [])

    def test_stale_cache_with_valid_token_fetches_and_stamps(self):
        self.write_credentials(self.now + 3600)
        self.write_cache({"seven_day": {"utilization": 10}}, self.now - 120)
        fetcher = FakeFetcher({"seven_day": {"utilization": 42}})

        result = self.get(fetcher)

        self.assertEqual(result.source, "api")
        self.assertEqual(result.fetched_at, self.now)
        self.assertEqual(fetcher.calls, ["t"])
        stored = json.loads(self.cache_file().read_text())
        self.assertEqual(stored["_fetched_at"], self.now)
        self.assertEqual(stored["seven_day"]["utilization"], 42)

    def test_expired_token_never_fetches(self):
        self.write_credentials(self.now - 60)
        self.write_cache({"seven_day": {"utilization": 10}}, self.now - 7200)
        fetcher = FakeFetcher({"seven_day": {"utilization": 42}})

        result = self.get(fetcher)

        self.assertEqual(fetcher.calls, [])
        self.assertEqual(result.source, "stale")
        self.assertTrue(result.token_expired)
        self.assertEqual(result.data["seven_day"]["utilization"], 10)

    def test_expired_token_does_not_touch_cache(self):
        self.write_credentials(self.now - 60)
        f = self.write_cache({"seven_day": {"utilization": 10}}, self.now - 7200)

        self.get(FakeFetcher(None))

        self.assertAlmostEqual(f.stat().st_mtime, self.now - 7200, places=2)

    def test_fetch_failure_serves_stale_and_touches(self):
        self.write_credentials(self.now + 3600)
        f = self.write_cache({"seven_day": {"utilization": 10}}, self.now - 7200)

        result = self.get(FakeFetcher(None))

        self.assertEqual(result.source, "stale")
        self.assertFalse(result.token_expired)
        self.assertAlmostEqual(f.stat().st_mtime, time.time(), delta=5)

    def test_no_cache_no_credentials_returns_none(self):
        result = self.get(FakeFetcher({"x": 1}))

        self.assertEqual(result.source, "none")
        self.assertIsNone(result.data)
        self.assertIsNone(result.fetched_at)

    def test_corrupt_cache_treated_as_missing(self):
        self.write_credentials(self.now + 3600)
        self.write_cache("{trunc", self.now - 10)
        fetcher = FakeFetcher({"seven_day": {"utilization": 42}})

        result = self.get(fetcher)

        self.assertEqual(fetcher.calls, ["t"])
        self.assertEqual(result.source, "api")

    def test_fetched_at_falls_back_to_mtime(self):
        self.write_credentials(self.now - 60)
        self.write_cache({"seven_day": {"utilization": 10}}, self.now - 7200)

        result = self.get(FakeFetcher(None))

        self.assertAlmostEqual(result.fetched_at, self.now - 7200, places=2)

    def test_fetched_at_prefers_stamp_over_mtime(self):
        self.write_credentials(self.now - 60)
        self.write_cache({"_fetched_at": self.now - 9000}, self.now - 100)

        result = self.get(FakeFetcher(None))

        self.assertEqual(result.fetched_at, self.now - 9000)

    def test_fetch_failure_reported_during_backoff(self):
        self.write_credentials(self.now + 3600)
        self.write_cache({"seven_day": {"utilization": 10}, "_fetched_at": self.now - 7200}, self.now - 120)
        self.get(FakeFetcher(None))

        self.now = time.time() + 5
        result = self.get(FakeFetcher({"seven_day": {"utilization": 42}}))

        self.assertEqual(result.source, "stale")
        self.assertFalse(result.token_expired)

    def test_successful_fetch_is_fresh_during_backoff(self):
        self.write_credentials(self.now + 3600)
        self.get(FakeFetcher({"seven_day": {"utilization": 42}}))

        self.now += 5
        result = self.get(FakeFetcher(None))

        self.assertEqual(result.source, "cache")

    def test_slow_successful_fetch_is_not_reported_as_failure(self):
        self.write_credentials(time.time() + 3600)
        self.now = time.time() - 3
        self.get(FakeFetcher({"seven_day": {"utilization": 42}}))

        self.now = time.time() + 5
        result = self.get(FakeFetcher(None))

        self.assertEqual(result.source, "cache")

    def test_invalid_utf8_cache_treated_as_missing(self):
        self.write_credentials(self.now + 3600)
        f = self.cache_file()
        f.write_bytes(b"\xff\xfe")
        os.utime(f, (self.now - 10, self.now - 10))
        fetcher = FakeFetcher({"seven_day": {"utilization": 42}})

        result = self.get(fetcher)

        self.assertEqual(result.source, "api")

    def test_write_is_atomic(self):
        self.write_credentials(self.now + 3600)
        f = self.write_cache({"seven_day": {"utilization": 10}}, self.now - 120)

        with mock.patch("quota.os.replace", side_effect=OSError("boom")):
            try:
                self.get(FakeFetcher({"seven_day": {"utilization": 42}}))
            except OSError:
                pass

        self.assertEqual(json.loads(f.read_text())["seven_day"]["utilization"], 10)


class CredentialsTests(QuotaTestCase):
    def test_corrupt_credentials_returns_none(self):
        (self.config_dir / ".credentials.json").write_text("{nope")

        self.assertIsNone(quota.read_credentials(self.config_dir))

    def test_invalid_utf8_credentials_returns_none(self):
        (self.config_dir / ".credentials.json").write_bytes(b"\xff\xfe")

        self.assertIsNone(quota.read_credentials(self.config_dir))

    def test_missing_credentials_returns_none(self):
        self.assertIsNone(quota.read_credentials(self.config_dir))

    def test_reads_fields_and_converts_ms(self):
        self.write_credentials(1_800_000_000, token="abc")

        creds = quota.read_credentials(self.config_dir)

        self.assertEqual(creds.access_token, "abc")
        self.assertEqual(creds.expires_at, 1_800_000_000)
        self.assertEqual(creds.subscription_type, "team")

    def test_is_expired(self):
        self.assertTrue(quota.Credentials("t", 100.0, None).is_expired(200.0))
        self.assertFalse(quota.Credentials("t", 300.0, None).is_expired(200.0))
        self.assertFalse(quota.Credentials("t", None, None).is_expired(200.0))


class CacheDirTests(unittest.TestCase):
    def test_cache_dir_hash_matches_statusline(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = quota.cache_dir_for(Path("/x/y"), Path(tmp))

            self.assertEqual(d.name, hashlib.sha1(b"/x/y").hexdigest()[:12])
            self.assertTrue(d.is_dir())


if __name__ == "__main__":
    unittest.main()

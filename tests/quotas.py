"""Offline checks for optional quota sync. No API access or local config needed."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import quota_collector
import update_dashboard as app


class QuotaTests(unittest.TestCase):
    def test_sync(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            with patch.multiple(app, CONFIG_DIR=root, DATA_DIR=root, MONTHS_DIR=root / "months"):
                self.check_sync(root)

    @patch.object(quota_collector, "get_json")
    def check_sync(self, root, api):
        now = app.datetime.now(app.TIME_ZONE)
        args = ("https://example.invalid/prefix/api/log/self/export", "123", "test-only")
        config = app.quota_settings()
        self.assertFalse(config["enabled"])
        app.sync_quotas(config, *args)
        api.assert_not_called()
        (root / "quota_enabled").write_text("true")
        self.assertEqual(app.quota_settings()["baseline"], 150)
        (root / "quota_baseline").write_text("200")
        self.assertEqual(app.quota_settings()["baseline"], 200)
        os.environ["NEW_API_QUOTA_BASELINE"] = "125.5"
        config = app.quota_settings()
        self.assertEqual(config["baseline"], 125.5)
        status = dict(quota_per_unit=500000, usd_exchange_rate=1, quota_display_type="CNY")
        item = dict(id=1, name="Example", period_type="days", period_days=15,
                    period_limit_unit="cny", period_quota_limit=500000,
                    period_used_quota=100000, period_remaining_quota=400000,
                    period_reset_at=1800000000, key="PRIVATE_TEST_FIELD")
        api.side_effect = [status, dict(total=2, items=[item]),
                           dict(total=2, items=[dict(item, id=2)])]
        app.sync_quotas(config, *args)
        app.rebuild_manifest(now, config)
        self.assertEqual(api.call_args[0][0], "https://example.invalid/prefix")
        self.assertIn("p=2", api.call_args[0][1])
        snapshot = root / "quotas.json"
        data = snapshot.read_bytes()
        self.assertNotIn(b"PRIVATE_TEST_FIELD", data)
        self.assertNotIn(b"test-only", data)
        self.assertEqual(len(json.loads(data)["items"]), 2)
        self.assertEqual(json.loads((root / "index.json").read_bytes())["quotas"], config)
        api.side_effect = RuntimeError("simulated failure")
        app.sync_quotas(config, *args)
        self.assertTrue(config["failed"])
        self.assertEqual(data, snapshot.read_bytes())
        os.environ["NEW_API_QUOTA_ENABLED"] = "off"
        app.rebuild_manifest(now, app.quota_settings())
        self.assertFalse(snapshot.exists())
        os.environ["NEW_API_QUOTA_ENABLED"] = "on"
        for value in ("nan", "-1", "0", "inf", "abc"):
            os.environ["NEW_API_QUOTA_BASELINE"] = value
            with self.assertRaises(ValueError):
                app.quota_settings()


if __name__ == "__main__":
    unittest.main()

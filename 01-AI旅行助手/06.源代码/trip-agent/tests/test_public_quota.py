"""Public-deployment quota rules (per visitor device + network fingerprint)."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import quota

TZ = ZoneInfo("Asia/Shanghai")


def at(year, month, day, hour=13, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=TZ).timestamp()


class QuotaRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ,
            {
                "TRIP_AGENT_QUOTA_DB": os.path.join(self.tmp.name, "quota.sqlite3"),
                "TRIP_AGENT_QUOTA_DAY": "2",
                "TRIP_AGENT_QUOTA_WEEK": "3",
                "TRIP_AGENT_QUOTA_MONTH": "5",
                "TRIP_AGENT_GLOBAL_DAY": "100",
                "TRIP_AGENT_GLOBAL_WEEK": "200",
                "TRIP_AGENT_GLOBAL_MONTH": "300",
                "TRIP_AGENT_QUOTA_RESET_HOUR": "12",
            },
            clear=False,
        )
        self.env.start()
        self.m = quota.QuotaManager()
        self.dev = "test-device-0001"
        self.net = self.m.net_id("203.0.113.10", "UA-quota-test")

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def use(self, when, device=None, net=None, commit=True):
        r = self.m.reserve(device or self.dev, net or self.net, "generate", when)
        if r["ok"] and commit:
            self.m.commit(r["id"])
        return r

    def test_daily_limit_two_and_noon_refresh(self):
        # Anchor "today at 11:00" so block_message's "today noon" wording is deterministic.
        base = datetime.now(TZ).replace(hour=11, minute=0, second=0, microsecond=0).timestamp()
        r1 = self.use(base)
        r2 = self.use(base + 600)
        r3 = self.use(base + 1200)
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["reason"], "day")
        self.assertEqual(r3["quota"]["used"]["day"], 2)
        self.assertEqual(r3["quota"]["remaining"]["day"], 0)
        self.assertIn("今天中午 12:00", quota.block_message(r3["quota"]))
        # 11:59 still the same daily window; 12:00 resets the daily count.
        self.assertFalse(self.use(base + 3540)["ok"])
        after = self.use(base + 3600)
        self.assertTrue(after["ok"], after)
        self.assertEqual(after["quota"]["used"]["day"], 1)
        self.assertEqual(after["quota"]["used"]["week"], 3)
        self.assertEqual(after["quota"]["remaining"]["day"], 1)

    def test_daily_reset_at_is_next_noon(self):
        before = self.m.snapshot(self.dev, self.net, at(2026, 12, 23, 11, 0))
        self.assertEqual(before["daily_reset_at"], "2026-12-23T12:00:00+08:00")
        after = self.m.snapshot(self.dev, self.net, at(2026, 12, 23, 12, 0))
        self.assertEqual(after["daily_reset_at"], "2026-12-24T12:00:00+08:00")
        midnight = self.m.snapshot(self.dev, self.net, at(2026, 12, 24, 0, 30))
        self.assertEqual(midnight["daily_reset_at"], "2026-12-24T12:00:00+08:00")

    def test_weekly_rolling_three(self):
        self.assertTrue(self.use(at(2026, 12, 1, 13, 0))["ok"])
        self.assertTrue(self.use(at(2026, 12, 2, 13, 0))["ok"])
        self.assertTrue(self.use(at(2026, 12, 3, 13, 0))["ok"])
        blocked = self.use(at(2026, 12, 3, 14, 0))
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["reason"], "week")
        # Just over 7 days after the first use, that unit leaves the rolling window.
        allowed = self.use(at(2026, 12, 8, 13, 1))
        self.assertTrue(allowed["ok"], allowed)
        self.assertEqual(allowed["quota"]["used"]["week"], 3)

    def test_monthly_rolling_five(self):
        for day in (1, 1, 8, 16, 16):
            self.assertTrue(self.use(at(2026, 12, day, 13, 0))["ok"], day)
        blocked = self.use(at(2026, 12, 17, 13, 0))
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["reason"], "month")
        self.assertEqual(blocked["quota"]["used"]["month"], 5)
        # Just over 30 days after the first pair on Dec 1, they leave the rolling window.
        self.assertTrue(self.use(at(2026, 12, 31, 13, 5))["ok"])

    def test_clearing_storage_does_not_reset_network_quota(self):
        self.assertTrue(self.use(at(2026, 12, 23, 13, 0))["ok"])
        self.assertTrue(self.use(at(2026, 12, 23, 13, 5))["ok"])
        fresh_device = self.use(at(2026, 12, 23, 13, 6), device="other-device-9999")
        self.assertFalse(fresh_device["ok"])
        self.assertEqual(fresh_device["reason"], "day")
        other_net = self.use(
            at(2026, 12, 23, 13, 6), device="other-device-9999", net=self.m.net_id("198.51.100.7", "UA-other")
        )
        self.assertTrue(other_net["ok"])

    def test_failed_request_is_refunded(self):
        first = self.use(at(2026, 12, 23, 13, 0), commit=False)
        self.assertTrue(first["ok"])
        self.assertEqual(self.m.snapshot(self.dev, self.net, at(2026, 12, 23, 13, 1))["used"]["day"], 1)
        self.m.refund(first["id"])
        self.assertEqual(self.m.snapshot(self.dev, self.net, at(2026, 12, 23, 13, 1))["used"]["day"], 0)
        self.assertTrue(self.use(at(2026, 12, 23, 13, 2))["ok"])
        self.assertTrue(self.use(at(2026, 12, 23, 13, 3))["ok"])
        self.assertFalse(self.use(at(2026, 12, 23, 13, 4))["ok"])

    def test_concurrent_reservations_cannot_overshoot(self):
        results = []
        import threading

        def worker():
            results.append(self.use(at(2026, 12, 23, 13, 0)))

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for r in results if r["ok"]), 2)
        self.assertEqual(sum(1 for r in results if not r["ok"] and r["reason"] == "day"), 3)

    def test_global_circuit_breaker(self):
        env2 = mock.patch.dict(os.environ, {"TRIP_AGENT_GLOBAL_DAY": "2", "TRIP_AGENT_GLOBAL_WEEK": "10", "TRIP_AGENT_GLOBAL_MONTH": "10"})
        env2.start()
        try:
            other = quota.QuotaManager()
            self.assertTrue(other.reserve("d1-device-0001", other.net_id("203.0.113.1", "UA1"), "generate", at(2026, 12, 23, 13, 0))["ok"])
            self.assertTrue(other.reserve("d2-device-0002", other.net_id("203.0.113.2", "UA2"), "generate", at(2026, 12, 23, 13, 1))["ok"])
            third = other.reserve("d3-device-0003", other.net_id("203.0.113.3", "UA3"), "generate", at(2026, 12, 23, 13, 2))
            self.assertFalse(third["ok"])
            self.assertEqual(third["reason"], "global")
            self.assertIn("全站", quota.block_message(third["quota"]))
        finally:
            env2.stop()


if __name__ == "__main__":
    unittest.main()

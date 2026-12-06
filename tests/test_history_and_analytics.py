"""Unit tests for provider filtering, SQLite history store, and Bayesian/24h analytics."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_usage_kde.core.analytics import compute_window_analytics
from ai_usage_kde.core.catalog import PROVIDER_IDS
from ai_usage_kde.core.history import UsageHistoryStore, UsageSample
from ai_usage_kde.core.model import ProviderStatus, ProviderUsage, UsageWindow
from ai_usage_kde.core.snapshot import provider_dict


NOW = datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc)


class TestProviderFiltering(unittest.TestCase):
    def test_only_antigravity_and_claude_in_catalog(self) -> None:
        self.assertEqual(PROVIDER_IDS, ("antigravity", "claude"))


class TestUsageHistoryStore(unittest.TestCase):
    def test_record_deduplicates_rapid_unchanged_readings_and_prunes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = UsageHistoryStore(Path(tmp) / "history.db", retention_days=30)
            window = UsageWindow(
                caption="Session",
                kind="session",
                used_percent=25.0,
                resets_at=NOW + timedelta(hours=3),
                starts_at=NOW - timedelta(hours=2),
            )
            usage = ProviderUsage(
                provider_id="antigravity",
                display_name="Antigravity",
                icon="provider-antigravity.svg",
                plan=None,
                status=ProviderStatus.OK,
                error_message=None,
                windows=[window],
                last_updated=NOW,
            )

            self.assertEqual(store.record_snapshot([usage], recorded_at=NOW), 1)
            usage.last_updated = NOW + timedelta(seconds=10)
            self.assertEqual(
                store.record_snapshot([usage], recorded_at=NOW + timedelta(seconds=10)),
                0,
            )
            window.used_percent = 30.0
            usage.last_updated = NOW + timedelta(seconds=20)
            self.assertEqual(
                store.record_snapshot([usage], recorded_at=NOW + timedelta(seconds=20)),
                1,
            )
            usage.last_updated = NOW + timedelta(seconds=90)
            self.assertEqual(
                store.record_snapshot([usage], recorded_at=NOW + timedelta(seconds=90)),
                1,
            )

            samples = store.query_samples("antigravity", "session")
            self.assertEqual(len(samples), 3)
            self.assertEqual([s.used_percent for s in samples], [25.0, 30.0, 30.0])


class TestAnalytics(unittest.TestCase):
    def test_depleted_window_reports_100_percent_probability(self) -> None:
        window = UsageWindow(
            caption="Claude Weekly",
            kind="claude_pool_weekly",
            used_percent=100.0,
            resets_at=NOW + timedelta(hours=13),
            starts_at=NOW - timedelta(days=6),
        )
        result = compute_window_analytics(window, [], NOW)
        self.assertEqual(result["depletion_probability"], 100)
        self.assertEqual(result["risk_level"], "depleted")
        self.assertEqual(result["hours_to_exhaustion"], 0.0)
        self.assertTrue(result["exhausts_before_reset"])

    def test_fast_burn_session_produces_high_probability_and_eta(self) -> None:
        resets_at = NOW + timedelta(hours=3)
        starts_at = NOW - timedelta(hours=2)
        window = UsageWindow(
            caption="Session",
            kind="session",
            used_percent=70.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        samples = [
            UsageSample(NOW - timedelta(minutes=90), "antigravity", "session", 18.0, resets_at),
            UsageSample(NOW - timedelta(minutes=60), "antigravity", "session", 36.0, resets_at),
            UsageSample(NOW - timedelta(minutes=30), "antigravity", "session", 53.0, resets_at),
            UsageSample(NOW - timedelta(minutes=5), "antigravity", "session", 67.0, resets_at),
        ]
        result = compute_window_analytics(window, samples, NOW)
        self.assertEqual(result["rate_unit"], "hour")
        self.assertGreaterEqual(result["depletion_probability"], 70)
        self.assertEqual(result["risk_level"], "high")
        self.assertTrue(result["exhausts_before_reset"])
        self.assertIsNotNone(result["estimated_exhaustion_at"])
        self.assertGreater(result["burn_rate_per_hour"], result["safe_pace_per_hour"])
        self.assertGreater(result["projected_used_at_reset"], 100.0)
        self.assertGreaterEqual(len(result["history_points"]), 4)

    def test_day1_fixed_14_3_budget_and_no_burst_explosion(self) -> None:
        resets_at = NOW + timedelta(days=6, hours=21)
        starts_at = NOW - timedelta(hours=3)
        # Burning 10% in 3 hours on Day 1 is normal (~10%/day <= 14.3%/day)
        window_ok = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=10.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        samples_ok = [
            UsageSample(NOW - timedelta(hours=2), "antigravity", "weekly", 3.0, resets_at),
            UsageSample(NOW - timedelta(hours=1), "antigravity", "weekly", 7.0, resets_at),
        ]
        res_ok = compute_window_analytics(window_ok, samples_ok, NOW)
        self.assertEqual(res_ok["rate_unit"], "day")
        self.assertEqual(res_ok["daily_budget_mode"], "fixed")
        self.assertAlmostEqual(res_ok["daily_budget_per_day"], 14.3, places=1)
        self.assertAlmostEqual(res_ok["used_last_24h"], 10.0, places=1)
        self.assertEqual(res_ok["daily_warning_level"], "ok")
        self.assertFalse(res_ok["exhausts_before_reset"])
        self.assertAlmostEqual(res_ok["projected_used_at_reset"], 70.0, places=1)

        # Crossing 14.3% on Day 1 triggers the exceeded warning
        window_over = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=15.5,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        res_over = compute_window_analytics(window_over, samples_ok, NOW)
        self.assertEqual(res_over["daily_budget_mode"], "fixed")
        self.assertEqual(res_over["daily_warning_level"], "exceeded")
        self.assertAlmostEqual(res_over["used_last_24h"], 15.5, places=1)

    def test_day2_switches_to_dynamic_remaining_allowance_over_rolling_24h(self) -> None:
        # 32h into a 168h week (136h = 5.67d left); user skipped Day 1 (0% used until 2h ago)
        starts_at = NOW - timedelta(hours=32)
        resets_at = starts_at + timedelta(days=7)
        samples = [
            UsageSample(NOW - timedelta(hours=26), "antigravity", "weekly", 0.0, resets_at),
            UsageSample(NOW - timedelta(hours=2), "antigravity", "weekly", 0.0, resets_at),
            UsageSample(NOW - timedelta(hours=1), "antigravity", "weekly", 8.0, resets_at),
        ]
        # 16% burned in the last 2h: exceeds 14.3% fixed, but under ~17.4%/d dynamic allowance!
        window_under_dyn = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=16.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        res_under = compute_window_analytics(window_under_dyn, samples, NOW)
        self.assertEqual(res_under["daily_budget_mode"], "dynamic")
        self.assertGreater(res_under["daily_budget_per_day"], 17.0)
        self.assertAlmostEqual(res_under["used_last_24h"], 16.0, places=1)
        self.assertNotEqual(res_under["daily_warning_level"], "exceeded")

        # 19% burned in the last 2h exceeds the ~17.4%/d dynamic allowance
        window_over_dyn = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=19.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        res_over = compute_window_analytics(window_over_dyn, samples, NOW)
        self.assertEqual(res_over["daily_budget_mode"], "dynamic")
        self.assertEqual(res_over["daily_warning_level"], "exceeded")

        # Heavy Day 1 (30% burned 28h ago, 0% in rolling last 24h) tightens Day 2 allowance < 14.3%
        samples_heavy_d1 = [
            UsageSample(NOW - timedelta(hours=30), "antigravity", "weekly", 10.0, resets_at),
            UsageSample(NOW - timedelta(hours=28), "antigravity", "weekly", 30.0, resets_at),
            UsageSample(NOW - timedelta(hours=20), "antigravity", "weekly", 30.0, resets_at),
        ]
        window_after_heavy = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=30.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        res_tight = compute_window_analytics(window_after_heavy, samples_heavy_d1, NOW)
        self.assertEqual(res_tight["daily_budget_mode"], "dynamic")
        self.assertAlmostEqual(res_tight["used_last_24h"], 0.0, places=1)
        self.assertLess(res_tight["daily_budget_per_day"], 13.0)
        self.assertEqual(res_tight["daily_warning_level"], "ok")

    def test_bayesian_prior_moderates_early_cycle_forecast(self) -> None:
        prev_reset = NOW - timedelta(hours=4)
        curr_start = prev_reset
        curr_reset = curr_start + timedelta(days=7)
        samples = [
            # Prior week: steady ~8%/day (56% over 7 days)
            UsageSample(prev_reset - timedelta(days=6), "antigravity", "weekly", 8.0, prev_reset),
            UsageSample(prev_reset - timedelta(days=3), "antigravity", "weekly", 32.0, prev_reset),
            UsageSample(prev_reset - timedelta(hours=2), "antigravity", "weekly", 56.0, prev_reset),
            # Current week Day 1: 20% burst in first 4 hours
            UsageSample(NOW - timedelta(hours=2), "antigravity", "weekly", 10.0, curr_reset),
        ]
        window = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=20.0,
            resets_at=curr_reset,
            starts_at=curr_start,
        )
        res = compute_window_analytics(window, samples, NOW)
        # 24h warning still triggers (20% > 14.3%), while Bayesian pace shrinks between 8%/d and 20%/d
        self.assertEqual(res["daily_warning_level"], "exceeded")
        self.assertGreater(res["burn_rate_per_day"], 9.0)
        self.assertLess(res["burn_rate_per_day"], 16.0)

    def test_snapshot_includes_analytics_on_each_window(self) -> None:
        window = UsageWindow(
            caption="Session",
            kind="session",
            used_percent=40.0,
            resets_at=NOW + timedelta(hours=3),
            starts_at=NOW - timedelta(hours=2),
        )
        usage = ProviderUsage(
            provider_id="antigravity",
            display_name="Antigravity",
            icon="provider-antigravity.svg",
            plan=None,
            status=ProviderStatus.OK,
            error_message=None,
            windows=[window],
            last_updated=NOW,
        )
        payload = provider_dict(usage, now=NOW)
        analytics = payload["windows"][0]["analytics"]
        self.assertIn("depletion_probability", analytics)
        self.assertIn("burn_rate_per_hour", analytics)
        self.assertIn("daily_warning_level", analytics)
        self.assertIn("history_points", analytics)


if __name__ == "__main__":
    unittest.main()

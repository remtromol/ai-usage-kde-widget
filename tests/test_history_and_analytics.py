"""Unit tests for provider filtering, SQLite history store, and depletion analytics."""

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
            # Same reading 10 seconds later is skipped
            usage.last_updated = NOW + timedelta(seconds=10)
            self.assertEqual(
                store.record_snapshot([usage], recorded_at=NOW + timedelta(seconds=10)),
                0,
            )
            # Changed reading 20 seconds later is recorded
            window.used_percent = 30.0
            usage.last_updated = NOW + timedelta(seconds=20)
            self.assertEqual(
                store.record_snapshot([usage], recorded_at=NOW + timedelta(seconds=20)),
                1,
            )
            # Unchanged reading after interval is recorded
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

    def test_fast_burn_history_produces_high_probability_and_eta(self) -> None:
        resets_at = NOW + timedelta(hours=3)
        starts_at = NOW - timedelta(hours=2)
        window = UsageWindow(
            caption="Session",
            kind="session",
            used_percent=70.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        # Burning ~35%/hr over the last 2 hours -> 30% left runs out in ~0.85h (< 3h reset)
        samples = [
            UsageSample(NOW - timedelta(minutes=90), "antigravity", "session", 18.0, resets_at),
            UsageSample(NOW - timedelta(minutes=60), "antigravity", "session", 36.0, resets_at),
            UsageSample(NOW - timedelta(minutes=30), "antigravity", "session", 53.0, resets_at),
            UsageSample(NOW - timedelta(minutes=5), "antigravity", "session", 67.0, resets_at),
        ]
        result = compute_window_analytics(window, samples, NOW)
        self.assertGreaterEqual(result["depletion_probability"], 70)
        self.assertEqual(result["risk_level"], "high")
        self.assertTrue(result["exhausts_before_reset"])
        self.assertIsNotNone(result["estimated_exhaustion_at"])
        self.assertGreater(result["burn_rate_per_hour"], result["safe_pace_per_hour"])
        self.assertGreater(result["projected_used_at_reset"], 100.0)
        self.assertGreaterEqual(len(result["history_points"]), 4)

    def test_slow_burn_produces_low_probability(self) -> None:
        resets_at = NOW + timedelta(days=6, hours=22)
        starts_at = NOW - timedelta(hours=2)
        window = UsageWindow(
            caption="Weekly",
            kind="weekly",
            used_percent=1.0,
            resets_at=resets_at,
            starts_at=starts_at,
        )
        samples = [
            UsageSample(NOW - timedelta(hours=2), "antigravity", "weekly", 0.5, resets_at),
            UsageSample(NOW - timedelta(hours=1), "antigravity", "weekly", 0.7, resets_at),
            UsageSample(NOW - timedelta(minutes=10), "antigravity", "weekly", 0.9, resets_at),
        ]
        result = compute_window_analytics(window, samples, NOW)
        self.assertLess(result["depletion_probability"], 35)
        self.assertEqual(result["risk_level"], "low")
        self.assertFalse(result["exhausts_before_reset"])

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
        self.assertIn("history_points", analytics)


if __name__ == "__main__":
    unittest.main()

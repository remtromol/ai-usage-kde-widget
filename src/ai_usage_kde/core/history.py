"""Local SQLite history of quota readings for burn-rate statistics and forecasts."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from .model import ProviderStatus, ProviderUsage


DEFAULT_RETENTION_DAYS = 30
MIN_SAMPLE_INTERVAL_SECONDS = 50


@dataclass(frozen=True)
class UsageSample:
    recorded_at: datetime
    provider_id: str
    window_kind: str
    used_percent: float
    resets_at: Optional[datetime]


def default_history_path(xdg_data_home: Optional[str] = None) -> Path:
    base = (xdg_data_home or os.environ.get("XDG_DATA_HOME") or "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "ai-usage-kde" / "usage_history.db"


def _to_epoch(value: Optional[datetime]) -> Optional[float]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _from_epoch(value: Optional[float]) -> Optional[datetime]:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


class UsageHistoryStore:
    """Append-only (with retention pruning) SQLite store of usage readings."""

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ):
        self.path = path or default_history_path()
        self.retention_days = max(int(retention_days), 1)
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(self.path, timeout=3)
        if not self._initialized:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS usage_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at REAL NOT NULL,
                    provider_id TEXT NOT NULL,
                    window_kind TEXT NOT NULL,
                    used_percent REAL NOT NULL,
                    resets_at REAL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_usage_samples_lookup
                ON usage_samples (provider_id, window_kind, recorded_at)
                """
            )
            connection.commit()
            self._initialized = True
        return connection

    def record_snapshot(
        self,
        usages: Iterable[ProviderUsage],
        *,
        recorded_at: Optional[datetime] = None,
    ) -> int:
        """Persist fresh OK readings, skipping rapid unchanged duplicates."""
        now = recorded_at or datetime.now(timezone.utc)
        now_epoch = _to_epoch(now)
        assert now_epoch is not None
        cutoff_epoch = _to_epoch(now - timedelta(days=self.retention_days))
        inserted = 0
        try:
            with self._connect() as connection:
                for usage in usages:
                    if usage.status != ProviderStatus.OK:
                        continue
                    sample_time = _to_epoch(usage.last_updated) or now_epoch
                    for window in usage.windows:
                        resets_epoch = _to_epoch(window.resets_at)
                        last = connection.execute(
                            """
                            SELECT recorded_at, used_percent, resets_at
                            FROM usage_samples
                            WHERE provider_id = ? AND window_kind = ?
                            ORDER BY recorded_at DESC
                            LIMIT 1
                            """,
                            (usage.provider_id, window.kind),
                        ).fetchone()
                        if last is not None:
                            last_ts, last_used, last_resets = last
                            same_value = abs(float(last_used) - float(window.used_percent)) < 0.05
                            same_reset = (
                                (last_resets is None and resets_epoch is None)
                                or (
                                    last_resets is not None
                                    and resets_epoch is not None
                                    and abs(float(last_resets) - float(resets_epoch)) < 60.0
                                )
                            )
                            if (
                                sample_time - float(last_ts) < MIN_SAMPLE_INTERVAL_SECONDS
                                and same_value
                                and same_reset
                            ):
                                continue
                        connection.execute(
                            """
                            INSERT INTO usage_samples (
                                recorded_at, provider_id, window_kind, used_percent, resets_at
                            ) VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                sample_time,
                                usage.provider_id,
                                window.kind,
                                float(window.used_percent),
                                resets_epoch,
                            ),
                        )
                        inserted += 1
                if inserted > 0 and cutoff_epoch is not None:
                    connection.execute(
                        "DELETE FROM usage_samples WHERE recorded_at < ?",
                        (cutoff_epoch,),
                    )
                connection.commit()
        except (OSError, sqlite3.Error):
            return 0
        return inserted

    def query_samples(
        self,
        provider_id: str,
        window_kind: str,
        *,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> list[UsageSample]:
        """Return samples for one provider window ordered oldest-first."""
        if not self.path.is_file():
            return []
        try:
            with self._connect() as connection:
                if since is not None:
                    rows = connection.execute(
                        """
                        SELECT recorded_at, provider_id, window_kind, used_percent, resets_at
                        FROM usage_samples
                        WHERE provider_id = ? AND window_kind = ? AND recorded_at >= ?
                        ORDER BY recorded_at DESC
                        LIMIT ?
                        """,
                        (provider_id, window_kind, _to_epoch(since), int(limit)),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        """
                        SELECT recorded_at, provider_id, window_kind, used_percent, resets_at
                        FROM usage_samples
                        WHERE provider_id = ? AND window_kind = ?
                        ORDER BY recorded_at DESC
                        LIMIT ?
                        """,
                        (provider_id, window_kind, int(limit)),
                    ).fetchall()
        except (OSError, sqlite3.Error):
            return []
        rows.reverse()
        return [
            UsageSample(
                recorded_at=_from_epoch(row[0]) or datetime.now(timezone.utc),
                provider_id=str(row[1]),
                window_kind=str(row[2]),
                used_percent=float(row[3]),
                resets_at=_from_epoch(row[4]),
            )
            for row in rows
        ]

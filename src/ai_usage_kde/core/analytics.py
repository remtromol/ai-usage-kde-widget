"""Burn-rate statistics and depletion probability forecasting for quota windows."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from .history import UsageSample
from .model import UsageWindow


MAX_SERIES_POINTS = 36


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _infer_window_length_hours(window: UsageWindow) -> float:
    if window.starts_at is not None and window.resets_at is not None:
        diff = (window.resets_at - window.starts_at).total_seconds() / 3600.0
        if diff > 0:
            return diff
    if "weekly" in window.kind:
        return 7.0 * 24.0
    if "daily" in window.kind:
        return 24.0
    return 5.0


def _current_cycle_samples(
    samples: Sequence[UsageSample],
    resets_at: Optional[datetime],
) -> list[UsageSample]:
    """Extract the trailing contiguous samples belonging to the active quota cycle."""
    if not samples:
        return []
    cycle: list[UsageSample] = []
    next_used: Optional[float] = None
    for sample in reversed(samples):
        if resets_at is not None and sample.resets_at is not None:
            if abs((sample.resets_at - resets_at).total_seconds()) > 600.0:
                break
        if next_used is not None and sample.used_percent - next_used >= 10.0:
            # A sharp drop between sample -> next_used means a reset happened.
            break
        cycle.append(sample)
        next_used = sample.used_percent
    cycle.reverse()
    return cycle


def _interval_rates(
    samples: Sequence[UsageSample],
    max_gap_hours: float,
) -> list[tuple[datetime, float, float]]:
    """Return list of (end_time, dt_hours, rate_per_hour) for valid intervals."""
    rates: list[tuple[datetime, float, float]] = []
    for prev, curr in zip(samples, samples[1:]):
        dt_seconds = (curr.recorded_at - prev.recorded_at).total_seconds()
        if dt_seconds < 60.0:
            continue
        dt_hours = dt_seconds / 3600.0
        if dt_hours > max_gap_hours:
            continue
        if (
            prev.resets_at is not None
            and curr.resets_at is not None
            and abs((curr.resets_at - prev.resets_at).total_seconds()) > 600.0
        ):
            continue
        delta = curr.used_percent - prev.used_percent
        if delta < -2.0:
            # Quota reset boundary
            continue
        rate = max(0.0, delta) / dt_hours
        rates.append((curr.recorded_at, dt_hours, rate))
    return rates


def _downsample(points: list[dict], max_points: int = MAX_SERIES_POINTS) -> list[dict]:
    if len(points) <= max_points:
        return points
    step = (len(points) - 1) / float(max_points - 1)
    result = [points[int(round(i * step))] for i in range(max_points - 1)]
    result.append(points[-1])
    return result


def compute_window_analytics(
    window: UsageWindow,
    samples: Sequence[UsageSample],
    now: Optional[datetime] = None,
) -> dict:
    """Compute burn rate, safe pace, ETA, depletion probability, and sparkline series."""
    now = now or datetime.now(timezone.utc)
    used = max(0.0, min(100.0, float(window.used_percent)))
    remaining = max(0.0, 100.0 - used)
    length_hours = _infer_window_length_hours(window)
    is_long_window = length_hours > 24.0

    hours_until_reset: Optional[float] = None
    if window.resets_at is not None:
        diff = (window.resets_at - now).total_seconds() / 3600.0
        if diff > 0:
            hours_until_reset = diff

    elapsed_hours: Optional[float] = None
    if window.starts_at is not None:
        diff = (now - window.starts_at).total_seconds() / 3600.0
        if diff > 0:
            elapsed_hours = diff
    elif hours_until_reset is not None:
        inferred = length_hours - hours_until_reset
        if inferred > 0:
            elapsed_hours = inferred

    cycle_samples = _current_cycle_samples(samples, window.resets_at)
    max_gap_hours = 48.0 if is_long_window else 12.0
    cycle_intervals = _interval_rates(cycle_samples, max_gap_hours)
    all_intervals = _interval_rates(samples, max_gap_hours)

    window_avg_rate: Optional[float] = None
    if elapsed_hours is not None and elapsed_hours >= 0.05 and used > 0:
        raw_avg = used / elapsed_hours
        if is_long_window and elapsed_hours < 24.0:
            # Early in a weekly window, elapsed time only covers an active
            # session rather than full 24h day/night cycles; scale toward a
            # realistic active-hours duty cycle until a full day has elapsed.
            duty = min(1.0, max(0.30, elapsed_hours / 24.0))
            window_avg_rate = raw_avg * duty
        else:
            window_avg_rate = raw_avg

    # Weighted recent burn rate & variance from observed intervals
    half_life_hours = 12.0 if is_long_window else 1.5
    observed_mean: Optional[float] = None
    observed_std: Optional[float] = None

    active_intervals = cycle_intervals if len(cycle_intervals) >= 2 else all_intervals
    if active_intervals:
        weights: list[float] = []
        values: list[float] = []
        for end_time, dt_hours, rate in active_intervals:
            age_hours = max(0.0, (now - end_time).total_seconds() / 3600.0)
            decay = math.pow(0.5, age_hours / half_life_hours)
            weight = max(1e-4, dt_hours * decay)
            weights.append(weight)
            values.append(rate)
        total_weight = sum(weights)
        if total_weight > 0:
            observed_mean = sum(w * v for w, v in zip(weights, values)) / total_weight
            if len(values) >= 2:
                variance = (
                    sum(w * (v - observed_mean) ** 2 for w, v in zip(weights, values))
                    / total_weight
                )
                observed_std = math.sqrt(max(0.0, variance))

    # Blend observed history rate with window-average rate
    if observed_mean is not None and window_avg_rate is not None:
        history_weight = min(0.75, len(cycle_intervals) / 8.0)
        burn_rate = history_weight * observed_mean + (1.0 - history_weight) * window_avg_rate
    elif observed_mean is not None:
        burn_rate = observed_mean
    elif window_avg_rate is not None:
        burn_rate = window_avg_rate
    else:
        burn_rate = 0.0

    safe_pace: Optional[float] = None
    if hours_until_reset is not None and hours_until_reset > 0:
        safe_pace = remaining / hours_until_reset

    projected_used_at_reset: float = used
    if hours_until_reset is not None and hours_until_reset > 0:
        projected_used_at_reset = used + burn_rate * hours_until_reset

    # Estimated time to exhaustion
    hours_to_exhaustion: Optional[float] = None
    estimated_exhaustion_at: Optional[datetime] = None
    exhausts_before_reset = False

    if used >= 100.0:
        hours_to_exhaustion = 0.0
        estimated_exhaustion_at = now
        exhausts_before_reset = True
    elif burn_rate > 0.01:
        hours_to_exhaustion = remaining / burn_rate
        if hours_until_reset is not None:
            exhausts_before_reset = hours_to_exhaustion < hours_until_reset
            if hours_to_exhaustion <= hours_until_reset * 2.0:
                estimated_exhaustion_at = now + timedelta(hours=hours_to_exhaustion)
        else:
            estimated_exhaustion_at = now + timedelta(hours=hours_to_exhaustion)

    # Depletion probability (0..100) and reset-time usage uncertainty (sigma_total)
    sigma_total = 0.0
    if used >= 100.0:
        probability = 100
        risk_level = "depleted"
    elif hours_until_reset is None or hours_until_reset <= 0:
        if used >= 85.0:
            probability = 75
        elif used >= 60.0:
            probability = 40
        else:
            probability = 5
        risk_level = (
            "high" if probability >= 70 else ("moderate" if probability >= 35 else "low")
        )
    elif used <= 0.01 and burn_rate <= 0.01:
        probability = 2
        risk_level = "low"
        sigma_total = 5.0
    else:
        expected_burn = burn_rate * hours_until_reset
        corr_hours = 6.0 if is_long_window else 1.0
        if observed_std is not None and len(active_intervals) >= 2:
            rate_floor = 0.35 * max(burn_rate, safe_pace or 0.0, 0.5)
            sigma_rate = max(observed_std, rate_floor)
            sigma_total = sigma_rate * math.sqrt(
                hours_until_reset * min(hours_until_reset, corr_hours)
            )
            sigma_total = max(sigma_total, 0.30 * max(expected_burn, remaining), 8.0)
        else:
            # Wider uncertainty early in a window before enough history exists
            elapsed_frac = (
                min(1.0, elapsed_hours / length_hours)
                if elapsed_hours is not None and length_hours > 0
                else 0.0
            )
            rel_sigma = 0.75 if elapsed_frac < 0.05 else 0.45
            sigma_total = max(rel_sigma * max(expected_burn, remaining), 10.0)

        z_score = (expected_burn - remaining) / sigma_total
        raw_prob = _normal_cdf(z_score) * 100.0
        probability = int(max(1, min(99, round(raw_prob))))
        if probability >= 70:
            risk_level = "high"
        elif probability >= 35:
            risk_level = "moderate"
        else:
            risk_level = "low"

    projected_used_clamped = min(100.0, max(used, projected_used_at_reset))
    projected_used_low = min(100.0, max(used, projected_used_at_reset - sigma_total))
    projected_used_high = min(100.0, max(used, projected_used_at_reset + sigma_total))

    # Build sparkline series from current cycle (plus live point)
    series_points = [
        {
            "t": int(sample.recorded_at.timestamp() * 1000),
            "u": round(max(0.0, min(100.0, sample.used_percent)), 1),
        }
        for sample in cycle_samples
    ]
    now_ms = int(now.timestamp() * 1000)
    if not series_points or now_ms - series_points[-1]["t"] >= 10_000:
        series_points.append({"t": now_ms, "u": round(used, 1)})
    series_points = _downsample(series_points, MAX_SERIES_POINTS)

    sample_count = len(cycle_samples)
    if sample_count >= 10:
        confidence = "high"
    elif sample_count >= 3:
        confidence = "medium"
    else:
        confidence = "learning"

    return {
        "burn_rate_per_hour": round(burn_rate, 2),
        "safe_pace_per_hour": round(safe_pace, 2) if safe_pace is not None else None,
        "projected_used_at_reset": round(min(projected_used_at_reset, 999.0), 1),
        "projected_used_clamped": round(projected_used_clamped, 1),
        "projected_used_low": round(projected_used_low, 1),
        "projected_used_high": round(projected_used_high, 1),
        "depletion_probability": probability,
        "risk_level": risk_level,
        "exhausts_before_reset": exhausts_before_reset,
        "hours_to_exhaustion": (
            round(hours_to_exhaustion, 2) if hours_to_exhaustion is not None else None
        ),
        "estimated_exhaustion_at": (
            estimated_exhaustion_at.isoformat()
            if estimated_exhaustion_at is not None
            else None
        ),
        "sample_count": sample_count,
        "confidence": confidence,
        "history_points": series_points,
    }

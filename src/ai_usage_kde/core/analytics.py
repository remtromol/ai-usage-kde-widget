"""Burn-rate statistics, rolling 24h budget warnings, and Bayesian usage forecasting."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from .history import UsageSample
from .model import UsageWindow


MAX_SERIES_POINTS = 36
PRIOR_WEIGHT_DAYS = 1.5


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _infer_window_length_hours(window: UsageWindow) -> float:
    if window.starts_at is not None and window.resets_at is not None:
        diff = (window.resets_at - window.starts_at).total_seconds() / 3600.0
        if diff > 0:
            return diff
    if "weekly" in window.kind or window.kind in ("sonnet", "fable"):
        return 7.0 * 24.0
    if "daily" in window.kind:
        return 24.0
    return 5.0


def _split_cycles(samples: Sequence[UsageSample]) -> list[list[UsageSample]]:
    """Partition ordered samples into distinct quota reset cycles."""
    if not samples:
        return []
    cycles: list[list[UsageSample]] = [[samples[0]]]
    for sample in samples[1:]:
        prev = cycles[-1][-1]
        same_reset = True
        if prev.resets_at is not None and sample.resets_at is not None:
            same_reset = abs((sample.resets_at - prev.resets_at).total_seconds()) <= 600.0
        sharp_drop = (prev.used_percent - sample.used_percent) >= 10.0
        if not same_reset or sharp_drop:
            cycles.append([sample])
        else:
            cycles[-1].append(sample)
    return cycles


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
            break
        cycle.append(sample)
        next_used = sample.used_percent
    cycle.reverse()
    return cycle


def _prior_cycle_daily_rates(
    samples: Sequence[UsageSample],
    current_cycle: Sequence[UsageSample],
    total_days: float,
) -> tuple[Optional[float], Optional[float]]:
    """Estimate user's historical daily burn rate mean & std from previous cycles."""
    prior_count = max(0, len(samples) - len(current_cycle))
    if prior_count < 2:
        return None, None
    prior_samples = samples[:prior_count]
    cycles = _split_cycles(prior_samples)
    rates: list[float] = []
    weights: list[float] = []
    for idx, cycle in enumerate(cycles):
        if not cycle:
            continue
        last = cycle[-1]
        first = cycle[0]
        peak_used = max(0.0, min(100.0, max(s.used_percent for s in cycle)))
        span_days = (last.recorded_at - first.recorded_at).total_seconds() / 86400.0
        elapsed_days: Optional[float] = None
        if last.resets_at is not None:
            rem_days = (last.resets_at - last.recorded_at).total_seconds() / 86400.0
            inferred = total_days - max(0.0, rem_days)
            if inferred > 0:
                elapsed_days = inferred
        eff_days = max(elapsed_days or 0.0, span_days)
        if eff_days < 0.5:
            continue
        daily_rate = peak_used / max(1.0, eff_days)
        # Newer prior cycles carry slightly higher weight.
        recency_weight = math.pow(0.75, len(cycles) - 1 - idx) * min(eff_days, total_days)
        rates.append(daily_rate)
        weights.append(max(0.1, recency_weight))

    if not rates:
        return None, None
    w_sum = sum(weights)
    mean = sum(w * r for w, r in zip(weights, rates)) / w_sum
    if len(rates) >= 2:
        var = sum(w * (r - mean) ** 2 for w, r in zip(weights, rates)) / w_sum
        return mean, math.sqrt(max(0.0, var))
    return mean, None


def _rolling_24h_usage(
    cycle_samples: Sequence[UsageSample],
    used: float,
    now: datetime,
    elapsed_hours: Optional[float],
) -> tuple[float, datetime]:
    """Compute usage accumulated in the rolling last 24h and when that active burn began."""
    pts: list[tuple[datetime, float]] = [
        (s.recorded_at, max(0.0, min(100.0, float(s.used_percent))))
        for s in cycle_samples
        if s.recorded_at <= now
    ]
    if not pts or pts[-1][0] < now:
        pts.append((now, used))

    if elapsed_hours is not None and elapsed_hours <= 24.0:
        # Entire reset cycle happened within the last 24 hours, starting from 0%.
        cycle_start = now - timedelta(hours=max(0.0, elapsed_hours))
        if pts[0][1] > 0.05 and pts[0][0] > cycle_start:
            pts.insert(0, (cycle_start, 0.0))
        active_start = now
        for (t0, u0), (t1, u1) in zip(pts, pts[1:]):
            if u1 - u0 >= 0.05:
                active_start = t0
                break
        return max(0.0, used), active_start

    cutoff = now - timedelta(hours=24.0)
    if pts[0][0] <= cutoff:
        u_cutoff = pts[0][1]
        for (t0, u0), (t1, u1) in zip(pts, pts[1:]):
            if t0 <= cutoff <= t1:
                span = (t1 - t0).total_seconds()
                if span > 0:
                    frac = (cutoff - t0).total_seconds() / span
                    u_cutoff = u0 + (u1 - u0) * frac
                else:
                    u_cutoff = u1
                break
    else:
        u_cutoff = pts[0][1]

    used_24h = max(0.0, used - u_cutoff)
    active_start = now
    if used_24h >= 0.05:
        for (t0, u0), (t1, u1) in zip(pts, pts[1:]):
            if t1 <= cutoff:
                continue
            seg_t = cutoff if t0 < cutoff else t0
            seg_u = u_cutoff if t0 < cutoff else u0
            if u1 - seg_u >= 0.05:
                active_start = seg_t
                break

    return used_24h, active_start


def _daily_bucket_std(
    cycle_samples: Sequence[UsageSample],
    used: float,
    now: datetime,
) -> Optional[float]:
    """Compute day-to-day usage std across observed 24h buckets in the current cycle."""
    pts: list[tuple[datetime, float]] = [
        (s.recorded_at, max(0.0, min(100.0, float(s.used_percent))))
        for s in cycle_samples
        if s.recorded_at <= now
    ]
    if not pts or pts[-1][0] < now:
        pts.append((now, used))
    total_span_hours = (pts[-1][0] - pts[0][0]).total_seconds() / 3600.0
    if total_span_hours < 36.0:
        return None

    def interp_at(target: datetime) -> float:
        if target <= pts[0][0]:
            return pts[0][1]
        if target >= pts[-1][0]:
            return pts[-1][1]
        for (t0, u0), (t1, u1) in zip(pts, pts[1:]):
            if t0 <= target <= t1:
                span = (t1 - t0).total_seconds()
                if span <= 0:
                    return u1
                return u0 + (u1 - u0) * ((target - t0).total_seconds() / span)
        return pts[-1][1]

    n_full_days = int(total_span_hours // 24.0)
    if n_full_days < 2:
        return None
    daily_deltas: list[float] = []
    for i in range(n_full_days):
        end_t = now - timedelta(hours=24.0 * i)
        start_t = end_t - timedelta(hours=24.0)
        daily_deltas.append(max(0.0, interp_at(end_t) - interp_at(start_t)))

    mean = sum(daily_deltas) / len(daily_deltas)
    var = sum((d - mean) ** 2 for d in daily_deltas) / len(daily_deltas)
    return math.sqrt(max(0.0, var))


def _interval_rates(
    samples: Sequence[UsageSample],
    max_gap_hours: float,
) -> list[tuple[datetime, float, float]]:
    """Return list of (end_time, dt_hours, rate_per_hour) for short/session windows."""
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
    """Compute burn rate, rolling 24h allowance warnings, Bayesian forecast, and chart points."""
    now = now or datetime.now(timezone.utc)
    used = max(0.0, min(100.0, float(window.used_percent)))
    remaining = max(0.0, 100.0 - used)
    length_hours = _infer_window_length_hours(window)
    is_long_window = length_hours > 24.0
    rate_unit = "day" if is_long_window else "hour"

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

    expected_used_now: Optional[float] = None
    pace_delta: Optional[float] = None
    if elapsed_hours is not None and length_hours > 0:
        expected_used_now = min(100.0, max(0.0, 100.0 * (elapsed_hours / length_hours)))
        pace_delta = expected_used_now - used

    cycle_samples = _current_cycle_samples(samples, window.resets_at)

    # Multi-day / Weekly fields
    used_last_24h: Optional[float] = None
    daily_budget_per_day: Optional[float] = None
    daily_budget_mode: Optional[str] = None
    daily_warning_level = "ok"
    burn_rate_per_day: Optional[float] = None

    hours_to_exhaustion: Optional[float] = None
    estimated_exhaustion_at: Optional[datetime] = None
    exhausts_before_reset = False
    sigma_total = 0.0

    if is_long_window:
        total_days = max(1.0, length_hours / 24.0)
        base_daily_budget = 100.0 / total_days
        elapsed_days = (elapsed_hours / 24.0) if elapsed_hours is not None else None
        remaining_days = (hours_until_reset / 24.0) if hours_until_reset is not None else None

        used_last_24h, active_start = _rolling_24h_usage(
            cycle_samples, used, now, elapsed_hours
        )

        # Day 1 (< 24h elapsed): fixed 14.3%/day budget.
        # Day 2+ (>= 24h elapsed): dynamic remaining allowance per remaining day.
        if elapsed_hours is None or elapsed_hours < 24.0:
            daily_budget_mode = "fixed"
            daily_budget_per_day = base_daily_budget
        else:
            daily_budget_mode = "dynamic"
            if hours_until_reset is not None and hours_until_reset > 0:
                if used_last_24h >= 0.05 and window.resets_at is not None:
                    days_at_start = max(
                        1.0,
                        (window.resets_at - active_start).total_seconds() / 86400.0,
                    )
                    pool_at_start = min(100.0, remaining + used_last_24h)
                    daily_budget_per_day = pool_at_start / days_at_start
                else:
                    daily_budget_per_day = remaining / max(1.0, hours_until_reset / 24.0)
            else:
                daily_budget_per_day = base_daily_budget

        if used >= 100.0:
            daily_warning_level = "depleted"
        elif daily_budget_per_day > 0 and used_last_24h >= daily_budget_per_day - 1e-6:
            daily_warning_level = "exceeded"
        elif (
            daily_budget_per_day > 0
            and used_last_24h >= 0.85 * daily_budget_per_day
            and used_last_24h >= 5.0
        ):
            daily_warning_level = "approaching"

        # Bayesian daily-rate forecast: treat Day 1 as 1 effective day (continuous at t = 24h)
        prior_mean, prior_std = _prior_cycle_daily_rates(samples, cycle_samples, total_days)
        d_eff = max(1.0, elapsed_days) if elapsed_days is not None else 1.0

        if used <= 0.05:
            d_obs = elapsed_days if elapsed_days is not None else 1.0
            if prior_mean is not None and prior_mean > 0.1:
                burn_rate_per_day = (PRIOR_WEIGHT_DAYS * prior_mean) / (
                    d_obs + PRIOR_WEIGHT_DAYS
                )
            else:
                burn_rate_per_day = 0.0
        else:
            cycle_day_rate = used / d_eff
            if elapsed_days is not None and elapsed_days >= 1.25:
                recent_w = min(0.35, (elapsed_days - 1.0) * 0.20)
                obs_day_rate = (
                    1.0 - recent_w
                ) * cycle_day_rate + recent_w * used_last_24h
            else:
                obs_day_rate = cycle_day_rate

            if prior_mean is not None:
                burn_rate_per_day = (
                    d_eff * obs_day_rate + PRIOR_WEIGHT_DAYS * prior_mean
                ) / (d_eff + PRIOR_WEIGHT_DAYS)
            else:
                burn_rate_per_day = obs_day_rate

        burn_rate = burn_rate_per_day / 24.0
        safe_pace = (
            (remaining / hours_until_reset)
            if (hours_until_reset is not None and hours_until_reset > 0)
            else None
        )

        rem_eff_days = (
            max(0.0, total_days - d_eff)
            if (elapsed_days is not None and elapsed_days < 1.0)
            else (remaining_days if remaining_days is not None else 0.0)
        )
        projected_used_at_reset = used + burn_rate_per_day * rem_eff_days

        if used >= 100.0:
            hours_to_exhaustion = 0.0
            estimated_exhaustion_at = now
            exhausts_before_reset = True
        elif burn_rate_per_day > 0.1:
            rest_offset_days = (
                max(0.0, remaining_days - rem_eff_days)
                if remaining_days is not None
                else 0.0
            )
            days_to_exhaust = rest_offset_days + (remaining / burn_rate_per_day)
            hours_to_exhaustion = days_to_exhaust * 24.0
            if hours_until_reset is not None:
                exhausts_before_reset = hours_to_exhaustion < hours_until_reset
                if hours_to_exhaustion <= hours_until_reset * 2.0:
                    estimated_exhaustion_at = now + timedelta(hours=hours_to_exhaustion)
            else:
                estimated_exhaustion_at = now + timedelta(hours=hours_to_exhaustion)

        # Predictive uncertainty over remaining effective days
        if used >= 100.0:
            probability = 100
            risk_level = "depleted"
        elif remaining_days is None or remaining_days <= 0:
            probability = 75 if used >= 85.0 else (40 if used >= 60.0 else 5)
            risk_level = (
                "high" if probability >= 70 else ("moderate" if probability >= 35 else "low")
            )
        elif used <= 0.05 and burn_rate_per_day <= 0.1:
            probability = 2
            risk_level = "low"
            sigma_total = 3.0
        else:
            cycle_std = _daily_bucket_std(cycle_samples, used, now)
            observed_stds = [s for s in (cycle_std, prior_std) if s is not None]
            raw_day_std = (
                sum(observed_stds) / len(observed_stds) if observed_stds else 0.0
            )
            min_day_std = max(3.5, 0.32 * max(burn_rate_per_day, base_daily_budget * 0.5))
            sigma_day = max(raw_day_std, min_day_std)
            k_eff = PRIOR_WEIGHT_DAYS if prior_mean is not None else 0.75
            sigma_total = sigma_day * math.sqrt(
                max(0.02, rem_eff_days + (rem_eff_days ** 2) / (d_eff + k_eff))
            )
            expected_burn = burn_rate_per_day * rem_eff_days
            z_score = (expected_burn - remaining) / max(1.0, sigma_total)
            probability = int(max(1, min(99, round(_normal_cdf(z_score) * 100.0))))
            if probability >= 70:
                risk_level = "high"
            elif probability >= 35:
                risk_level = "moderate"
            else:
                risk_level = "low"

    else:
        # Short / Session window (<= 24h): continuous active EWMA in %/hour
        max_gap_hours = 12.0
        cycle_intervals = _interval_rates(cycle_samples, max_gap_hours)
        all_intervals = _interval_rates(samples, max_gap_hours)

        window_avg_rate: Optional[float] = None
        if elapsed_hours is not None and elapsed_hours >= 0.05 and used > 0:
            window_avg_rate = used / elapsed_hours

        half_life_hours = 1.5
        observed_mean: Optional[float] = None
        observed_std: Optional[float] = None
        active_intervals = cycle_intervals if len(cycle_intervals) >= 2 else all_intervals
        if active_intervals:
            weights: list[float] = []
            values: list[float] = []
            for end_time, dt_hours, rate in active_intervals:
                age_hours = max(0.0, (now - end_time).total_seconds() / 3600.0)
                decay = math.pow(0.5, age_hours / half_life_hours)
                weights.append(max(1e-4, dt_hours * decay))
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

        if observed_mean is not None and window_avg_rate is not None:
            history_weight = min(0.75, len(cycle_intervals) / 8.0)
            burn_rate = (
                history_weight * observed_mean + (1.0 - history_weight) * window_avg_rate
            )
        elif observed_mean is not None:
            burn_rate = observed_mean
        elif window_avg_rate is not None:
            burn_rate = window_avg_rate
        else:
            burn_rate = 0.0

        safe_pace = (
            (remaining / hours_until_reset)
            if (hours_until_reset is not None and hours_until_reset > 0)
            else None
        )
        projected_used_at_reset = (
            (used + burn_rate * hours_until_reset)
            if (hours_until_reset is not None and hours_until_reset > 0)
            else used
        )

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

        if used >= 100.0:
            probability = 100
            risk_level = "depleted"
        elif hours_until_reset is None or hours_until_reset <= 0:
            probability = 75 if used >= 85.0 else (40 if used >= 60.0 else 5)
            risk_level = (
                "high" if probability >= 70 else ("moderate" if probability >= 35 else "low")
            )
        elif used <= 0.01 and burn_rate <= 0.01:
            probability = 2
            risk_level = "low"
            sigma_total = 4.0
        else:
            expected_burn = burn_rate * hours_until_reset
            if observed_std is not None and len(active_intervals) >= 2:
                rate_floor = 0.35 * max(burn_rate, safe_pace or 0.0, 1.0)
                sigma_rate = max(observed_std, rate_floor)
                sigma_total = sigma_rate * math.sqrt(
                    hours_until_reset * min(hours_until_reset, 1.0)
                )
                sigma_total = max(sigma_total, 4.0)
            else:
                sigma_total = max(0.35 * max(expected_burn, remaining * 0.5), 6.0)

            z_score = (expected_burn - remaining) / sigma_total
            probability = int(max(1, min(99, round(_normal_cdf(z_score) * 100.0))))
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
        "rate_unit": rate_unit,
        "burn_rate_per_hour": round(burn_rate, 2),
        "burn_rate_per_day": (
            round(burn_rate_per_day, 1) if burn_rate_per_day is not None else None
        ),
        "safe_pace_per_hour": round(safe_pace, 2) if safe_pace is not None else None,
        "daily_budget_per_day": (
            round(daily_budget_per_day, 1) if daily_budget_per_day is not None else None
        ),
        "daily_budget_mode": daily_budget_mode,
        "used_last_24h": round(used_last_24h, 1) if used_last_24h is not None else None,
        "daily_warning_level": daily_warning_level,
        "expected_used_now": (
            round(expected_used_now, 1) if expected_used_now is not None else None
        ),
        "pace_delta": round(pace_delta, 1) if pace_delta is not None else None,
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

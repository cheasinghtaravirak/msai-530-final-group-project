"""Forecast methods for one daily-units series (design doc §9.2). Pure functions, no database.

A series is a list of daily units, oldest first, ending on the data cutoff, with 0 for days
without sales. Every method returns `horizon` non-negative floats for the days after it.
"""

import statistics
import warnings

import numpy as np
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from statsmodels.tsa.holtwinters import ExponentialSmoothing

HOLT_WINTERS_MIN_DAYS = 56  # 8 weeks
WEEKDAY_AVG_MIN_DAYS = 14  # 2 weeks
BAND_Z = 1.28  # 80% band
ERROR_WINDOW = 28


def method_for(history_days: int) -> str:
    if history_days >= HOLT_WINTERS_MIN_DAYS:
        return "HOLT_WINTERS"
    if history_days >= WEEKDAY_AVG_MIN_DAYS:
        return "WEEKDAY_AVG"
    return "FALLBACK"


def weekday_avg(series: list[float], horizon: int) -> list[float]:
    """Average of the same weekday over the last 4 weeks (or as many as there are)."""
    out = []
    for step in range(1, horizon + 1):
        target = len(series) + step - 1
        # Same weekday as the target day: every 7th day counting back, only days we have.
        same_day = [series[i] for i in range(target - 7, -1, -7) if i < len(series)][:4]
        out.append(statistics.fmean(same_day) if same_day else 0.0)
    return out


def holt_winters(series: list[float], horizon: int) -> list[float]:
    """Additive Holt-Winters with weekly seasonality. Falls back to the weekday average if the fit fails."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            fit = ExponentialSmoothing(series, trend="add", damped_trend=True, seasonal="add", seasonal_periods=7).fit()
        return [max(0.0, float(v)) for v in fit.forecast(horizon)]
    except (ValueError, np.linalg.LinAlgError):
        return weekday_avg(series, horizon)


def forecast(method: str, series: list[float], horizon: int, fallback_level: float = 0.0) -> list[float]:
    if method == "HOLT_WINTERS":
        return holt_winters(series, horizon)
    if method == "WEEKDAY_AVG":
        return weekday_avg(series, horizon)
    return [fallback_level] * horizon


def sigma(method: str, series: list[float], fallback_level: float = 0.0) -> float:
    """Std dev of one-step-ahead errors over the last 28 days, for the low/high band.

    ponytail: one-step errors from the cheap weekday-average rule for every method, so σ
    costs no extra Holt-Winters fits; switch to the method's own residuals if bands look off.
    """
    if method == "FALLBACK" or len(series) < 8:
        return fallback_level * 0.5  # no history to measure error on: a wide, fixed band
    start = max(7, len(series) - ERROR_WINDOW)
    errors = [series[i] - weekday_avg(series[:i], 1)[0] for i in range(start, len(series))]
    return statistics.pstdev(errors) if len(errors) > 1 else 0.0


def band(mid: list[float], sd: float) -> list[tuple[float, float, float]]:
    """(low, mid, high) per day, with low >= 0 and low <= mid <= high."""
    return [(max(0.0, m - BAND_Z * sd), m, m + BAND_Z * sd) for m in mid]


def wape(actual: list[float], predicted: list[float]) -> float | None:
    """Σ|actual − forecast| / Σ actual, or None when nothing was sold."""
    total = sum(actual)
    if total <= 0:
        return None
    return sum(abs(a - p) for a, p in zip(actual, predicted, strict=True)) / total


def weekly_totals(days: list[float]) -> list[float]:
    """Sum consecutive 7-day blocks (a horizon of 14 days gives 2 weeks)."""
    return [sum(days[i : i + 7]) for i in range(0, len(days), 7)]


def same_weekday_last_week(series: list[float], horizon: int) -> list[float]:
    """The naive baseline: each day repeats the same weekday of the last full week."""
    last_week = series[-7:]
    return [last_week[i % 7] for i in range(horizon)] if len(last_week) == 7 else [0.0] * horizon

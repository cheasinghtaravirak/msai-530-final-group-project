"""J3 forecast_nightly (design doc §8.2, §9.2): a 14-day forecast per branch and SKU.

Reads `agg_sales_daily` (built by J2), writes one `forecast_run` and its `demand_forecast` rows.
WAPE is a backtest inside the run: refit with the last 14 days held out and score them, next to
the "same weekday last week" baseline. So the very first run already has a score to show. It is
scored on weekly totals per SKU, the grain reorders use (demand over lead time): most SKUs sell
about one unit a day, so a daily score mostly measures which day a sale happened to fall on.
"""

import logging
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from reporting.models import AggSalesDaily, DimBranch, DimProduct

from . import engine
from .models import DemandForecast, ForecastRun

log = logging.getLogger(__name__)

HORIZON = 14
HISTORY_DAYS = 182  # about 6 months
FALLBACK_WINDOW = 28
CENT = Decimal("0.01")


def load_series(first: date, cutoff: date) -> dict[tuple[str, str], list[float]]:
    """Daily units per (branch, sku), zero-filled, starting at the series' first sale."""
    by_series: dict[tuple[str, str], dict[date, int]] = defaultdict(dict)
    rows = AggSalesDaily.objects.filter(sale_date__range=(first, cutoff)).values_list(
        "branch_id", "sku", "sale_date", "units"
    )
    for branch_id, sku, day, units in rows.iterator():
        by_series[(branch_id, sku)][day] = units
    series = {}
    for key, days in by_series.items():
        start = min(days)
        # Net units can dip below 0 on a day with more refunds than sales; demand can't.
        series[key] = [max(0.0, float(days.get(start + timedelta(n), 0))) for n in range((cutoff - start).days + 1)]
    return series


def fallback_levels(series: dict[tuple[str, str], list[float]]) -> dict[tuple[str, str], float]:
    """Average daily units per SKU for each (region, category) over the last 28 days (§9.2 rule 3)."""
    region = dict(DimBranch.objects.values_list("branch_id", "region"))
    category = dict(DimProduct.objects.values_list("sku", "category_id"))
    per_group: dict[tuple, list[float]] = defaultdict(list)
    for (branch_id, sku), units in series.items():
        per_group[(region.get(branch_id), category.get(sku))].append(statistics.fmean(units[-FALLBACK_WINDOW:]))
    group_mean = {group: statistics.fmean(levels) for group, levels in per_group.items()}
    return {(branch_id, sku): group_mean[(region.get(branch_id), category.get(sku))] for branch_id, sku in series}


def to_units(value: float) -> Decimal:
    return Decimal(value).quantize(CENT)


def run_forecast(today: date | None = None) -> str:
    cutoff = (today or timezone.localdate()) - timedelta(days=1)
    run = ForecastRun.objects.create(method=ForecastRun.Method.FALLBACK, data_cutoff=cutoff, horizon_days=HORIZON)
    try:
        return _fill(run, cutoff)
    except Exception:
        run.status, run.finished_at = ForecastRun.Status.FAILED, timezone.now()
        run.save(update_fields=["status", "finished_at"])
        raise


def _fill(run: ForecastRun, cutoff: date) -> str:
    series = load_series(cutoff - timedelta(days=HISTORY_DAYS - 1), cutoff)
    levels = fallback_levels(series)
    rows, methods = [], Counter()
    actual, predicted, baseline = [], [], []

    for (branch_id, sku), units in series.items():
        method = engine.method_for(len(units))
        methods[method] += 1
        mid = engine.forecast(method, units, HORIZON, levels[(branch_id, sku)])
        sd = engine.sigma(method, units, levels[(branch_id, sku)])
        for n, (low, m, high) in enumerate(engine.band(mid, sd), 1):
            rows.append(
                DemandForecast(
                    run=run,
                    branch_id=branch_id,
                    sku=sku,
                    target_date=cutoff + timedelta(days=n),
                    method=method,
                    units_low=to_units(low),
                    units_mid=to_units(m),
                    units_high=to_units(high),
                )
            )

        # Backtest: hold out the last HORIZON days, only where enough history is left to fit on.
        train, held_out = units[:-HORIZON], units[-HORIZON:]
        if len(train) >= engine.WEEKDAY_AVG_MIN_DAYS:
            actual += engine.weekly_totals(held_out)
            predicted += engine.weekly_totals(engine.forecast(engine.method_for(len(train)), train, HORIZON))
            baseline += engine.weekly_totals(engine.same_weekday_last_week(train, HORIZON))

    wape, baseline_wape = engine.wape(actual, predicted), engine.wape(actual, baseline)
    with transaction.atomic():
        DemandForecast.objects.bulk_create(rows, batch_size=2000)
        run.method = methods.most_common(1)[0][0] if methods else ForecastRun.Method.FALLBACK
        run.wape = None if wape is None else Decimal(wape).quantize(Decimal("0.0001"))
        run.baseline_wape = None if baseline_wape is None else Decimal(baseline_wape).quantize(Decimal("0.0001"))
        run.status, run.finished_at = ForecastRun.Status.DONE, timezone.now()
        run.save()

    counts = ", ".join(f"{m} {n}" for m, n in sorted(methods.items()))
    score = f"WAPE {run.wape} vs baseline {run.baseline_wape}" if wape is not None else "no WAPE (no backtest data)"
    message = f"{len(series)} series to {cutoff + timedelta(days=HORIZON)} ({counts or 'none'}); {score}"
    log.info("Forecast run %s: %s", run.run_id, message)
    return message

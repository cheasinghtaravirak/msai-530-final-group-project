"""J4 anomaly_check (design doc §8.2): flag branch + SKU pairs that sold below `units_low` two days in a row.

Each day is judged against the forecast made before that day's sales were known (data_cutoff < day),
the run the briefing uses too. A day without sales rows counts as 0 units. A forecast with units_low 0
expects nothing, so selling nothing is never an alert.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from reporting.models import AggSalesDaily, DimBranch

from .models import DemandForecast, ForecastRun, SalesAnomaly

MIN_DAYS = 2
MAX_DAYS = 7  # how far back days_below counts

Pair = tuple[str, str]  # (branch_id, sku)


def run_before(day: date) -> ForecastRun | None:
    return (
        ForecastRun.objects.filter(status=ForecastRun.Status.DONE, data_cutoff__lt=day)
        .order_by("-data_cutoff", "-finished_at")
        .first()
    )


def below_on(day: date, closed: list[str]) -> tuple[ForecastRun | None, dict[Pair, tuple[int, Decimal]]]:
    """The run judging `day` and the pairs that sold below its low band: {pair: (units sold, units_low)}."""
    run = run_before(day)
    if run is None:
        return None, {}
    lows = DemandForecast.objects.filter(run=run, target_date=day, units_low__gt=0).exclude(branch_id__in=closed)
    sold = {
        (b, sku): max(0, units)  # net units dip below 0 on a day of refunds
        for b, sku, units in AggSalesDaily.objects.filter(sale_date=day).values_list("branch_id", "sku", "units")
    }
    below = {}
    for b, sku, low in lows.values_list("branch_id", "sku", "units_low"):
        if (units := sold.get((b, sku), 0)) < low:
            below[(b, sku)] = (units, low)
    return run, below


def run_anomaly_check(today: date | None = None) -> str:
    day = (today or timezone.localdate()) - timedelta(days=1)
    closed = list(DimBranch.objects.filter(status="CLOSED").values_list("branch_id", flat=True))
    run, latest = below_on(day, closed)
    streak = dict.fromkeys(latest, 1)
    alive = set(latest)
    for back in range(1, MAX_DAYS):
        if not alive:
            break
        alive &= below_on(day - timedelta(days=back), closed)[1].keys()
        for pair in alive:
            streak[pair] += 1
    flagged = {pair: n for pair, n in streak.items() if n >= MIN_DAYS}

    with transaction.atomic():
        # Keyed without the run: a rerun after a new forecast must not raise a second alert for the same day.
        existing = {(a.branch_id, a.sku): a for a in SalesAnomaly.objects.filter(sale_date=day)}
        new, refreshed = [], []
        for (branch_id, sku), days_below in flagged.items():
            actual, low = latest[(branch_id, sku)]
            if (alert := existing.get((branch_id, sku))) is None:
                new.append(
                    SalesAnomaly(
                        branch_id=branch_id,
                        sku=sku,
                        sale_date=day,
                        run=run,
                        actual_units=actual,
                        expected_low=low,
                        days_below=days_below,
                    )
                )
            elif alert.status == SalesAnomaly.Status.OPEN:  # a manager's CHECKED or DISMISSED stays
                alert.run, alert.actual_units, alert.expected_low, alert.days_below = run, actual, low, days_below
                refreshed.append(alert)
        SalesAnomaly.objects.bulk_create(new, ignore_conflicts=True)
        SalesAnomaly.objects.bulk_update(refreshed, ["run", "actual_units", "expected_low", "days_below"])

    return f"{len(flagged)} alerts for {day} ({len(new)} new)"

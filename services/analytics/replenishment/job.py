"""J5 replenishment_run (design doc §9.3, §11.2): reorder suggestions from the latest forecast.

For every branch and SKU in the forecast, with the SKU's preferred supplier terms:

    D      = Σ units_mid over the next (lead_time_days + review_days) days
    safety = z × σ × √(lead_time_days + review_days)
    need   = D + safety − on_hand − on_order
    qty    = 0 if need ≤ 0, else max(min_order_qty, need rounded up to the pack size)

All PENDING suggestions are expired first, so each run replaces the previous run's list.
If there is no finished forecast from the last 2 days, the 28-day average daily demand is used
instead and the suggestions are stored without a run (`fallback` in the API).
Transfers between branches are deferred (API.md), so every suggestion is a REORDER.
"""

import logging
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from forecasting.engine import BAND_Z
from forecasting.job import load_series
from forecasting.models import DemandForecast, ForecastRun
from reporting.models import DimBranch, DimProduct, StockCurrent

from .models import Recommendation, StockPolicy, SupplierTerms

log = logging.getLogger(__name__)

MAX_FORECAST_AGE_DAYS = 2
FALLBACK_WINDOW = 28
DEFAULT_SERVICE_LEVEL = Decimal("0.950")
DEFAULT_REVIEW_DAYS = 1


@dataclass
class Suggestion:
    qty: int
    demand: float
    safety: float


def suggest(
    daily_mid: list[float],
    sigma_day: float,
    days: int,
    service_level: float,
    on_hand: int,
    on_order: int,
    pack_size: int,
    min_order_qty: int,
) -> Suggestion:
    """The §9.3 formula for one branch and SKU. `daily_mid` starts today; only `days` of it are used."""
    demand = sum(daily_mid[:days])
    z = statistics.NormalDist().inv_cdf(service_level)
    safety = z * sigma_day * math.sqrt(days)
    need = demand + safety - on_hand - on_order
    if need <= 0:
        return Suggestion(0, demand, safety)
    packs = math.ceil(need / pack_size - 1e-9)  # 1e-9: 24.0000001 units must not become 2 packs
    return Suggestion(max(min_order_qty, packs * pack_size), demand, safety)


def forecast_inputs(today: date) -> tuple[ForecastRun | None, dict[tuple[str, str], tuple[list[float], float]]]:
    """(run, {(branch, sku): (daily units_mid from today, σ per day)}) from the latest usable run."""
    run = (
        ForecastRun.objects.filter(
            status=ForecastRun.Status.DONE,
            data_cutoff__range=(today - timedelta(days=MAX_FORECAST_AGE_DAYS + 1), today - timedelta(days=1)),
        )
        .order_by("-data_cutoff", "-finished_at")
        .first()
    )
    if run is None:
        return None, fallback_inputs(today)
    inputs: dict[tuple[str, str], tuple[list[float], float]] = {}
    rows = (
        DemandForecast.objects.filter(run=run, target_date__gte=today)
        .order_by("branch_id", "sku", "target_date")
        .values_list("branch_id", "sku", "units_mid", "units_high")
    )
    for branch_id, sku, mid, high in rows.iterator():
        daily, _ = inputs.setdefault((branch_id, sku), ([], float(high - mid) / BAND_Z))
        daily.append(float(mid))
    return run, inputs


def fallback_inputs(today: date) -> dict[tuple[str, str], tuple[list[float], float]]:
    """§11.2: no recent forecast, so use the 28-day average and its spread as a flat forecast."""
    cutoff = today - timedelta(days=1)
    series = load_series(cutoff - timedelta(days=FALLBACK_WINDOW - 1), cutoff)
    return {
        key: ([statistics.fmean(units)] * FALLBACK_WINDOW, statistics.pstdev(units)) for key, units in series.items()
    }


def run_replenishment(today: date | None = None) -> str:
    today = today or timezone.localdate()
    run, inputs = forecast_inputs(today)
    terms = {t.sku: t for t in SupplierTerms.objects.all()}
    category = dict(DimProduct.objects.values_list("sku", "category_id"))
    policies = {(p.branch_id, p.category_id): p for p in StockPolicy.objects.all()}
    stock = {(s.branch_id, s.sku): s for s in StockCurrent.objects.all()}
    closed = set(DimBranch.objects.filter(status="CLOSED").values_list("branch_id", flat=True))

    new, skipped = [], defaultdict(int)
    for (branch_id, sku), (daily_mid, sigma_day) in inputs.items():
        if branch_id in closed:
            skipped["branch closed"] += 1
            continue
        term = terms.get(sku)
        if term is None:
            skipped["no supplier"] += 1
            continue
        policy = policies.get((branch_id, category.get(sku)))
        service_level = policy.service_level if policy else DEFAULT_SERVICE_LEVEL
        days = term.lead_time_days + (policy.review_days if policy else DEFAULT_REVIEW_DAYS)
        current = stock.get((branch_id, sku))
        on_hand, on_order = (current.on_hand, current.on_order) if current else (0, 0)

        s = suggest(
            daily_mid, sigma_day, days, float(service_level), on_hand, on_order, term.pack_size, term.min_order_qty
        )
        if s.qty == 0:
            continue
        new.append(
            Recommendation(
                run=run,
                branch_id=branch_id,
                sku=sku,
                type=Recommendation.Type.REORDER,
                suggested_qty=s.qty,
                supplier_id=term.supplier_id,
                reason=(
                    f"{days}d demand {s.demand:.1f}, safety {s.safety:.1f}, on hand {on_hand}, "
                    f"on order {on_order}, pack {term.pack_size}"
                    + (" (28-day average: no recent forecast)" if run is None else "")
                ),
                inputs={
                    "days_covered": days,
                    "lead_time_days": term.lead_time_days,
                    "demand_units": round(s.demand, 1),
                    "safety_units": round(s.safety, 1),
                    "on_hand": on_hand,
                    "on_order": on_order,
                    "pack_size": term.pack_size,
                    "min_order_qty": term.min_order_qty,
                    "suggested_qty": s.qty,
                    "fallback": run is None,
                },
            )
        )

    with transaction.atomic():
        expired = Recommendation.objects.filter(status=Recommendation.Status.PENDING).update(
            status=Recommendation.Status.EXPIRED
        )
        Recommendation.objects.bulk_create(new, batch_size=2000)

    source = f"forecast {run.data_cutoff}" if run else "FALLBACK 28-day average"
    skips = "".join(f", {n} skipped ({why})" for why, n in skipped.items())
    message = f"{len(new)} reorder suggestions from {source} ({expired} expired{skips})"
    log.info("Replenishment: %s", message)
    return message

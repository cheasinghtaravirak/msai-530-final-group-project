import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from forecasting.models import DemandForecast, ForecastRun
from replenishment.job import run_replenishment, suggest
from replenishment.models import Recommendation, SupplierTerms
from reporting.models import AggSalesDaily, StockCurrent

BRANCH = "BR-9901"
LOW, ENOUGH, NO_SUPPLIER = "TEST-LOW", "TEST-ENOUGH", "TEST-NOSUP"
TODAY = date(2026, 3, 10)


def test_no_order_when_stock_covers_demand_and_safety():
    assert suggest([2.0] * 14, 1.0, 5, 0.95, on_hand=20, on_order=0, pack_size=12, min_order_qty=12).qty == 0


def test_need_is_rounded_up_to_the_pack_and_counts_stock_on_order():
    # D = 5 x 4 = 20, safety = 1.645 x 1 x sqrt(5) = 3.7, need = 23.7 - 6 - 0 -> 2 packs of 12
    s = suggest([4.0] * 14, 1.0, 5, 0.95, on_hand=6, on_order=0, pack_size=12, min_order_qty=12)
    assert (s.qty, round(s.demand, 1), round(s.safety, 1)) == (24, 20.0, 3.7)
    assert suggest([4.0] * 14, 1.0, 5, 0.95, on_hand=6, on_order=12, pack_size=12, min_order_qty=12).qty == 12


def test_min_order_qty_wins_over_a_small_need():
    assert suggest([1.0] * 14, 0.0, 2, 0.95, on_hand=0, on_order=0, pack_size=1, min_order_qty=10).qty == 10


def setup_branch(units_mid):
    for sku in (LOW, ENOUGH):
        SupplierTerms.objects.create(
            sku=sku, supplier_id=uuid.uuid4(), lead_time_days=4, pack_size=12, min_order_qty=12
        )
    StockCurrent.objects.create(branch_id=BRANCH, sku=LOW, on_hand=2, on_order=0, version=1)
    StockCurrent.objects.create(branch_id=BRANCH, sku=ENOUGH, on_hand=500, on_order=0, version=1)
    run = ForecastRun.objects.create(method="WEEKDAY_AVG", data_cutoff=TODAY - timedelta(days=1), status="DONE")
    DemandForecast.objects.bulk_create(
        DemandForecast(
            run=run,
            branch_id=BRANCH,
            sku=sku,
            target_date=TODAY + timedelta(days=n),
            method="WEEKDAY_AVG",
            units_low=Decimal(units_mid) - 1,
            units_mid=Decimal(units_mid),
            units_high=Decimal(units_mid) + Decimal("1.28"),  # sigma 1 per day
        )
        for sku in (LOW, ENOUGH, NO_SUPPLIER)
        for n in range(14)
    )
    return run


@pytest.mark.django_db
def test_run_suggests_reorders_from_the_latest_forecast_and_expires_old_ones():
    run = setup_branch("4.00")
    old = Recommendation.objects.create(
        run=run, branch_id=BRANCH, sku=LOW, type="REORDER", suggested_qty=1, supplier_id=uuid.uuid4(), reason="old"
    )

    message = run_replenishment(TODAY)

    pending = Recommendation.objects.filter(branch_id=BRANCH, status="PENDING")
    assert [(r.sku, r.suggested_qty, r.run_id) for r in pending] == [(LOW, 24, run.run_id)]
    assert pending[0].reason == "5d demand 20.0, safety 3.7, on hand 2, on order 0, pack 12"
    old.refresh_from_db()
    assert old.status == "EXPIRED"
    assert "skipped (no supplier)" in message


@pytest.mark.django_db
def test_without_a_recent_forecast_the_28_day_average_is_used():
    run = setup_branch("4.00")
    run.data_cutoff = TODAY - timedelta(days=5)  # too old
    run.save()
    first = TODAY - timedelta(days=28)
    AggSalesDaily.objects.bulk_create(
        AggSalesDaily(branch_id=BRANCH, sku=LOW, sale_date=first + timedelta(days=n), units=4, revenue=4, order_count=4)
        for n in range(28)
    )

    message = run_replenishment(TODAY)

    rec = Recommendation.objects.get(branch_id=BRANCH, status="PENDING")
    assert (rec.sku, rec.run_id, rec.suggested_qty) == (LOW, None, 24)  # D 20, safety 0, need 18 -> 2 packs
    assert "28-day average" in rec.reason and "FALLBACK" in message

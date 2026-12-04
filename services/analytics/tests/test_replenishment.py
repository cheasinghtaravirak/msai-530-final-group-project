import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from forecasting.models import DemandForecast, ForecastRun
from replenishment.job import run_replenishment, suggest
from replenishment.models import Recommendation, SupplierTerms
from reporting.models import AggSalesDaily, DimBranch, StockCurrent
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, CASHIER, TokenUser
from retail_common.models import Outbox

BRANCH, OTHER_BRANCH = "BR-9901", "BR-9902"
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


def client_for(role, branch_id=BRANCH):
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": role, "branch_id": branch_id}]))
    return client


def pending(sku=LOW, branch_id=BRANCH, qty=24):
    return Recommendation.objects.create(
        branch_id=branch_id, sku=sku, type="REORDER", suggested_qty=qty, supplier_id=uuid.uuid4(), reason="r"
    )


@pytest.mark.django_db
def test_list_shows_only_the_managers_branches():
    mine, _ = pending(), pending(branch_id=OTHER_BRANCH)

    body = client_for(BRANCH_MANAGER).get("/recommendations").json()

    assert [r["recommendation_id"] for r in body["results"]] == [str(mine.recommendation_id)]
    assert body["results"][0]["fallback"] is True  # no run
    assert client_for(BRANCH_MANAGER).get("/recommendations", {"branch_id": OTHER_BRANCH}).status_code == 403


@pytest.mark.django_db
def test_edited_decision_publishes_the_final_qty_once():
    rec = pending()
    manager = client_for(BRANCH_MANAGER)
    url = f"/recommendations/{rec.recommendation_id}/decision"

    response = manager.post(url, {"outcome": "EDITED", "final_qty": 36, "note": "Promo"}, format="json")

    assert response.status_code == 201 and response.json()["final_qty"] == 36
    rec.refresh_from_db()
    assert rec.status == "EDITED"
    event = Outbox.objects.get(event_type="replenishment.approved", key=str(rec.recommendation_id))
    assert event.envelope["payload"] | {"approved_by": "x", "approved_at": "x"} == {
        "recommendation_id": str(rec.recommendation_id),
        "type": "REORDER",
        "branch_id": BRANCH,
        "sku": LOW,
        "qty": 36,
        "supplier_id": str(rec.supplier_id),
        "source_branch_id": None,
        "approved_by": "x",
        "approved_at": "x",
    }
    again = manager.post(url, {"outcome": "APPROVED"}, format="json")
    assert again.status_code == 409 and again.json()["error"]["code"] == "ALREADY_DECIDED"


@pytest.mark.django_db
def test_reject_publishes_nothing_and_bad_decisions_are_refused():
    rec = pending()
    url = f"/recommendations/{rec.recommendation_id}/decision"
    manager = client_for(BRANCH_MANAGER)

    assert manager.post(url, {"outcome": "EDITED"}, format="json").status_code == 400
    assert manager.post(url, {"outcome": "APPROVED", "final_qty": 5}, format="json").status_code == 400
    assert client_for(BRANCH_MANAGER, OTHER_BRANCH).post(url, {"outcome": "REJECTED"}, format="json").status_code == 403
    assert client_for(CASHIER).post(url, {"outcome": "REJECTED"}, format="json").status_code == 403
    assert manager.post(url, {"outcome": "REJECTED"}, format="json").json()["final_qty"] == 0
    assert not Outbox.objects.filter(key=str(rec.recommendation_id)).exists()


@pytest.mark.django_db
def test_a_closed_branch_gets_no_suggestions():
    setup_branch("4.00")
    DimBranch.objects.create(branch_id=BRANCH, name="Closed", region="Test", status="CLOSED")

    message = run_replenishment(TODAY)

    assert not Recommendation.objects.filter(branch_id=BRANCH, status="PENDING").exists()
    assert "skipped (branch closed)" in message


@pytest.mark.django_db
def test_an_edited_quantity_must_fit_the_suppliers_pack_and_minimum():
    SupplierTerms.objects.create(sku=LOW, supplier_id=uuid.uuid4(), lead_time_days=4, pack_size=12, min_order_qty=24)
    rec = pending()
    url = f"/recommendations/{rec.recommendation_id}/decision"
    manager = client_for(BRANCH_MANAGER)

    loose = manager.post(url, {"outcome": "EDITED", "final_qty": 30}, format="json")
    too_few = manager.post(url, {"outcome": "EDITED", "final_qty": 12}, format="json")
    too_many = manager.post(url, {"outcome": "EDITED", "final_qty": 100_008}, format="json")

    for refused in (loose, too_few, too_many):
        assert refused.status_code == 400
        assert "final_qty" in refused.json()["error"]["details"]
    assert loose.json()["error"]["message"] == "Order in packs of 12"
    assert too_few.json()["error"]["message"] == "The supplier's minimum order is 24"
    assert manager.post(url, {"outcome": "EDITED", "final_qty": 36}, format="json").status_code == 201


@pytest.mark.django_db
def test_a_closed_branch_cannot_order_but_can_reject():
    DimBranch.objects.create(branch_id=BRANCH, name="Closed", region="Test", status="CLOSED")
    approve, edit, reject = pending(sku="TEST-A"), pending(sku="TEST-B"), pending(sku="TEST-C")
    manager = client_for(BRANCH_MANAGER)

    def decide(rec, body):
        return manager.post(f"/recommendations/{rec.recommendation_id}/decision", body, format="json")

    for refused in (decide(approve, {"outcome": "APPROVED"}), decide(edit, {"outcome": "EDITED", "final_qty": 36})):
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "BRANCH_CLOSED"
    assert decide(reject, {"outcome": "REJECTED"}).status_code == 201
    keys = [str(rec.recommendation_id) for rec in (approve, edit, reject)]
    assert not Outbox.objects.filter(event_type="replenishment.approved", key__in=keys).exists()

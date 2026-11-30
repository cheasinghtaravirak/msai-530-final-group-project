import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from forecasting.anomalies import run_anomaly_check
from forecasting.models import DemandForecast, ForecastRun, SalesAnomaly
from insights import analyst
from jobs import registry
from reporting.models import AggSalesDaily, DimProduct
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, CASHIER, HQ_ADMIN, TokenUser

BRANCH, OTHER_BRANCH = "BR-9901", "BR-9902"
SKU = "TEST-COLA"
TODAY = date(2026, 3, 10)
D1, D2 = TODAY - timedelta(days=1), TODAY - timedelta(days=2)


def forecast(lows, pairs=((BRANCH, SKU),), cutoff=TODAY - timedelta(days=10)):
    """One finished run, made before every day in `lows` ({day: units_low}), for each (branch, sku) in `pairs`."""
    run = ForecastRun.objects.create(method="WEEKDAY_AVG", data_cutoff=cutoff, status="DONE")
    DemandForecast.objects.bulk_create(
        DemandForecast(
            run=run, branch_id=branch_id, sku=sku, target_date=day, method="WEEKDAY_AVG",
            units_low=Decimal(low), units_mid=Decimal(low) + 2, units_high=Decimal(low) + 4,
        )
        for branch_id, sku in pairs
        for day, low in lows.items()
    )  # fmt: skip
    return run


def sold(units_by_day):
    AggSalesDaily.objects.bulk_create(
        AggSalesDaily(branch_id=BRANCH, sku=SKU, sale_date=day, units=u, revenue=u, order_count=u)
        for day, u in units_by_day.items()
    )


def alerts():
    return list(SalesAnomaly.objects.filter(branch_id__in=(BRANCH, OTHER_BRANCH)))


@pytest.mark.django_db
def test_two_days_below_the_low_band_raise_one_open_alert_and_a_missing_row_is_zero():
    run = forecast({D2: "5.00", D1: "4.50"})
    sold({D2: 2})  # nothing sold on D1: no row

    message = run_anomaly_check(TODAY)

    [alert] = alerts()
    assert (alert.sale_date, alert.run_id, alert.status) == (D1, run.run_id, "OPEN")
    assert (alert.actual_units, alert.expected_low, alert.days_below) == (0, Decimal("4.50"), 2)
    assert f"for {D1}" in message and "1 new" in message


@pytest.mark.django_db
def test_one_day_below_or_a_zero_low_band_raises_nothing():
    forecast({D2: "5.00", D1: "5.00"})
    sold({D2: 6, D1: 1})  # below only on D1
    forecast({D2: "0.00", D1: "0.00"}, pairs=[(BRANCH, "TEST-SLOW")])  # nothing expected, nothing sold

    run_anomaly_check(TODAY)

    assert alerts() == []


@pytest.mark.django_db
def test_a_four_day_slump_reports_four_days_below():
    days = [TODAY - timedelta(days=n) for n in range(1, 7)]  # D1 back to D6
    forecast(dict.fromkeys(days, "5.00"))
    sold({days[4]: 9, days[5]: 9} | dict.fromkeys(days[:4], 1))

    run_anomaly_check(TODAY)

    assert [a.days_below for a in alerts()] == [4]


@pytest.mark.django_db
def test_rerunning_does_not_duplicate_or_reopen_a_dismissed_alert():
    pairs = [(BRANCH, SKU), (BRANCH, "TEST-BREAD")]
    forecast({D2: "5.00", D1: "5.00"}, pairs)
    run_anomaly_check(TODAY)
    SalesAnomaly.objects.filter(sku=SKU).update(status="DISMISSED")
    run_anomaly_check(TODAY)
    # A newer forecast for the same days must not raise a second alert either.
    newer = forecast({D2: "6.00", D1: "6.00"}, pairs, cutoff=D2 - timedelta(days=1))

    message = run_anomaly_check(TODAY)

    assert sorted((a.sku, a.status) for a in alerts()) == [("TEST-BREAD", "OPEN"), (SKU, "DISMISSED")]
    bread = SalesAnomaly.objects.get(sku="TEST-BREAD", branch_id=BRANCH)
    assert (bread.run_id, bread.expected_low) == (newer.run_id, Decimal("6.00"))  # an open alert follows the run
    assert message == f"2 alerts for {D1} (0 new)"


def test_nightly_runs_anomaly_check_after_the_forecast_and_before_replenishment(monkeypatch):
    calls = []
    for name in registry.NIGHTLY_STEPS:
        monkeypatch.setitem(registry.JOBS, name, lambda name=name: calls.append(name) or "ok")

    registry.nightly()

    assert calls == ["day_close", "forecast", "anomaly_check", "replenishment", "briefing"]
    assert "anomaly_check" in registry.JOBS  # listed for "Run now"


def client_for(role, branch_id=BRANCH):
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": role, "branch_id": branch_id}]))
    return client


def flag_both():
    forecast({D2: "5.00", D1: "4.00"}, [(BRANCH, SKU), (OTHER_BRANCH, SKU)])
    run_anomaly_check(TODAY)
    return SalesAnomaly.objects.get(branch_id=BRANCH), SalesAnomaly.objects.get(branch_id=OTHER_BRANCH)


@pytest.mark.django_db
def test_list_is_scoped_to_the_managers_branch():
    DimProduct.objects.create(sku=SKU, name="Test Cola", category_id=uuid.uuid4(), category_name="Drinks")
    mine, theirs = flag_both()
    manager = client_for(BRANCH_MANAGER)

    body = manager.get("/anomalies", {"branch_id": BRANCH}).json()

    assert body["count"] == 1
    assert body["results"][0] | {"anomaly_id": "x", "run_id": "x"} == {
        "anomaly_id": "x", "run_id": "x", "branch_id": BRANCH, "sku": SKU, "name": "Test Cola",
        "sale_date": D1.isoformat(), "actual_units": 0, "expected_low": "4.00", "days_below": 2, "status": "OPEN",
    }  # fmt: skip
    assert [r["anomaly_id"] for r in manager.get("/anomalies").json()["results"]] == [str(mine.anomaly_id)]
    assert manager.get("/anomalies", {"branch_id": OTHER_BRANCH}).status_code == 403
    assert client_for(CASHIER).get("/anomalies", {"branch_id": BRANCH}).status_code == 403
    hq = client_for(HQ_ADMIN, None).get("/anomalies", {"branch_id": OTHER_BRANCH}).json()["results"]
    assert [r["anomaly_id"] for r in hq] == [str(theirs.anomaly_id)]


@pytest.mark.django_db
def test_patch_closes_an_alert_for_the_managers_branch_only():
    alert, _ = flag_both()
    url = f"/anomalies/{alert.anomaly_id}"
    manager = client_for(BRANCH_MANAGER)

    assert manager.patch(url, {"status": "OPEN"}, format="json").status_code == 400
    assert manager.patch(url, {"status": "nope"}, format="json").status_code == 400
    assert client_for(BRANCH_MANAGER, OTHER_BRANCH).patch(url, {"status": "CHECKED"}, format="json").status_code == 403
    response = manager.patch(url, {"status": "CHECKED"}, format="json")

    assert response.status_code == 200 and response.json()["status"] == "CHECKED"
    assert manager.get("/anomalies", {"branch_id": BRANCH}).json()["count"] == 0
    assert manager.get("/anomalies", {"branch_id": BRANCH, "status": "CHECKED"}).json()["count"] == 1
    missing = manager.patch(f"/anomalies/{uuid.uuid4()}", {"status": "CHECKED"}, format="json")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.django_db
def test_analyst_lists_open_alerts_inside_the_scope():
    flag_both()

    result = analyst.sales_alerts(analyst.Scope({BRANCH}, TODAY))

    assert result["open"] == 1
    assert result["newest"][0] | {"name": ""} == {
        "branch_id": BRANCH, "sku": SKU, "name": "", "date": D1.isoformat(), "units_sold": 0,
        "expected_at_least": "4.00", "days_below": 2,
    }  # fmt: skip
    with pytest.raises(ValueError, match="No access"):
        analyst.sales_alerts(analyst.Scope({BRANCH}, TODAY), branch_id=OTHER_BRANCH)

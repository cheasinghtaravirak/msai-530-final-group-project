import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from forecasting import engine
from forecasting.job import HORIZON, run_forecast
from forecasting.models import DemandForecast, ForecastRun
from reporting.models import AggSalesDaily
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, TokenUser

BRANCH, OTHER_BRANCH = "BR-9901", "BR-9902"
TODAY = date(2026, 3, 10)
CUTOFF = TODAY - timedelta(days=1)
WEEK = [10, 10, 12, 12, 15, 25, 20]  # strong weekly pattern


def weekly(days):
    return [float(WEEK[n % 7]) for n in range(days)]


def test_method_depends_on_history_length():
    assert [engine.method_for(n) for n in (5, 14, 55, 56)] == ["FALLBACK", "WEEKDAY_AVG", "WEEKDAY_AVG", "HOLT_WINTERS"]


def test_weekday_avg_repeats_the_weekly_pattern_even_past_one_week():
    assert engine.weekday_avg(weekly(28), 14) == weekly(28 + 14)[28:]


def test_holt_winters_learns_weekly_seasonality_and_beats_the_naive_baseline_on_noisy_data():
    noisy = [v + (3 if n % 3 == 0 else -2) for n, v in enumerate(weekly(126))]
    train, test = noisy[:-HORIZON], noisy[-HORIZON:]
    forecast = engine.holt_winters(train, HORIZON)
    assert all(v >= 0 for v in forecast)
    assert engine.wape(test, forecast) < engine.wape(test, engine.same_weekday_last_week(train, HORIZON))


def test_band_is_ordered_and_never_negative():
    for low, mid, high in engine.band([0.0, 0.5, 10.0], sd=2.0):
        assert 0 <= low <= mid <= high


def test_weekly_totals_sum_each_week():
    assert engine.weekly_totals([1.0] * 7 + [2.0] * 7) == [7.0, 14.0]


def test_wape_is_none_when_nothing_was_sold():
    assert engine.wape([0, 0], [1, 2]) is None
    assert engine.wape([10, 10], [8, 12]) == pytest.approx(0.2)


def put_history(branch_id, sku, units):
    first = CUTOFF - timedelta(days=len(units) - 1)
    AggSalesDaily.objects.bulk_create(
        AggSalesDaily(
            branch_id=branch_id,
            sku=sku,
            sale_date=first + timedelta(days=n),
            units=int(u),
            revenue=Decimal(int(u)),
            order_count=int(u),
        )
        for n, u in enumerate(units)
        if u  # days without sales have no row, like the real rollup
    )


@pytest.mark.django_db
def test_forecast_job_picks_a_method_per_series_and_scores_the_run():
    put_history(BRANCH, "HW-SKU", weekly(120))
    put_history(BRANCH, "AVG-SKU", weekly(30))
    put_history(BRANCH, "NEW-SKU", weekly(5))

    message = run_forecast(TODAY)

    run = ForecastRun.objects.get(data_cutoff=CUTOFF)
    assert run.status == "DONE" and run.data_cutoff == CUTOFF
    assert run.wape is not None and run.baseline_wape is not None
    methods = dict(DemandForecast.objects.filter(target_date=TODAY).values_list("sku", "method"))
    assert methods == {"HW-SKU": "HOLT_WINTERS", "AVG-SKU": "WEEKDAY_AVG", "NEW-SKU": "FALLBACK"}
    assert DemandForecast.objects.filter(sku="HW-SKU").count() == HORIZON
    assert "3 series" in message


@pytest.mark.django_db
def test_get_forecasts_returns_the_latest_run_and_zero_filled_actuals():
    put_history(BRANCH, "AVG-SKU", [0, 4] * 15)
    run_forecast(TODAY)
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": BRANCH_MANAGER, "branch_id": BRANCH}]))

    body = client.get("/forecasts", {"branch_id": BRANCH, "sku": "AVG-SKU"}).json()

    assert body["run"]["method"] == "WEEKDAY_AVG"
    assert len(body["actuals"]) == 56 and body["actuals"][-1] == {"date": CUTOFF.isoformat(), "units": 4}
    assert body["actuals"][-2]["units"] == 0
    assert [d["target_date"] for d in body["forecast"]][0] == TODAY.isoformat()
    assert client.get("/forecasts", {"branch_id": BRANCH, "sku": "NOPE"}).status_code == 404
    assert client.get("/forecasts", {"branch_id": OTHER_BRANCH, "sku": "AVG-SKU"}).status_code == 403

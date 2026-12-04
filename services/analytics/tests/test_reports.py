import uuid
from datetime import date
from decimal import Decimal

import pytest
from reporting import views
from reporting.models import AggSalesDaily, AggSalesMonthly, DimBranch, DimProduct, FactStockDaily
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, TokenUser

pytestmark = pytest.mark.django_db

BRANCH = "BR-9901"
MONTH = "2024-03"  # before the seeded history, so only this test's rows are in it


def client_for(role, branch_id=None):
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": role, "branch_id": branch_id}]))
    return client


def month(m, revenue, orders):
    AggSalesMonthly.objects.create(
        branch_id=BRANCH,
        month=m,
        revenue=Decimal(revenue),
        units=100,
        orders=orders,
        avg_basket=Decimal("1"),
        status="FINAL",
    )


def test_compare_adds_growth_vs_last_year_and_stockout_days():
    DimBranch.objects.update_or_create(branch_id=BRANCH, defaults={"name": "Test", "region": "T", "status": "ACTIVE"})
    month(MONTH, "1080.00", 100)
    month("2023-03", "1000.00", 90)
    for day in (1, 2):
        FactStockDaily.objects.create(
            branch_id=BRANCH, sku="X", stock_date=date(2024, 3, day), closing_on_hand=0, stockout_flag=True
        )
    FactStockDaily.objects.create(branch_id=BRANCH, sku="Y", stock_date=date(2024, 3, 1), closing_on_hand=5)

    hq = client_for(HQ_ADMIN)
    body = hq.get("/reports/branches/compare", {"month": MONTH}).json()

    assert body["month"] == MONTH and body["count"] == 1
    row = body["results"][0]
    assert (row["name"], row["revenue"], row["growth_vs_last_year"], row["stockout_days"]) == (
        "Test",
        "1080.00",
        "0.080",
        2,
    )
    assert hq.get("/reports/branches/compare", {"month": "2023-03"}).json()["results"][0]["growth_vs_last_year"] is None
    every_month = hq.get("/reports/branches/compare", {"month": "all"}).json()
    row = next(r for r in every_month["results"] if r["branch_id"] == BRANCH)
    assert every_month["month"] == "all"
    assert (row["revenue"], row["orders"], row["avg_basket"], row["growth_vs_last_year"], row["stockout_days"]) == (
        "2080.00",
        190,
        "10.95",
        None,
        2,
    )
    assert hq.get("/reports/branches/compare", {"month": "2024-13"}).status_code == 400
    assert client_for(BRANCH_MANAGER, BRANCH).get("/reports/branches/compare").status_code == 403


def test_month_rows_say_how_many_closed_days_they_cover_and_the_revenue_per_day(monkeypatch):
    month("2024-02", "1160.00", 90)
    month(MONTH, "1080.00", 100)
    month("2024-04", "0.00", 0)  # a stray row for a month that has not started
    monkeypatch.setattr(views.timezone, "localdate", lambda: date(2024, 3, 4))

    rows = client_for(HQ_ADMIN).get("/reports/sales", {"branch_id": BRANCH, "grain": "month", "from": "2024-02",
                                                       "to": "2024-04"}).json()["results"]  # fmt: skip

    assert [(r["period"], r["closed_days"], r["revenue_per_day"]) for r in rows] == [
        ("2024-04", 0, None),
        ("2024-03", 3, "360.00"),  # March 1 to 3: the month runs to yesterday
        ("2024-02", 29, "40.00"),  # 2024 is a leap year
    ]


def test_top_skus_ranks_by_revenue_and_keeps_managers_to_their_branch():
    DimProduct.objects.update_or_create(
        sku="TEST-COLA", defaults={"name": "Test Cola", "category_id": uuid.uuid4(), "category_name": "Drinks"}
    )
    for sku, units, revenue in (("TEST-COLA", 10, "17.00"), ("TEST-BREAD", 30, "15.00")):
        AggSalesDaily.objects.create(
            branch_id=BRANCH, sku=sku, sale_date=date(2024, 3, 5), units=units, revenue=Decimal(revenue), order_count=1
        )
    window = {"branch_id": BRANCH, "from": "2024-03-01", "to": "2024-03-31"}
    manager = client_for(BRANCH_MANAGER, BRANCH)

    rows = manager.get("/reports/top-skus", window).json()["results"]

    assert [(r["sku"], r["name"], r["units"], r["revenue"]) for r in rows] == [
        ("TEST-COLA", "Test Cola", 10, "17.00"),
        ("TEST-BREAD", "", 30, "15.00"),
    ]
    assert manager.get("/reports/top-skus", window | {"limit": 1}).json()["count"] == 1
    assert manager.get("/reports/top-skus", {"from": "2024-03-01", "to": "2024-03-31"}).status_code == 403
    assert client_for(BRANCH_MANAGER, "BR-9902").get("/reports/top-skus", window).status_code == 403
    company = client_for(HQ_ADMIN).get("/reports/top-skus", {"from": "2024-03-01", "to": "2024-03-31"}).json()
    assert company["results"][0]["sku"] == "TEST-COLA"

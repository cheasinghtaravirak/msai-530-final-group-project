"""The analyst's dashboard tool against the endpoints the dashboard cards read: same scope, same figures."""

import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from forecasting.models import ForecastRun, SalesAnomaly
from insights import analyst
from insights.analyst import Scope
from insights.models import AiBriefing
from replenishment.models import Recommendation
from reporting.models import AggSalesMonthly, DimBranch, DimProduct, FactSalesLine, FactStockDaily, StockCurrent
from reporting.rollups import recompute_day
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, CASHIER, HQ_ADMIN, TokenUser

pytestmark = pytest.mark.django_db

MINE, THEIRS, SHUT = "BR-9901", "BR-9902", "BR-9903"
COLA, BREAD, WATER = "TEST-COLA", "TEST-BREAD", "TEST-WATER"
PRICES = {COLA: "1.50", BREAD: "2.00", WATER: "1.00"}
TODAY = date(2026, 3, 10)
YESTERDAY = TODAY - timedelta(days=1)
HQ, MANAGER = Scope(None, TODAY), Scope({MINE}, TODAY)


def lines(branch_id, day, entry_type, *items, order=None):
    order = order or uuid.uuid4()
    sign = 1 if entry_type == "SALE" else -1
    for line_no, (sku, qty) in enumerate(items, 1):
        FactSalesLine.objects.create(
            order_id=order,
            line_no=line_no,
            entry_type=entry_type,
            branch_id=branch_id,
            sku=sku,
            sale_date=day,
            qty=sign * qty,
            net_amount=sign * qty * Decimal(PRICES[sku]),
        )
    return order


def briefing(branch_id, headline):
    AiBriefing.objects.update_or_create(
        branch_id=branch_id,
        briefing_date=TODAY,
        defaults={
            "model": "m",
            "prompt_version": "briefing-v1",
            "status": "OK",
            "input_json": {"units_vs_forecast_pct": -8.1, "stockout_risk_count": 3},
            "output_json": {"headline": headline, "highlights": ["a", "b", "c"], "risks": ["r"], "actions": []},
        },
    )


@pytest.fixture(autouse=True)
def shop(monkeypatch, settings):
    monkeypatch.setattr(timezone, "localdate", lambda: TODAY)
    settings.LOW_STOCK_THRESHOLD = 5
    for branch_id, status in ((MINE, "OPEN"), (THEIRS, "OPEN"), (SHUT, "CLOSED")):
        DimBranch.objects.create(branch_id=branch_id, name=f"Shop {branch_id}", region="T", status=status)
    for sku in PRICES:
        DimProduct.objects.create(
            sku=sku,
            name=f"Test {sku[5:].title()}",
            category_id=uuid.uuid4(),
            category_name="Drinks" if sku != BREAD else "Bakery",
        )

    # Today, live: a two-item basket, and a basket refunded the same day.
    lines(MINE, TODAY, "SALE", (COLA, 2), (BREAD, 1))
    lines(MINE, TODAY, "REFUND", (WATER, 3), order=lines(MINE, TODAY, "SALE", (WATER, 3)))
    # Closed days: one two-item basket with one item refunded, and an older basket.
    lines(MINE, YESTERDAY, "REFUND", (BREAD, 1), order=lines(MINE, YESTERDAY, "SALE", (COLA, 4), (BREAD, 2)))
    lines(MINE, TODAY - timedelta(days=20), "SALE", (BREAD, 5))
    lines(THEIRS, YESTERDAY, "SALE", (COLA, 10))
    for branch_id, day in ((MINE, YESTERDAY), (MINE, TODAY - timedelta(days=20)), (THEIRS, YESTERDAY)):
        recompute_day(branch_id, day, TODAY)
    for branch_id, month, revenue, orders, status in (
        (MINE, "2026-02", "560.00", 40, "FINAL"),
        (MINE, "2026-03", "225.00", 15, "PROVISIONAL"),
        (THEIRS, "2026-03", "300.00", 20, "PROVISIONAL"),
        (THEIRS, "2025-03", "250.00", 10, "FINAL"),
    ):
        AggSalesMonthly.objects.create(
            branch_id=branch_id,
            month=month,
            revenue=revenue,
            units=orders * 2,
            orders=orders,
            avg_basket=Decimal(revenue) / orders,
            status=status,
        )
    for day in (2, 3):
        FactStockDaily.objects.create(
            branch_id=MINE, sku=COLA, stock_date=date(2026, 3, day), closing_on_hand=0, stockout_flag=True
        )

    for sku, on_hand in ((COLA, -1), (BREAD, 5), (WATER, 12)):
        StockCurrent.objects.create(branch_id=MINE, sku=sku, on_hand=on_hand, version=1)
    for sku, qty, status in (
        (COLA, 30, "PENDING"),
        (BREAD, 30, "PENDING"),
        (WATER, 10, "PENDING"),
        ("TEST-SALT", 5, "PENDING"),
        (COLA, 99, "APPROVED"),
    ):
        Recommendation.objects.create(
            branch_id=MINE,
            sku=sku,
            type="REORDER",
            suggested_qty=qty,
            supplier_id=uuid.uuid4(),
            reason="r",
            status=status,
        )
    run = ForecastRun.objects.create(method="WEEKDAY_AVG", data_cutoff=YESTERDAY, status="DONE")
    for back, status in ((1, "OPEN"), (2, "OPEN"), (3, "OPEN"), (4, "OPEN"), (5, "OPEN"), (6, "OPEN"), (7, "CHECKED")):
        SalesAnomaly.objects.create(
            branch_id=MINE,
            sku=COLA,
            sale_date=TODAY - timedelta(days=back),
            run=run,
            actual_units=back,
            expected_low=Decimal("4.50"),
            days_below=2,
            status=status,
        )
    briefing(MINE, "Shop BR-9901 sold 8.00 yesterday")
    briefing("ALL", "Company sold 23.00 yesterday")


def api(role, branch_id, path, params=None):
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": role, "branch_id": branch_id}]))
    return client.get(path, params or {})


def card(name, scope=MANAGER, **args):
    return analyst.dashboard(scope, **args)[name]


def test_today_card():
    row = api(BRANCH_MANAGER, MINE, "/reports/sales", {"branch_id": MINE, "grain": "day"}).json()["results"][0]
    today = card("today")
    assert today == {k: row[k] for k in ("revenue", "orders", "units", "avg_basket", "status")}
    # Net of the refund, live from today's lines, each basket counted once.
    assert today == {"revenue": "5.00", "orders": 2, "units": 3, "avg_basket": "2.50", "status": "PROVISIONAL"}


def test_last_30_days_card():
    first = TODAY - timedelta(days=29)
    window = {"branch_id": MINE, "grain": "day", "from": first.isoformat(), "to": TODAY.isoformat()}
    rows = api(BRANCH_MANAGER, MINE, "/reports/sales", window).json()["results"]
    by_day = {r["period"]: r["revenue"] for r in rows}
    days = card("last_30_days")
    assert days["revenue"] == f"{sum(Decimal(r['revenue']) for r in rows):.2f}" == "23.00"
    assert days["orders"] == sum(r["orders"] for r in rows) == 4
    every_day = [(first + timedelta(days=i)).isoformat() for i in range(30)]
    assert days["revenue_by_day"] == {d: by_day.get(d, "0.00") for d in every_day}
    assert days["revenue_by_day"][YESTERDAY.isoformat()] == "8.00"


def per_day(row):
    return Decimal(row["revenue"]) / row["closed_days"]


def test_month_vs_last_card():
    window = {"branch_id": MINE, "grain": "month", "from": "2026-02", "to": "2026-03"}
    rows = {r["period"]: r for r in api(BRANCH_MANAGER, MINE, "/reports/sales", window).json()["results"]}
    now, before = rows["2026-03"], rows["2026-02"]
    months = card("month_vs_last")
    assert (months["this_month"], months["last_month"]) == (now, before)
    assert [(r["closed_days"], r["revenue_per_day"]) for r in (now, before)] == [(9, "25.00"), (28, "20.00")]
    # BranchDashboard's <Change>: (now / before - 1) * 100, one decimal.
    assert months["revenue_per_day_change_pct"] == f"{(per_day(now) / per_day(before) - 1) * 100:.1f}" == "25.0"
    basket = (Decimal(now["avg_basket"]) / Decimal(before["avg_basket"]) - 1) * 100
    assert months["avg_basket_change_pct"] == f"{basket:.1f}" == "7.1"
    assert card("month_vs_last", Scope({MINE}, date(2026, 3, 1)))["revenue_per_day_change_pct"] is None


def test_stock_card():
    stock = card("stock")
    assert stock == {"low_threshold": 5, "running_low": 2, "out_of_stock": 1}  # on hand -1, 5 (at the threshold) and 12
    tool = analyst.stock(MANAGER)
    assert {k: tool[k] for k in stock} == stock


def test_reorders_card():
    recs = api(BRANCH_MANAGER, MINE, "/recommendations", {"branch_id": MINE}).json()["results"]
    largest = sorted(recs, key=lambda r: -r["suggested_qty"])[:3]  # the card's sort keeps the endpoint's order on ties
    reorders = card("reorders")
    assert reorders == {
        "pending": len(recs),
        "top": [{"sku": r["sku"], "name": r["name"], "suggested_qty": r["suggested_qty"]} for r in largest],
    }
    assert (reorders["pending"], [t["sku"] for t in reorders["top"]]) == (4, [BREAD, COLA, WATER])


def test_sales_alerts_card():
    body = api(BRANCH_MANAGER, MINE, "/anomalies", {"branch_id": MINE, "page_size": 5}).json()
    alerts = card("sales_alerts")
    assert (alerts["open"], alerts["more"]) == (body["count"], body["count"] - len(body["results"])) == (6, 1)
    assert [
        (a["sku"], a["date"], a["units_sold"], a["expected_at_least"], a["days_below"]) for a in alerts["newest"]
    ] == [(a["sku"], a["sale_date"], a["actual_units"], a["expected_low"], a["days_below"]) for a in body["results"]]


def test_briefing_card_for_a_branch_and_the_company():
    for role, branch_id, scope in ((BRANCH_MANAGER, MINE, MANAGER), (HQ_ADMIN, "ALL", HQ)):
        body = api(role, None if branch_id == "ALL" else branch_id, "/briefings", {"branch_id": branch_id}).json()
        shown = card("briefing", scope)
        assert {k: shown[k] for k in body["output"]} == body["output"]
        assert (shown["status"], shown["inputs"]["units_vs_forecast_pct"]) == (body["status"], -8.1)
    assert api(HQ_ADMIN, None, "/briefings", {"branch_id": THEIRS}).status_code == 404
    assert card("briefing", HQ, branch_id=THEIRS) is None


def growth_cell(value):
    return None if value is None else f"{Decimal(value) * 100:.1f}"


def test_company_tiles_and_branches_table():
    body = api(HQ_ADMIN, None, "/reports/branches/compare", {"month": "2026-03"}).json()
    rows, page = body["results"], analyst.dashboard(HQ)
    assert page["scope"]["month"] == body["month"] == "2026-03"
    assert page["revenue"] == f"{sum(Decimal(r['revenue']) for r in rows):.2f}"
    assert page["orders"] == sum(r["orders"] for r in rows)
    assert page["branches"] == [
        {
            "branch_id": r["branch_id"],
            "name": r["name"],
            "revenue": r["revenue"],
            "orders": r["orders"],
            "avg_basket": r["avg_basket"],
            "growth_vs_last_year_pct": growth_cell(r["growth_vs_last_year"]),
            "stockout_days": r["stockout_days"],
            "provisional": r["status"] == "PROVISIONAL",
        }
        for r in rows
    ]
    shown = {r["branch_id"]: r for r in page["branches"]}
    assert (shown[THEIRS]["growth_vs_last_year_pct"], shown[MINE]["growth_vs_last_year_pct"]) == ("20.0", None)
    assert (shown[MINE]["stockout_days"], shown[MINE]["provisional"], shown[MINE]["avg_basket"]) == (2, True, "15.00")


def test_open_branches_tile():
    rows = api(HQ_ADMIN, None, "/dims/branches").json()["results"]
    page = analyst.dashboard(HQ)
    assert (page["open_branches"], page["total_branches"]) == (sum(r["status"] == "OPEN" for r in rows), len(rows))
    assert page["open_branches"] < page["total_branches"]  # BR-9903 is closed


def test_best_sellers_card():
    month = {"from": "2026-03-01", "to": "2026-03-31", "limit": 10}
    body = api(HQ_ADMIN, None, "/reports/top-skus", month).json()
    sellers = card("best_sellers", HQ)
    assert sellers == body["results"]
    assert [(s["sku"], s["revenue"]) for s in sellers][:2] == [(COLA, "21.00"), (BREAD, "2.00")]


def test_each_page_returns_exactly_its_typed_cards():
    assert set(analyst.dashboard(MANAGER)) == set(analyst.BranchPage.__annotations__)
    assert set(analyst.dashboard(HQ)) == set(analyst.CompanyPage.__annotations__)


def test_page_by_role_and_branch():
    assert analyst.dashboard(HQ)["page"] == "company"
    assert analyst.dashboard(HQ, month="2026-02")["scope"]["month"] == "2026-02"
    assert (card("page", HQ, branch_id=THEIRS), card("scope", HQ, branch_id=THEIRS)["branch_id"]) == ("branch", THEIRS)
    assert card("scope")["branch_id"] == MINE
    with pytest.raises(ValueError, match="No access"):
        analyst.dashboard(MANAGER, branch_id=THEIRS)
    two = Scope({MINE, THEIRS}, TODAY)
    with pytest.raises(ValueError, match=f"{MINE}, {THEIRS}"):
        analyst.dashboard(two)
    assert card("scope", two, branch_id=THEIRS)["branch_id"] == THEIRS
    for bad in ({"month": "2026-02"}, {"branch_id": MINE, "month": "2026-02"}):
        with pytest.raises(ValueError):
            analyst.dashboard(MANAGER, **bad)
    with pytest.raises(ValueError):
        analyst.dashboard(HQ, month="2026-3")
    cashier = APIClient()
    cashier.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": CASHIER, "branch_id": MINE}]))
    assert cashier.post("/analyst/ask", {"question": "my dashboard?"}, format="json").status_code == 403


@pytest.fixture
def keep_connection(monkeypatch):
    # use_tool closes its worker thread's connection; called here, that is the test's own transaction.
    monkeypatch.setattr(analyst.connection, "close", lambda: None)


def test_every_tool_that_takes_a_branch_says_whose_figures_it_returns(keep_connection):
    def scope_of(name, scope, **args):
        reply = analyst.use_tool(name, scope, args, [], [])
        return json.loads(reply["content"][0]["text"])["scope"]

    two = Scope({MINE, THEIRS}, TODAY)
    assert scope_of("stock", two) == f"{MINE}, {THEIRS} combined"
    assert scope_of("sales_history", two, branch_id=THEIRS) == THEIRS
    assert scope_of("reorders", HQ) == "all branches"
    assert scope_of("dashboard", MANAGER)["branch_id"] == MINE


def answer(text):
    return analyst.ResultMessage(
        subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s", result=text
    )


def test_an_answer_quoting_the_dashboard_passes_the_number_check(monkeypatch, keep_connection):
    replies, page = [], []
    analyst.use_tool("dashboard", MANAGER, {}, page, [])  # outside the event loop, where the ORM may run

    async def fake_converse(question, scope, model, results, charts, on_tool):
        on_tool("dashboard")
        results.extend(page)
        return replies.pop(0)

    monkeypatch.setattr(analyst, "converse", fake_converse)
    quoted = (
        "- Today so far: 5.00 from 2 orders, average basket 2.50.\n"
        "- Revenue per day is up 25.0% on last month (25.00 against 20.00); the average basket is up 7.1%.\n"
        "- 2 products are running low and 1 is below zero; 4 reorder suggestions wait."
    )
    replies[:] = [answer(quoted)]
    result = analyst.ask("How does my dashboard look?", MANAGER)
    assert (result.status, result.text, result.tools_used) == ("OK", quoted, ["dashboard"])

    invented = "Revenue per day is up 47.3% on last month."
    replies[:] = [answer(invented), answer(invented)]
    assert analyst.ask("How does my dashboard look?", MANAGER).status == "REFUSED"

import json
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from insights import analyst
from insights.analyst import Scope
from reporting.models import AggSalesDaily, DimBranch, DimProduct, StockCurrent
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, CASHIER, HQ_ADMIN, TokenUser

MINE, THEIRS = "BR-9901", "BR-9902"
COLA, BREAD = "TEST-COLA", "TEST-BREAD"
TODAY = date(2026, 3, 10)


def seed():
    for branch_id in (MINE, THEIRS):
        DimBranch.objects.create(branch_id=branch_id, name=f"Shop {branch_id}", region="T", status="ACTIVE")
    for sku, name, category in ((COLA, "Test Cola", "Drinks"), (BREAD, "Test Bread", "Bakery")):
        DimProduct.objects.create(sku=sku, name=name, category_id=uuid.uuid4(), category_name=category)
    for branch_id, sku, units, price in ((MINE, COLA, 10, "1.50"), (MINE, BREAD, 4, "2.00"), (THEIRS, COLA, 7, "1.50")):
        for back in (0, 1):
            AggSalesDaily.objects.create(
                branch_id=branch_id, sku=sku, sale_date=TODAY - timedelta(days=back), units=units,
                revenue=Decimal(price) * units, order_count=units,
            )  # fmt: skip
    StockCurrent.objects.create(branch_id=MINE, sku=COLA, on_hand=0, on_order=24, version=1)
    StockCurrent.objects.create(branch_id=MINE, sku=BREAD, on_hand=9, version=1)
    StockCurrent.objects.create(branch_id=THEIRS, sku=COLA, on_hand=3, version=1)


@pytest.mark.django_db
def test_sales_totals_and_groups_stay_inside_the_scope():
    seed()
    hq, manager = Scope(None, TODAY), Scope({MINE}, TODAY)

    everyone = analyst.sales(hq, date_from=(TODAY - timedelta(days=1)).isoformat())
    assert everyone["total"] == {"revenue": "67.00", "units": 42, "orders": 42}
    assert [g["branch_id"] for g in everyone["groups"]] == [MINE, THEIRS]

    mine = analyst.sales(manager, group_by="category")
    assert mine["total"]["revenue"] == "23.00"
    assert mine["groups"] == [
        {"category": "Drinks", "revenue": "15.00", "units": 10, "orders": 10},
        {"category": "Bakery", "revenue": "8.00", "units": 4, "orders": 4},
    ]
    assert analyst.sales(manager, group_by="product", category="bak")["groups"][0]["name"] == "Test Bread"
    with pytest.raises(ValueError, match="No access"):
        analyst.sales(manager, branch_id=THEIRS)


@pytest.mark.django_db
def test_stock_lists_the_lowest_lines_first():
    seed()
    result = analyst.stock(Scope({MINE}, TODAY))
    assert (result["lines"], result["out_of_stock"]) == (2, 1)
    assert result["lowest"][0] == {"branch_id": MINE, "sku": COLA, "name": "Test Cola", "on_hand": 0, "on_order": 24}


def test_calculate_does_arithmetic_and_nothing_else():
    assert analyst.calculate(None, "(82 - 60) / 60 * 100")["result"] == "36.67"
    for bad in ("__import__('os').system('id')", "2 ** 100", "len('x')"):
        with pytest.raises(ValueError):
            analyst.calculate(None, bad)


def test_numbers_must_come_from_a_tool_result():
    scope, results = Scope({MINE}, TODAY), [{"total": {"revenue": "23.00", "units": 14}}]
    assert analyst.unchecked("- Revenue 23.00 from 14 units on 2026-03-10", "sales today?", scope, results) == set()
    assert analyst.unchecked("Revenue 23.00, up 12% on last week", "sales today?", scope, results) == {Decimal(12)}
    assert analyst.unchecked("Last week (2026-02-23 to 2026-03-01): 23.00", "last week?", scope, results) == set()
    listed = [{"lowest": [{"on_hand": 1}] * 9}]
    assert analyst.unchecked("9 lines are at 1 unit; 12 more are close", "low?", scope, listed) == {Decimal(12)}


def answer(text, *, is_error=False):
    return analyst.ResultMessage(
        subtype="success", duration_ms=1, duration_api_ms=1, is_error=is_error, num_turns=1, session_id="s", result=text
    )


@pytest.mark.django_db
def test_ask_retries_an_invented_number_then_refuses(monkeypatch):
    replies = []

    async def fake_converse(question, scope, model, results, on_tool):
        on_tool("sales")
        results.append({"total": {"revenue": "23.00"}})
        return replies.pop(0)

    monkeypatch.setattr(analyst, "converse", fake_converse)
    scope = Scope({MINE}, TODAY)

    replies[:] = [answer("Revenue 99.00"), answer("Revenue 23.00 today.")]
    retried = analyst.ask("sales?", scope)
    assert (retried.status, retried.text, retried.tools_used) == ("OK", "Revenue 23.00 today.", ["sales"])

    replies[:] = [answer("Revenue 99.00"), answer("", is_error=True)]
    refused = analyst.ask("sales?", scope)
    assert (refused.status, refused.text) == ("REFUSED", analyst.REFUSAL)


@pytest.mark.django_db
def test_follow_ups_see_earlier_turns_and_may_repeat_their_numbers(monkeypatch):
    prompts, replies = [], []

    async def fake_converse(question, scope, model, results, on_tool):
        prompts.append(question)
        on_tool("sales")
        on_tool("calculate")
        results.append({"total": {"revenue": "23.00"}})
        return replies.pop(0)

    monkeypatch.setattr(analyst, "converse", fake_converse)
    scope, reply = Scope({MINE}, TODAY), "Revenue 23.00 today, against 41.00 yesterday."
    history = [{"question": "sales yesterday?", "answer": "Revenue 41.00 yesterday."}]

    steps = []
    replies[:] = [answer(reply)]
    followed = analyst.ask("and today?", scope, history, on_step=steps.append)
    assert (followed.status, followed.text) == ("OK", reply)
    assert (
        prompts[-1] == "Earlier in this conversation:\nQ: sales yesterday?\nA: Revenue 41.00 yesterday.\n\nand today?"
    )
    assert steps == ["sales", "calculate"]

    replies[:] = [answer(reply), answer(reply)]
    assert analyst.ask("and today?", scope).status == "REFUSED"


def client_for(role, branch_id):
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": role, "branch_id": branch_id}]))
    return client


def events(response):
    return [json.loads(line) for line in b"".join(response.streaming_content).splitlines()]


@pytest.mark.django_db
def test_ask_endpoint_streams_steps_then_the_answer_for_the_users_branches(monkeypatch):
    seen = []

    def fake_ask(question, scope, history, on_step):
        seen.append((scope, history))
        on_step("stock")
        return analyst.Answer("ok", "OK", "m", 5, ["stock"])

    monkeypatch.setattr("insights.views.ask", fake_ask)
    earlier = [{"question": "low stock?", "answer": "Cola is out."}]

    response = client_for(BRANCH_MANAGER, MINE).post(
        "/analyst/ask", {"question": "and bread?", "history": earlier}, format="json"
    )
    assert response["Content-Type"] == "application/x-ndjson"
    assert events(response) == [
        {"type": "step", "tool": "stock"},
        {"type": "answer", "answer": "ok", "status": "OK", "model": "m", "latency_ms": 5, "tools_used": ["stock"]},
    ]
    assert (seen[-1][0].branch_ids, seen[-1][1]) == ({MINE}, earlier)

    events(client_for(HQ_ADMIN, None).post("/analyst/ask", {"question": "best branch?"}, format="json"))
    assert (seen[-1][0].branch_ids, seen[-1][1]) == (None, [])

    assert client_for(CASHIER, MINE).post("/analyst/ask", {"question": "x"}, format="json").status_code == 403
    hq = client_for(HQ_ADMIN, None)
    assert hq.post("/analyst/ask", {"question": ""}, format="json").status_code == 400
    too_long = {"question": "x", "history": earlier * 5}
    assert hq.post("/analyst/ask", too_long, format="json").status_code == 400


@pytest.mark.django_db
def test_ask_endpoint_streams_an_error_when_the_analyst_crashes(monkeypatch):
    def broken_ask(question, scope, history, on_step):
        raise RuntimeError("boom")

    monkeypatch.setattr("insights.views.ask", broken_ask)
    response = client_for(HQ_ADMIN, None).post("/analyst/ask", {"question": "x"}, format="json")
    assert [e["type"] for e in events(response)] == ["error"]

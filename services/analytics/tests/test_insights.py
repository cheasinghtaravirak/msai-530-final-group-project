import uuid
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from forecasting.models import DemandForecast, ForecastRun
from insights import llm
from insights.briefing import BRIEFING, EXPLAIN, explain, run_briefing
from insights.models import AiBriefing, AiExplanation
from replenishment.models import Recommendation, SupplierTerms
from reporting.models import AggSalesDaily, DimBranch, DimProduct, FactSalesLine, StockCurrent
from rest_framework.test import APIClient

from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, TokenUser

BRANCH, OTHER_BRANCH = "BR-9901", "BR-9902"
COLA, BREAD = "TEST-COLA", "TEST-BREAD"
TODAY = date(2026, 3, 10)
YESTERDAY = TODAY - timedelta(days=1)


class Scripted:
    """A provider that returns the given replies in order; an exception instance is raised."""

    model = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)

    def reply(self, prompt, data):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


DATA = {"revenue": "1240.50", "units": 42, "change_pct": -8.0, "date": "2026-03-09"}
GOOD = {
    "headline": "Revenue $1,240.50, -8.0% vs last week",
    "highlights": ["42 units", "a", "b"],
    "risks": [],
    "actions": [],
}


def test_numbers_may_be_rounded_but_not_invented():
    assert llm.invented_numbers({"t": "Revenue 1,241 (8% down) on 2026-03-09, top 3"}, DATA) == set()
    assert llm.invented_numbers({"t": "Revenue 1,500"}, DATA) == {Decimal(1500)}
    assert llm.invented_numbers({"t": "WAPE 0.6424, about 0.64"}, {"wape": 0.6424}) == set()


SHAPE_ONLY = llm.Prompt(
    version="test-v1",
    instructions="",
    schema={},
    validate=BRIEFING.validate,
    template=lambda data: {"from": "template"},
)


def test_generate_retries_once_then_falls_back_to_the_template():
    invented = GOOD | {"headline": "Revenue 9,999"}
    retried = llm.generate(SHAPE_ONLY, DATA, Scripted(invented, GOOD))
    assert (retried.status, retried.model, retried.output) == ("OK", "scripted", GOOD)

    failed = llm.generate(SHAPE_ONLY, DATA, Scripted({"wrong": "shape"}, httpx.ConnectError("no ollama")))
    assert (failed.status, failed.model, failed.output) == ("FALLBACK", "TEMPLATE", {"from": "template"})

    invented_twice = llm.generate(SHAPE_ONLY, DATA, Scripted(invented, invented))
    assert (invented_twice.status, invented_twice.output) == ("FALLBACK", {"from": "template"})


def test_ollama_provider_asks_for_json_with_the_schema(monkeypatch):
    sent = {}

    def fake_post(url, json, timeout):
        sent.update(url=url, body=json, timeout=timeout)
        return httpx.Response(200, json={"message": {"content": '{"text": "ok"}'}}, request=httpx.Request("POST", url))

    monkeypatch.setattr(llm.httpx, "post", fake_post)

    assert llm.OllamaProvider("http://ollama:11434/", "gemma4:12b").reply(EXPLAIN, {"x": 1}) == {"text": "ok"}
    assert sent["url"] == "http://ollama:11434/api/chat" and sent["timeout"] == 60
    assert sent["body"]["format"] == EXPLAIN.schema and sent["body"]["options"] == {"temperature": 0.2}
    assert sent["body"]["model"] == "gemma4:12b" and '"x": 1' in sent["body"]["messages"][1]["content"]


def test_claude_provider_asks_for_the_schema_with_no_tools(monkeypatch):
    sent, replies = {}, []

    async def fake_query(prompt, options):
        sent.update(prompt=prompt, options=options)
        yield replies.pop(0)

    def result(**kw):
        return llm.ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s", **kw
        )

    monkeypatch.setattr(llm, "query", fake_query)
    claude = llm.ClaudeProvider("claude-opus-5-5")

    replies.append(result(structured_output={"text": "ok"}))
    assert claude.reply(EXPLAIN, {"x": 1}) == {"text": "ok"}
    options = sent["options"]
    assert (options.model, options.tools, options.setting_sources) == ("claude-opus-5-5", [], [])
    assert options.output_format == {"type": "json_schema", "schema": EXPLAIN.schema} and '"x": 1' in sent["prompt"]

    replies.append(result(result="Not logged in"))  # no structured output: generate() retries, then the template
    with pytest.raises(ValueError, match="Not logged in"):
        claude.reply(EXPLAIN, {"x": 1})


def sales(day, sku, units, price="1.50"):
    AggSalesDaily.objects.create(
        branch_id=BRANCH, sku=sku, sale_date=day, units=units, revenue=Decimal(price) * units, order_count=units
    )
    FactSalesLine.objects.create(
        order_id=uuid.uuid4(),
        line_no=1,
        entry_type="SALE",
        branch_id=BRANCH,
        sku=sku,
        sale_date=day,
        qty=units,
        net_amount=Decimal(price) * units,
    )


def seed_branch():
    DimBranch.objects.update_or_create(branch_id=BRANCH, defaults={"name": "Test", "region": "T", "status": "ACTIVE"})
    for sku, name in ((COLA, "Test Cola"), (BREAD, "Test Bread")):
        DimProduct.objects.update_or_create(
            sku=sku, defaults={"name": name, "category_id": uuid.uuid4(), "category_name": "Test"}
        )
        SupplierTerms.objects.update_or_create(
            sku=sku, defaults={"supplier_id": uuid.uuid4(), "lead_time_days": 3, "pack_size": 12, "min_order_qty": 12}
        )
    sales(YESTERDAY, COLA, 30)
    sales(YESTERDAY, BREAD, 4)
    sales(YESTERDAY - timedelta(days=7), COLA, 20)
    sales(YESTERDAY - timedelta(days=7), BREAD, 9)
    StockCurrent.objects.create(branch_id=BRANCH, sku=COLA, on_hand=10, on_order=0, version=1)
    StockCurrent.objects.create(branch_id=BRANCH, sku=BREAD, on_hand=50, on_order=0, version=1)
    for cutoff in (YESTERDAY - timedelta(days=1), YESTERDAY):
        run = ForecastRun.objects.create(method="WEEKDAY_AVG", data_cutoff=cutoff, status="DONE", wape=Decimal("0.4"))
        DemandForecast.objects.bulk_create(
            DemandForecast(
                run=run,
                branch_id=BRANCH,
                sku=sku,
                target_date=cutoff + timedelta(days=n),
                method="WEEKDAY_AVG",
                units_low=0,
                units_mid=Decimal(mid),
                units_high=Decimal(mid) + 2,
            )
            for sku, mid in ((COLA, "25"), (BREAD, "5"))
            for n in range(1, 15)
        )
    return Recommendation.objects.create(
        run=run,
        branch_id=BRANCH,
        sku=COLA,
        type="REORDER",
        suggested_qty=24,
        supplier_id=uuid.uuid4(),
        reason="4d demand 100.0, safety 6.6, on hand 10, on order 0, pack 12",
        inputs={
            "days_covered": 4,
            "lead_time_days": 3,
            "demand_units": 100.0,
            "safety_units": 6.6,
            "on_hand": 10,
            "on_order": 0,
            "pack_size": 12,
            "min_order_qty": 12,
            "suggested_qty": 24,
            "fallback": False,
        },
    )


@pytest.mark.django_db
def test_j7_with_the_fake_provider_stores_checked_briefings_and_explanations(settings):
    settings.LLM_PROVIDER = "fake"
    rec = seed_branch()

    message = run_briefing(TODAY)

    briefing = AiBriefing.objects.get(branch_id=BRANCH, briefing_date=TODAY)
    # FakeProvider answers with the template, so OK here proves the template passes its own checks.
    assert (briefing.status, briefing.model, briefing.prompt_version) == ("OK", "fake", "briefing-v1")
    out, data = briefing.output_json, briefing.input_json
    assert out["headline"] == "BR-9901: revenue $51.00 on 2026-03-09 (+17.2% vs the same day last week)"
    assert data["units_vs_forecast_pct"] == pytest.approx(13.3) and data["stockout_risk_count"] == 1
    assert out["highlights"][2] == "Top riser: Test Cola, 30 units vs 20 last week"
    assert out["risks"][0] == "1 SKU at stockout risk, lowest Test Cola with 0.4 days of cover"
    assert AiBriefing.objects.filter(branch_id="ALL", briefing_date=TODAY, status="OK").exists()
    explanation = AiExplanation.objects.get(recommendation=rec)
    assert explanation.status == "OK" and "100.0 units over the next 4 days" in explanation.text
    assert "briefings for 2026-03-10" in message

    run_briefing(TODAY)  # a rerun replaces the day's briefing
    assert AiBriefing.objects.filter(branch_id=BRANCH, briefing_date=TODAY).count() == 1


@pytest.mark.django_db
def test_j7_replaces_a_template_explanation_once_the_llm_answers(settings):
    settings.LLM_PROVIDER = "fake"
    rec = seed_branch()
    AiExplanation.objects.create(
        recommendation=rec, model="TEMPLATE", prompt_version="explain-v1", input_json={}, text="old", status="FALLBACK"
    )

    assert explain(rec).text == "old"  # "Why?" serves what is stored, without calling the LLM

    run_briefing(TODAY)

    explanation = AiExplanation.objects.get(recommendation=rec)
    assert (explanation.status, explanation.model) == ("OK", "fake")
    assert "100.0 units over the next 4 days" in explanation.text


def client_for(role, branch_id=BRANCH):
    client = APIClient()
    client.force_authenticate(TokenUser(id=str(uuid.uuid4()), roles=[{"role": role, "branch_id": branch_id}]))
    return client


@pytest.mark.django_db
def test_briefing_and_explain_endpoints(settings):
    settings.LLM_PROVIDER = "fake"
    rec = seed_branch()
    run_briefing(TODAY)
    manager = client_for(BRANCH_MANAGER)

    body = manager.get("/briefings", {"branch_id": BRANCH, "date": TODAY.isoformat()}).json()
    assert body["status"] == "OK" and body["output"]["headline"].startswith("BR-9901")
    assert manager.get("/briefings", {"branch_id": "ALL", "date": TODAY.isoformat()}).status_code == 403
    assert (
        client_for(HQ_ADMIN, None).get("/briefings", {"branch_id": "ALL", "date": TODAY.isoformat()}).status_code == 200
    )
    assert manager.get("/briefings", {"branch_id": BRANCH, "date": "2026-01-01"}).status_code == 404

    AiExplanation.objects.all().delete()  # generated on click when missing
    first = manager.post(f"/recommendations/{rec.recommendation_id}/explain").json()
    second = manager.post(f"/recommendations/{rec.recommendation_id}/explain").json()
    assert first["status"] == "OK" and first["text"] == second["text"]
    assert (
        client_for(BRANCH_MANAGER, OTHER_BRANCH).post(f"/recommendations/{rec.recommendation_id}/explain").status_code
        == 403
    )

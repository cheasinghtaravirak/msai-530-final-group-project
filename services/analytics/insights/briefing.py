"""J7 briefing (design doc §9.4): morning briefings per branch and for the company, plus "Why?" texts.

Code computes every number here; the LLM (insights/llm.py) only writes the sentences. Each prompt
has a template built from the same input, stored with status FALLBACK when the LLM can't answer.
"""

import statistics
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone
from forecasting.models import DemandForecast, ForecastRun, SalesAnomaly
from replenishment.models import Recommendation, SupplierTerms
from reporting.models import AggSalesDaily, DimBranch, DimProduct, FactSalesLine, StockCurrent

from .llm import Prompt, generate
from .models import COMPANY_BRANCH_ID, AiBriefing, AiExplanation

EXPLAIN_PER_BRANCH = 20
TOP_MOVERS = 5


# ---------------------------------------------------------------- inputs


def pct(value, base) -> float | None:
    base = float(base or 0)  # base may be the string "0.00", which is truthy
    return round((float(value) - base) / base * 100, 1) if base else None


def day_sales(branch_id: str | None, day: date) -> dict:
    scope = {"branch_id": branch_id} if branch_id else {}
    totals = AggSalesDaily.objects.filter(sale_date=day, **scope).aggregate(revenue=Sum("revenue"), units=Sum("units"))
    orders = FactSalesLine.objects.filter(sale_date=day, entry_type="SALE", **scope).aggregate(
        n=Count("order_id", distinct=True)
    )["n"]
    return {"revenue": f"{totals['revenue'] or Decimal(0):.2f}", "units": totals["units"] or 0, "orders": orders}


def units_by_sku(branch_id: str | None, day: date) -> dict[str, int]:
    scope = {"branch_id": branch_id} if branch_id else {}
    rows = AggSalesDaily.objects.filter(sale_date=day, **scope).values("sku").annotate(units=Sum("units"))
    return {r["sku"]: r["units"] for r in rows}


def movers(branch_id: str | None, day: date, names: dict[str, str]) -> tuple[list[dict], list[dict]]:
    now, before = units_by_sku(branch_id, day), units_by_sku(branch_id, day - timedelta(days=7))
    rows = [
        {"sku": sku, "name": names.get(sku, sku), "units": now.get(sku, 0), "units_last_week": before.get(sku, 0)}
        for sku in now.keys() | before.keys()
    ]
    rows.sort(key=lambda r: r["units"] - r["units_last_week"])
    down = [r for r in rows[:TOP_MOVERS] if r["units"] < r["units_last_week"]]
    up = [r for r in reversed(rows[-TOP_MOVERS:]) if r["units"] > r["units_last_week"]]
    return up, down


def stockout_risks(branch_id: str | None, run: ForecastRun | None, today: date, names: dict[str, str]) -> list[dict]:
    """SKUs whose days of cover (on hand / forecast daily demand) are below the supplier lead time."""
    if run is None:
        return []
    scope = {"branch_id": branch_id} if branch_id else {}
    daily: dict[tuple[str, str], list[float]] = {}
    for b, sku, mid in DemandForecast.objects.filter(run=run, target_date__gte=today, **scope).values_list(
        "branch_id", "sku", "units_mid"
    ):
        daily.setdefault((b, sku), []).append(float(mid))
    lead = dict(SupplierTerms.objects.values_list("sku", "lead_time_days"))
    risks = []
    for s in StockCurrent.objects.filter(**scope):
        demand = statistics.fmean(daily.get((s.branch_id, s.sku), [0.0]))
        if demand <= 0 or s.sku not in lead:
            continue
        cover = max(s.on_hand, 0) / demand
        if cover < lead[s.sku]:
            risks.append(
                {
                    "branch_id": s.branch_id,
                    "sku": s.sku,
                    "name": names.get(s.sku, s.sku),
                    "on_hand": s.on_hand,
                    "days_of_cover": round(cover, 1),
                    "lead_time_days": lead[s.sku],
                }
            )
    return sorted(risks, key=lambda r: r["days_of_cover"])


def briefing_input(branch_id: str | None, today: date) -> tuple[dict, ForecastRun | None]:
    """The numbers for one briefing. `branch_id=None` is the company version."""
    yesterday = today - timedelta(days=1)
    names = dict(DimProduct.objects.values_list("sku", "name"))
    scope = {"branch_id": branch_id} if branch_id else {}
    run = (
        ForecastRun.objects.filter(status=ForecastRun.Status.DONE, data_cutoff__lt=today)
        .order_by("-data_cutoff", "-finished_at")
        .first()
    )

    sales, last_week = day_sales(branch_id, yesterday), day_sales(branch_id, yesterday - timedelta(days=7))
    # Yesterday's forecast comes from the latest run made before yesterday's sales were known.
    earlier = (
        ForecastRun.objects.filter(status=ForecastRun.Status.DONE, data_cutoff__lt=yesterday)
        .order_by("-data_cutoff", "-finished_at")
        .first()
    )
    forecast_units = (
        DemandForecast.objects.filter(run=earlier, target_date=yesterday, **scope).aggregate(u=Sum("units_mid"))["u"]
        if earlier
        else None
    )
    up, down = movers(branch_id, yesterday, names)
    risks = stockout_risks(branch_id, run, today, names)
    data = {
        "scope": "company" if branch_id is None else "branch",
        "branch_id": branch_id or COMPANY_BRANCH_ID,
        "date": yesterday.isoformat(),
        "yesterday": sales,
        "same_weekday_last_week": last_week,
        "revenue_change_vs_last_week_pct": pct(sales["revenue"], last_week["revenue"]),
        "forecast_units": None if forecast_units is None else round(float(forecast_units), 1),
        "units_vs_forecast_pct": None if forecast_units is None else pct(sales["units"], forecast_units),
        "top_skus_up": up,
        "top_skus_down": down,
        "stockout_risk_count": len(risks),
        "stockout_risks": risks[:3],
        "pending_recommendations": Recommendation.objects.filter(status="PENDING", **scope).count(),
        "open_anomalies": SalesAnomaly.objects.filter(status="OPEN", **scope).count(),
        "forecast_wape": None if run is None or run.wape is None else float(run.wape),
        "baseline_wape": None if run is None or run.baseline_wape is None else float(run.baseline_wape),
    }
    return data, run


def stored_briefing(branch_id: str, day: date) -> AiBriefing | None:
    """The briefing J7 stored for a branch, or for the company when branch_id is COMPANY_BRANCH_ID."""
    return AiBriefing.objects.filter(branch_id=branch_id, briefing_date=day).first()


# ---------------------------------------------------------------- briefing-v1


def signed(value: float) -> str:
    return f"{value:+.1f}%"


def briefing_template(d: dict) -> dict:
    s, where = d["yesterday"], "Company" if d["scope"] == "company" else d["branch_id"]
    change = d["revenue_change_vs_last_week_pct"]
    headline = f"{where}: revenue ${Decimal(s['revenue']):,.2f} on {d['date']}" + (
        f" ({signed(change)} vs the same day last week)" if change is not None else ""
    )
    vs_forecast = (
        f"Units {s['units']} vs forecast {d['forecast_units']} ({signed(d['units_vs_forecast_pct'])})"
        if d["units_vs_forecast_pct"] is not None
        else f"Units {s['units']}; no forecast for that day"
    )
    up = d["top_skus_up"][0] if d["top_skus_up"] else None
    highlights = [
        f"{s['units']} units in {s['orders']} orders",
        vs_forecast,
        f"Top riser: {up['name']}, {up['units']} units vs {up['units_last_week']} last week"
        if up
        else "No SKU sold more than last week",
    ]
    risks = []
    if d["stockout_risk_count"]:
        first = d["stockout_risks"][0]
        risks.append(
            f"{d['stockout_risk_count']} SKU{'' if d['stockout_risk_count'] == 1 else 's'} at stockout risk, "
            f"lowest {first['name']} "
            f"with {first['days_of_cover']} days of cover"
        )
    if d["top_skus_down"]:
        down = d["top_skus_down"][0]
        risks.append(f"Biggest drop: {down['name']}, {down['units']} units vs {down['units_last_week']} last week")
    if d["open_anomalies"]:
        risks.append(f"{d['open_anomalies']} open sales alerts")
    actions = []
    if d["pending_recommendations"]:
        actions.append(f"Review {d['pending_recommendations']} reorder suggestions")
    if d["stockout_risks"]:
        actions.append(f"Check stock of {d['stockout_risks'][0]['name']}")
    return {"headline": headline, "highlights": highlights, "risks": risks, "actions": actions}


def is_text_list(value, low: int, high: int) -> bool:
    return isinstance(value, list) and low <= len(value) <= high and all(isinstance(v, str) and v for v in value)


def valid_briefing(o) -> bool:
    return (
        isinstance(o, dict)
        and isinstance(o.get("headline"), str)
        and bool(o["headline"])
        and is_text_list(o.get("highlights"), 3, 3)
        and is_text_list(o.get("risks"), 0, 3)
        and is_text_list(o.get("actions"), 0, 3)
    )


def text_list_schema(low: int, high: int) -> dict:
    return {"type": "array", "items": {"type": "string"}, "minItems": low, "maxItems": high}


BRIEFING = Prompt(
    version="briefing-v1",
    instructions=(
        "Write a morning briefing for the store manager (or for head office when scope is company) about "
        "yesterday's sales. headline: one sentence. highlights: exactly 3 short points. risks: up to 3 points "
        "about stockout risks and falling SKUs. actions: up to 3 short things to do today."
    ),
    schema={
        "type": "object",
        "properties": {
            "headline": {"type": "string"},
            "highlights": text_list_schema(3, 3),
            "risks": text_list_schema(0, 3),
            "actions": text_list_schema(0, 3),
        },
        "required": ["headline", "highlights", "risks", "actions"],
    },
    validate=valid_briefing,
    template=briefing_template,
)


# ---------------------------------------------------------------- explain-v1


def explanation_input(rec: Recommendation) -> dict:
    name = DimProduct.objects.filter(sku=rec.sku).values_list("name", flat=True).first() or rec.sku
    return {"branch_id": rec.branch_id, "sku": rec.sku, "name": name, "reason": rec.reason, **rec.inputs}


def explanation_template(d: dict) -> dict:
    if "demand_units" not in d:  # suggestions made before J5 stored its numbers
        return {"text": d["reason"]}
    basis = "the 28-day average" if d.get("fallback") else "the forecast"
    return {
        "text": (
            f"{d['name']} at {d['branch_id']} is expected to sell {d['demand_units']} units over the next "
            f"{d['days_covered']} days ({basis}, supplier lead time {d['lead_time_days']} days), plus "
            f"{d['safety_units']} units of safety stock. On hand {d['on_hand']} and on order {d['on_order']} "
            f"don't cover that, so the suggestion is {d['suggested_qty']} units in packs of {d['pack_size']}."
        )
    }


EXPLAIN = Prompt(
    version="explain-v1",
    instructions=(
        "In 2 or 3 plain sentences, explain to a store manager why this reorder quantity is suggested: "
        "expected demand over the days covered, safety stock, what is on hand and on order, and the pack size."
    ),
    schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    validate=lambda o: isinstance(o, dict) and isinstance(o.get("text"), str) and bool(o["text"].strip()),
    template=explanation_template,
)


def explain(rec: Recommendation) -> AiExplanation:
    """The stored explanation, generating it first if missing."""
    return AiExplanation.objects.filter(recommendation=rec).first() or write_explanation(rec)


def write_explanation(rec: Recommendation) -> AiExplanation:
    data = explanation_input(rec)
    result = generate(EXPLAIN, data)
    explanation, _ = AiExplanation.objects.update_or_create(
        recommendation=rec,
        defaults={
            "model": result.model,
            "prompt_version": EXPLAIN.version,
            "input_json": data,
            "text": result.output["text"],
            "status": result.status,
        },
    )
    return explanation


# ---------------------------------------------------------------- J7


def run_briefing(today: date | None = None) -> str:
    today = today or timezone.localdate()
    statuses: dict[str, int] = {}
    branches = list(DimBranch.objects.exclude(status="CLOSED").values_list("branch_id", flat=True))
    for branch_id in [*branches, None]:
        data, run = briefing_input(branch_id, today)
        result = generate(BRIEFING, data)
        AiBriefing.objects.update_or_create(
            branch_id=branch_id or COMPANY_BRANCH_ID,
            briefing_date=today,
            defaults={
                "run": run,
                "model": result.model,
                "prompt_version": BRIEFING.version,
                "input_json": data,
                "output_json": result.output,
                "status": result.status,
                "latency_ms": result.latency_ms,
            },
        )
        statuses[result.status] = statuses.get(result.status, 0) + 1

    # A template explanation is retried here, not on "Why?", so a click never waits on a failing LLM.
    explained: dict[str, int] = {}
    for branch_id in branches:
        todo = Recommendation.objects.filter(
            Q(branch_id=branch_id, status="PENDING") & (Q(explanation__isnull=True) | Q(explanation__status="FALLBACK"))
        ).order_by("-suggested_qty")[:EXPLAIN_PER_BRANCH]
        for rec in todo:
            status = write_explanation(rec).status
            explained[status] = explained.get(status, 0) + 1

    def summary(counts):
        return ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "none"

    return (
        f"{sum(statuses.values())} briefings for {today} ({summary(statuses)}); "
        f"{sum(explained.values())} explanations ({summary(explained)})"
    )

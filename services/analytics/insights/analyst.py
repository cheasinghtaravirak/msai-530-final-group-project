"""AI analyst: answers a manager's question with Claude calling read-only tools over the analytics tables.

The same rule as briefings (design doc §9.4): code computes every number. Claude picks the tools and
writes the answer; every number in the answer must appear in a tool result, the question or today's
date, or the answer is retried once and then replaced by a refusal.
"""

import ast
import asyncio
import json
import logging
import operator
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, create_sdk_mcp_server, query, tool
from django.conf import settings
from django.db import connection
from django.db.models import Count, Q, Sum
from forecasting.models import DemandForecast, ForecastRun
from replenishment.models import Recommendation
from reporting.models import AggSalesDaily, DimBranch, DimProduct, StockCurrent

from .llm import allowed_numbers, numbers_in

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 55  # per attempt; two attempts stay under the 120 s gateway and gunicorn timeouts
MAX_ROWS = 20
MAX_DAYS = 400
DATE_TEXT = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")  # a date the model names is not a figure to check
REFUSAL = "I couldn't answer that with figures I could check. Try asking about one branch, product or period."


@dataclass
class Scope:
    """What the asker may see: branch_ids None means every branch."""

    branch_ids: set[str] | None
    today: date

    def branches(self, branch_id: str | None) -> list[str] | None:
        """The branches a tool may read: the one asked for if allowed, else all allowed."""
        if branch_id:
            if self.branch_ids is not None and branch_id not in self.branch_ids:
                raise ValueError(f"No access to branch {branch_id}")
            return [branch_id]
        return None if self.branch_ids is None else sorted(self.branch_ids)


def money(value) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.01")))


def day(value: str | None, default: date) -> date:
    return date.fromisoformat(value) if value else default


def list_branches(scope: Scope) -> dict:
    rows = DimBranch.objects.order_by("branch_id")
    if (ids := scope.branches(None)) is not None:
        rows = rows.filter(branch_id__in=ids)
    return {"branches": [{"branch_id": b.branch_id, "name": b.name, "region": b.region} for b in rows]}


def find_products(scope: Scope, search: str = "") -> dict:
    rows = DimProduct.objects.order_by("name")
    if search:
        rows = rows.filter(Q(name__icontains=search) | Q(sku__icontains=search) | Q(category_name__icontains=search))
    return {
        "products": [
            {"sku": p.sku, "name": p.name, "category": p.category_name, "brand": p.brand} for p in rows[:MAX_ROWS]
        ]
    }


GROUPS = {"branch": "branch_id", "product": "sku", "day": "sale_date"}


def sales(
    scope: Scope,
    date_from: str | None = None,
    date_to: str | None = None,
    branch_id: str | None = None,
    sku: str | None = None,
    category: str | None = None,
    group_by: str = "branch",
) -> dict:
    """Revenue, units and orders from agg_sales_daily, totalled and broken down by branch, product, category or day."""
    end = day(date_to, scope.today)
    start = day(date_from, end)
    if start > end or (end - start).days > MAX_DAYS:
        raise ValueError(f"date range must run forwards and span at most {MAX_DAYS} days")
    rows = AggSalesDaily.objects.filter(sale_date__range=(start, end))
    if (ids := scope.branches(branch_id)) is not None:
        rows = rows.filter(branch_id__in=ids)
    if sku:
        rows = rows.filter(sku=sku)
    products = {p.sku: p for p in DimProduct.objects.all()}
    if category:
        rows = rows.filter(sku__in=[s for s, p in products.items() if category.lower() in p.category_name.lower()])
    total = rows.aggregate(revenue=Sum("revenue"), units=Sum("units"), orders=Sum("order_count"))
    sums = {"revenue": Sum("revenue"), "units": Sum("units"), "orders": Sum("order_count")}
    if group_by == "category":
        by_category: dict[str, dict] = {}
        for row in rows.values("sku").annotate(**sums):
            name = products[row["sku"]].category_name if row["sku"] in products else "Unknown"
            group = by_category.setdefault(name, {"category": name, "revenue": Decimal(0), "units": 0, "orders": 0})
            for key in ("revenue", "units", "orders"):
                group[key] += row[key]
        groups = sorted(by_category.values(), key=lambda g: g["revenue"], reverse=True)
    else:
        key = GROUPS.get(group_by, "branch_id")
        order = "sale_date" if key == "sale_date" else "-revenue"
        groups = list(rows.values(key).annotate(**sums).order_by(order))
        for group in groups:
            if key == "sku" and group["sku"] in products:
                group["name"] = products[group["sku"]].name
    for group in groups:
        group["revenue"] = money(group["revenue"])
        if "sale_date" in group:
            group["sale_date"] = group["sale_date"].isoformat()
    return {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "total": {"revenue": money(total["revenue"]), "units": total["units"] or 0, "orders": total["orders"] or 0},
        "group_by": group_by,
        "groups": groups[: MAX_ROWS if group_by != "day" else MAX_DAYS],
        "groups_total": len(groups),
    }


def stock(scope: Scope, branch_id: str | None = None, sku: str | None = None) -> dict:
    """Current on-hand and on-order units, lowest first, with how many lines are out of stock."""
    rows = StockCurrent.objects.all()
    if (ids := scope.branches(branch_id)) is not None:
        rows = rows.filter(branch_id__in=ids)
    if sku:
        rows = rows.filter(sku=sku)
    names = dict(DimProduct.objects.values_list("sku", "name"))
    summary = rows.aggregate(lines=Count("pk"), out_of_stock=Count("pk", filter=Q(on_hand__lte=0)))
    return {
        **summary,
        "lowest": [
            {
                "branch_id": r.branch_id,
                "sku": r.sku,
                "name": names.get(r.sku, ""),
                "on_hand": r.on_hand,
                "on_order": r.on_order,
            }
            for r in rows.order_by("on_hand", "branch_id", "sku")[:MAX_ROWS]
        ],  # fmt: skip
    }


def reorders(scope: Scope, branch_id: str | None = None) -> dict:
    """Pending reorder and transfer suggestions, largest first."""
    rows = Recommendation.objects.filter(status=Recommendation.Status.PENDING)
    if (ids := scope.branches(branch_id)) is not None:
        rows = rows.filter(branch_id__in=ids)
    names = dict(DimProduct.objects.values_list("sku", "name"))
    return {
        "pending": rows.count(),
        "largest": [
            {
                "branch_id": r.branch_id,
                "sku": r.sku,
                "name": names.get(r.sku, ""),
                "type": r.type,
                "suggested_qty": r.suggested_qty,
                "reason": r.reason,
            }
            for r in rows.order_by("-suggested_qty")[:MAX_ROWS]
        ],  # fmt: skip
    }


def forecast(scope: Scope, branch_id: str, sku: str) -> dict:
    """Expected units per day for the next days from the latest forecast run, with an 80% range."""
    scope.branches(branch_id)
    run = ForecastRun.objects.filter(status=ForecastRun.Status.DONE).order_by("-finished_at").first()
    rows = DemandForecast.objects.filter(run=run, branch_id=branch_id, sku=sku).order_by("target_date") if run else []
    days = [
        {"date": r.target_date.isoformat(), "low": money(r.units_low), "expected": money(r.units_mid),
         "high": money(r.units_high)}
        for r in rows
    ]  # fmt: skip
    return {"branch_id": branch_id, "sku": sku, "days": days,
            "expected_total": money(sum(Decimal(d["expected"]) for d in days))}  # fmt: skip


OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def calculate(scope: Scope, expression: str) -> dict:
    """Arithmetic on figures from other tools, so a derived number (a change, a share) is checkable too."""

    def value(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
            return Decimal(str(node.value))
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            return OPERATORS[type(node.op)](value(node.left), value(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -value(node.operand)
        raise ValueError("only numbers, + - * / and brackets are allowed")

    result = value(ast.parse(expression, mode="eval").body)
    return {"expression": expression, "result": str(result.quantize(Decimal("0.01")))}


@dataclass(frozen=True)
class Tool:
    run: object
    description: str
    schema: dict


def props(**fields: str) -> dict:
    return {name: {"type": "string", "description": text} for name, text in fields.items()}


DATE = "YYYY-MM-DD"
TOOLS = {
    "list_branches": Tool(list_branches, "Branches the user can see: id, name and region.", {}),
    "find_products": Tool(find_products, "Find products by name, SKU or category; returns SKU, name, category.",
                          props(search="Words to match; empty lists the first products")),
    "sales": Tool(sales, "Revenue, units and orders for a period, totalled and grouped by branch, product, category or "
                  "day. Dates default to today. Omit branch_id for all branches the user can see.",
                  props(date_from=DATE, date_to=DATE, branch_id="e.g. BR-01", sku="one product", category="category "
                        "name", group_by="branch, product, category or day")),
    "stock": Tool(stock, "Current stock: lines counted, lines out of stock, and the lowest on-hand lines.",
                  props(branch_id="e.g. BR-01", sku="one product")),
    "reorders": Tool(reorders, "Pending reorder and transfer suggestions, largest first, with the reason.",
                     props(branch_id="e.g. BR-01")),
    "forecast": Tool(forecast, "Daily demand forecast for one product at one branch, with a total.",
                     props(branch_id="e.g. BR-01", sku="the product's SKU")),
    "calculate": Tool(calculate, "Work out a difference, ratio or percentage from figures you already have, "
                      "e.g. (1250.40 - 1100.00) / 1100.00 * 100. Use it for every derived number.",
                      props(expression="arithmetic with + - * / and brackets")),
}  # fmt: skip


@dataclass
class Answer:
    text: str
    status: str  # OK or REFUSED
    model: str
    latency_ms: int
    tools_used: list[str] = field(default_factory=list)


def system_prompt(scope: Scope) -> str:
    branches = "every branch" if scope.branch_ids is None else ", ".join(sorted(scope.branch_ids))
    return (
        "You are the analyst for a chain of shops, answering a manager's question about sales, stock, branches "
        f"and products. Today is {scope.today.isoformat()} ({scope.today:%A}). The user can see {branches}. "
        "Get every figure from the tools; never estimate, recall or invent one. For any change, share or average "
        "use the calculate tool and quote its result. Sales figures for today may still be incomplete. "
        "If the tools cannot answer, say so in one sentence. Answer in at most 6 short sentences or bullet lines "
        "starting with '- ', plain text, no tables or headings. Write amounts with 2 decimals and dates as YYYY-MM-DD."
    )


async def converse(
    question: str, scope: Scope, model: str, results: list, on_tool: Callable[[str], None]
) -> ResultMessage | None:
    def handler(name: str, spec: Tool):
        async def run(args: dict) -> dict:
            on_tool(name)
            try:
                given = {k: v for k, v in args.items() if v not in ("", None)}
                output = await asyncio.to_thread(call, spec, scope, given)
            except (ValueError, TypeError) as exc:
                return {"content": [{"type": "text", "text": f"Error: {exc}"}], "is_error": True}
            results.append(output)
            return {"content": [{"type": "text", "text": json.dumps(output, default=str)}]}

        return tool(name, spec.description, {"type": "object", "properties": spec.schema})(run)

    server = create_sdk_mcp_server("shop", tools=[handler(name, spec) for name, spec in TOOLS.items()])
    options = ClaudeAgentOptions(
        model=model,
        system_prompt=system_prompt(scope),
        tools=[],  # no file, shell or web access: only the shop tools below
        mcp_servers={"shop": server},
        allowed_tools=[f"mcp__shop__{name}" for name in TOOLS],
        setting_sources=[],
        max_turns=12,
    )
    result = None
    async for message in query(prompt=question, options=options):
        if isinstance(message, ResultMessage):
            result = message
    return result


def call(spec: Tool, scope: Scope, args: dict) -> dict:
    try:
        return spec.run(scope, **args)
    finally:
        connection.close()  # a worker thread's connection, opened by this call


def unchecked(text: str, question: str, scope: Scope, results: list, history: Sequence[dict] = ()) -> set[Decimal]:
    # Numbers in earlier answers were checked when those answers were given.
    allowed = allowed_numbers({"results": results, "question": question, "history": list(history),
                               "today": scope.today.isoformat(),
                               "yesterday": (scope.today - timedelta(days=1)).isoformat()})  # fmt: skip
    # ponytail: counting rows in a returned list ("9 lines at 1 unit") is allowed up to the longest list's length.
    allowed |= {Decimal(n) for n in range(1, longest_list(results) + 1)}
    return numbers_in(DATE_TEXT.sub("", text)) - allowed


def longest_list(value) -> int:
    if isinstance(value, list):
        return max([len(value), *(longest_list(v) for v in value)])
    if isinstance(value, dict):
        return max([0, *(longest_list(v) for v in value.values())])
    return 0


def with_history(question: str, history: Sequence[dict]) -> str:
    if not history:
        return question
    earlier = "\n".join(f"Q: {turn['question']}\nA: {turn['answer']}" for turn in history)
    return f"Earlier in this conversation:\n{earlier}\n\n{question}"


def ask(
    question: str, scope: Scope, history: Sequence[dict] = (), on_step: Callable[[str], None] | None = None
) -> Answer:
    """history: earlier turns {question, answer}, oldest first. on_step(tool) runs as each tool starts."""
    started = time.monotonic()
    used: list[str] = []

    def step(name: str) -> None:
        used.append(name)
        if on_step:
            on_step(name)

    asked = with_history(question, history)
    for attempt in (1, 2):
        results: list = []
        prompt = asked if attempt == 1 else f"{asked}\n\n(Use only figures returned by the tools.)"
        try:
            reply = asyncio.run(asyncio.wait_for(converse(prompt, scope, settings.CLAUDE_MODEL, results, step),
                                                 TIMEOUT_SECONDS))  # fmt: skip
        except Exception as exc:  # the SDK raises its own errors, TimeoutError and bare Exception
            log.warning("analyst attempt %d failed: %r", attempt, exc)
            continue
        if reply is None or reply.is_error or not reply.result:
            log.warning("analyst attempt %d: no answer", attempt)
            continue
        if extra := unchecked(reply.result, question, scope, results, history):
            log.warning("analyst attempt %d: numbers not in any tool result: %s", attempt, sorted(extra))
            continue
        return Answer(reply.result.strip(), "OK", settings.CLAUDE_MODEL, elapsed(started), sorted(set(used)))
    return Answer(REFUSAL, "REFUSED", settings.CLAUDE_MODEL, elapsed(started), sorted(set(used)))


def elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)

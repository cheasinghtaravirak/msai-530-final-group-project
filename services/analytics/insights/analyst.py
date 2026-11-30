"""AI analyst: answers a manager's question with Claude calling read-only tools over the analytics tables.

The same rule as briefings (design doc §9.4): code computes every number. Claude picks the tools and
writes the answer; every number in the answer must appear in a tool result, the question or today's
date, or the answer is retried once and then replaced by a refusal. Charts are held to the same check.
"""

import ast
import asyncio
import calendar
import json
import logging
import math
import operator
import re
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from itertools import pairwise

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, create_sdk_mcp_server, query, tool
from django.conf import settings
from django.db import connection
from django.db.models import Count, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, ExtractIsoWeekDay
from forecasting.models import DemandForecast, ForecastRun, SalesAnomaly
from replenishment.models import Recommendation
from reporting.models import AggSalesDaily, DimBranch, DimProduct, FactSalesLine, StockCurrent

from .llm import allowed_numbers, numbers_in

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 55  # per attempt; two attempts stay under the 120 s gateway and gunicorn timeouts
MAX_ROWS = 20
MAX_DAYS = 400
DATE_TEXT = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")  # a date the model names is not a figure to check
CENT = Decimal("0.01")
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


def period(scope: Scope, date_from: str | None, date_to: str | None) -> tuple[date, date]:
    end = day(date_to, scope.today)
    start = day(date_from, end)
    if start > end or (end - start).days > MAX_DAYS:
        raise ValueError(f"date range must run forwards and span at most {MAX_DAYS} days")
    return start, end


def narrowed(rows, scope: Scope, branch_id: str | None, sku: str | None, category: str | None, products: dict):
    """Rows of a table keyed by branch_id and sku, cut to the asker's branches and the asked product or category."""
    if (ids := scope.branches(branch_id)) is not None:
        rows = rows.filter(branch_id__in=ids)
    if sku:
        rows = rows.filter(sku=sku)
    if category:
        rows = rows.filter(sku__in=[s for s, p in products.items() if category.lower() in p.category_name.lower()])
    return rows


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
    start, end = period(scope, date_from, date_to)
    products = {p.sku: p for p in DimProduct.objects.all()}
    rows = AggSalesDaily.objects.filter(sale_date__range=(start, end))
    rows = narrowed(rows, scope, branch_id, sku, category, products)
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


SALE = Q(entry_type=FactSalesLine.EntryType.SALE)
REFUND = Q(entry_type=FactSalesLine.EntryType.REFUND)
LINE_SUMS = {
    "orders": Count("order_id", distinct=True, filter=SALE),
    "units_sold": Sum("qty", filter=SALE),
    "sales_amount": Sum("net_amount", filter=SALE),
    "refunded_orders": Count("order_id", distinct=True, filter=REFUND),
    "units_refunded": Sum("qty", filter=REFUND),  # refund lines are negative
    "refund_amount": Sum("net_amount", filter=REFUND),
}
HISTORY_METRICS = (*LINE_SUMS, "units_refunded_pct", "amount_refunded_pct", "net_amount", "avg_order_value",
                   "items_per_order")  # fmt: skip
REFUND_METRICS = ("refunded_orders", "units_refunded", "refund_amount", "units_refunded_pct", "amount_refunded_pct")
# ponytail: one lookup per line, about 0.2 s a month and 1.2 s for 13 months locally; join dim_product if it grows.
CATEGORY = Coalesce(Subquery(DimProduct.objects.filter(sku=OuterRef("sku")).values("category_name")[:1]),
                    Value("Unknown"))  # fmt: skip
HISTORY_GROUPS = {  # group_by: (the database key, how a group names itself)
    "product": (F("sku"), lambda key, names: {"sku": key, "name": names.get(key, "")}),
    "category": (CATEGORY, lambda key, names: {"category": key}),
    "branch": (F("branch_id"), lambda key, names: {"branch_id": key}),
    "day": (F("sale_date"), lambda key, names: {"date": key.isoformat()}),
    "weekday": (ExtractIsoWeekDay("sale_date"), lambda key, names: {"weekday": calendar.day_name[key - 1]}),
}


def ratio(part, whole, scale: int = 1) -> str:
    return str((Decimal(part) * scale / whole).quantize(CENT)) if whole else "0.00"


def history_metrics(sums: dict) -> dict:
    sold, refunded = sums["units_sold"] or 0, abs(sums["units_refunded"] or 0)
    sold_amount, refunded_amount = sums["sales_amount"] or Decimal(0), abs(sums["refund_amount"] or Decimal(0))
    orders = sums["orders"]
    return {
        "orders": orders, "units_sold": sold, "sales_amount": money(sold_amount),
        "refunded_orders": sums["refunded_orders"], "units_refunded": refunded, "refund_amount": money(refunded_amount),
        "units_refunded_pct": ratio(refunded, sold, 100),
        "amount_refunded_pct": ratio(refunded_amount, sold_amount, 100),
        "net_amount": money(sold_amount - refunded_amount),
        "avg_order_value": ratio(sold_amount, orders), "items_per_order": ratio(sold, orders),
    }  # fmt: skip


def sales_history(
    scope: Scope,
    date_from: str | None = None,
    date_to: str | None = None,
    branch_id: str | None = None,
    sku: str | None = None,
    category: str | None = None,
    group_by: str = "product",
    sort_by: str = "sales_amount",
    order: str = "desc",
    limit: int = 10,
) -> dict:
    """Orders, units, refunds and basket size from the sale and refund lines, totalled and grouped."""
    if group_by != "none" and group_by not in HISTORY_GROUPS:
        raise ValueError(f"group_by must be one of: {', '.join(HISTORY_GROUPS)}, none")
    if sort_by not in HISTORY_METRICS:
        raise ValueError(f"sort_by must be one of: {', '.join(HISTORY_METRICS)}")
    if order not in ("desc", "asc"):
        raise ValueError("order must be desc or asc")
    if not 1 <= (limit := int(limit)) <= MAX_ROWS:
        raise ValueError(f"limit must be 1 to {MAX_ROWS}")
    start, end = period(scope, date_from, date_to)
    products = {p.sku: p for p in DimProduct.objects.all()}
    rows = FactSalesLine.objects.filter(sale_date__range=(start, end))
    rows = narrowed(rows, scope, branch_id, sku, category, products)
    groups = []
    if group_by in HISTORY_GROUPS:
        key, label = HISTORY_GROUPS[group_by]
        names = {s: p.name for s, p in products.items()}
        for sums in rows.annotate(key=key).values("key").annotate(**LINE_SUMS):
            groups.append((sums["key"], {**label(sums["key"], names), **history_metrics(sums)}))
    no_refunds = sum(1 for _, g in groups if g["refunded_orders"] == 0)
    if order == "asc" and sort_by in REFUND_METRICS:
        # "Least refunded" means least among what sold and was refunded; the rest are counted, not listed.
        groups = [(k, g) for k, g in groups if g["units_sold"] > 0 and g["refunded_orders"] > 0]
    sign = -1 if order == "desc" else 1
    groups.sort(key=lambda kg: (sign * Decimal(kg[1][sort_by]), kg[0]))
    return {
        "date_from": start.isoformat(),
        "date_to": end.isoformat(),
        "group_by": group_by,
        "sort_by": sort_by,
        "order": order,
        "total": history_metrics(rows.aggregate(**LINE_SUMS)),
        "groups": [g for _, g in groups[:limit]],
        "groups_total": len(groups),
        "groups_with_no_refunds": no_refunds,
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


def sales_alerts(scope: Scope, branch_id: str | None = None) -> dict:
    """Open sales alerts (J4): products that sold below the forecast's low end days in a row, newest first."""
    rows = SalesAnomaly.objects.filter(status=SalesAnomaly.Status.OPEN)
    if (ids := scope.branches(branch_id)) is not None:
        rows = rows.filter(branch_id__in=ids)
    names = dict(DimProduct.objects.values_list("sku", "name"))
    return {
        "open": rows.count(),
        "newest": [
            {
                "branch_id": a.branch_id,
                "sku": a.sku,
                "name": names.get(a.sku, ""),
                "date": a.sale_date.isoformat(),
                "units_sold": a.actual_units,
                "expected_at_least": money(a.expected_low),
                "days_below": a.days_below,
            }
            for a in rows.order_by("-sale_date", "-days_below", "branch_id", "sku")[:MAX_ROWS]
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


CHART_KINDS = ("bar", "horizontal_bar", "stacked_bar", "line", "area", "pie", "scatter")
CHART_UNITS = ("money", "units", "percent", "count")
MAX_CHARTS = 2


def finite(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def chart_spec(
    kind: str,
    title: str,
    unit: str | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    categories: Sequence[str] = (),
    series: Sequence[dict] = (),
    points: Sequence[dict] = (),
) -> dict:
    """The ChartSpec the browser draws, checked here because the model writes it."""
    if kind not in CHART_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(CHART_KINDS)}")
    if not isinstance(title, str) or not title.strip() or len(title) > 80:
        raise ValueError("title must be 1 to 80 characters")
    if unit is not None and unit not in CHART_UNITS:
        raise ValueError(f"unit must be one of: {', '.join(CHART_UNITS)}")
    if any(label is not None and (not isinstance(label, str) or len(label) > 80) for label in (x_label, y_label)):
        raise ValueError("x_label and y_label must be text of at most 80 characters")
    spec = {"kind": kind, "title": title.strip(), "unit": unit, "x_label": x_label, "y_label": y_label,
            "categories": [], "series": [], "points": []}  # fmt: skip
    if kind == "scatter":
        if categories or series:
            raise ValueError("a scatter chart takes points, not categories or series")
        if not 2 <= len(points) <= 500:
            raise ValueError("a scatter chart takes 2 to 500 points")
        for point in points:
            if not (finite(point.get("x")) and finite(point.get("y"))):
                raise ValueError("every point needs a finite number for x and y")
            label = point.get("label")
            spec["points"].append({"x": point["x"], "y": point["y"], "label": label or None})
        return spec
    if points:
        raise ValueError(f"a {kind} chart takes categories and series, not points")
    if not 1 <= len(categories) <= 60 or not all(isinstance(c, str) and c for c in categories):
        raise ValueError("categories must be 1 to 60 non-empty names")
    # At most 6 slices: in a ring the 7th colour touches the 1st, and that pair fails the colour-blindness check.
    if kind == "pie" and (len(series) != 1 or len(categories) > 6):
        raise ValueError("a pie chart takes exactly 1 series and at most 6 slices; use bar for more")
    if not 1 <= len(series) <= 8:
        raise ValueError("a chart takes 1 to 8 series")
    names = [s.get("name") for s in series]
    if not all(isinstance(n, str) and n for n in names) or len(set(names)) != len(names):
        raise ValueError("every series needs its own non-empty name")
    for name, values in zip(names, (list(s.get("values") or []) for s in series), strict=True):
        if len(values) != len(categories):
            raise ValueError(f"series {name!r} has {len(values)} values for {len(categories)} categories")
        if not all(finite(v) for v in values):
            raise ValueError(f"series {name!r} must hold only finite numbers")
        if kind == "pie" and any(v < 0 for v in values):
            raise ValueError("pie slices cannot be negative")
        spec["series"].append({"name": name, "values": values})
    spec["categories"] = list(categories)
    return spec


def show_chart(scope: Scope, **spec) -> dict:
    return {"draw": chart_spec(**spec)}


def histogram(scope: Scope, title: str, values: list, bins: int | None = None, x_label: str | None = None) -> dict:
    """Equal-width bins counted by code, the last bin closed, drawn as a bar chart of the counts."""
    if not 5 <= len(values) <= 5000 or not all(finite(v) for v in values):
        raise ValueError("values must be 5 to 5000 finite numbers")
    bins = bins or min(20, max(3, math.ceil(math.log2(len(values))) + 1))  # Sturges
    if not isinstance(bins, int) or not 3 <= bins <= 20:
        raise ValueError("bins must be a whole number from 3 to 20")
    data = [Decimal(str(v)) for v in values]
    low = min(data).quantize(CENT, rounding=ROUND_FLOOR)
    width = max(((max(data) - low) / bins).quantize(CENT, rounding=ROUND_CEILING), CENT)
    edges = [low + width * i for i in range(bins + 1)]
    counts = [0] * bins
    for value in data:
        counts[min(int((value - low) / width), bins - 1)] += 1
    labels = [f"{a}-{b}" for a, b in pairwise(edges)]
    chart = chart_spec("bar", title, "count", x_label, "Count", labels, [{"name": "count", "values": counts}])
    return {"bin_edges": [str(e) for e in edges], "counts": counts, "draw": chart}


def describe(scope: Scope, values: list) -> dict:
    """Summary statistics of a list of figures; the standard deviation is the sample one."""
    if not 2 <= len(values) <= 5000 or not all(finite(v) for v in values):
        raise ValueError("values must be 2 to 5000 finite numbers")
    data = sorted(Decimal(str(v)) for v in values)
    p25, median, p75 = statistics.quantiles(data, n=4, method="inclusive")
    stats = {"mean": statistics.mean(data), "median": median, "min": data[0], "max": data[-1],
             "std_dev": statistics.stdev(data), "p25": p25, "p75": p75}  # fmt: skip
    return {"count": len(data), **{name: money(value) for name, value in stats.items()}}


@dataclass(frozen=True)
class Tool:
    run: Callable[..., dict]
    description: str
    schema: dict  # JSON schema of the input
    checked: tuple[str, ...] = ()  # arguments whose numbers must already be in a tool result


def props(**fields: str) -> dict:
    return {"type": "object", "properties": {name: {"type": "string", "description": t} for name, t in fields.items()}}


NUMBERS = {"type": "array", "items": {"type": "number"}}
LABEL = {"type": ["string", "null"], "maxLength": 80}
CHART_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"enum": list(CHART_KINDS)},
        "title": {"type": "string", "maxLength": 80, "description": "what is plotted and for when"},
        "unit": {"enum": [*CHART_UNITS, None], "description": "unit of the plotted values"},
        "x_label": LABEL,
        "y_label": LABEL,
        "categories": {"type": "array", "items": {"type": "string"}, "maxItems": 60,
                       "description": "x positions or slice names, in order; [] for scatter"},
        "series": {"type": "array", "maxItems": 8, "description": "one per group; values line up with categories",
                   "items": {"type": "object", "required": ["name", "values"],
                             "properties": {"name": {"type": "string"}, "values": NUMBERS}}},
        "points": {"type": "array", "maxItems": 500, "description": "scatter only",
                   "items": {"type": "object", "required": ["x", "y"],
                             "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "label": LABEL}}},
    },
    "required": ["kind", "title"],
}  # fmt: skip


DATE = "YYYY-MM-DD"
TOOLS = {
    "list_branches": Tool(list_branches, "Branches the user can see: id, name and region.", props()),
    "find_products": Tool(find_products, "Find products by name, SKU or category; returns SKU, name, category.",
                          props(search="Words to match; empty lists the first products")),
    "sales": Tool(sales, "Revenue, units and orders for a period, totalled and grouped by branch, product, category or "
                  "day. Dates default to today. Omit branch_id for all branches the user can see.",
                  props(date_from=DATE, date_to=DATE, branch_id="e.g. BR-01", sku="one product", category="category "
                        "name", group_by="branch, product, category or day")),
    "sales_history": Tool(sales_history,
                          "Orders, units sold, refunds and basket size from the individual sale and refund lines "
                          "(what the Sales history page lists), totalled and grouped by product, category, branch, "
                          "day or weekday, sorted by any measure. Use it for refunds (most or least refunded, "
                          "refunded amount, refunded orders, units_refunded_pct = share of units refunded, "
                          "amount_refunded_pct = share of money refunded; say which one you quote), order counts, "
                          "average order value, items per order and the busiest days or weekdays; use sales for "
                          "revenue and unit trends. A refund counts on the day it was made. With order asc on a "
                          "refund measure only groups that sold and had a refund are listed; groups_with_no_refunds "
                          "counts the groups with none.",
                          {"type": "object", "properties": {
                              **props(date_from=DATE, date_to=DATE, branch_id="e.g. BR-01", sku="one product",
                                      category="category name")["properties"],
                              "group_by": {"enum": [*HISTORY_GROUPS, "none"], "description": "default product"},
                              "sort_by": {"enum": list(HISTORY_METRICS), "description": "default sales_amount"},
                              "order": {"enum": ["desc", "asc"], "description": "default desc"},
                              "limit": {"type": "integer", "minimum": 1, "maximum": MAX_ROWS,
                                        "description": "groups to list, default 10"}}}),
    "stock": Tool(stock, "Current stock: lines counted, lines out of stock, and the lowest on-hand lines.",
                  props(branch_id="e.g. BR-01", sku="one product")),
    "reorders": Tool(reorders, "Pending reorder and transfer suggestions, largest first, with the reason.",
                     props(branch_id="e.g. BR-01")),
    "sales_alerts": Tool(sales_alerts, "Open sales alerts: products selling below the forecast's low end two or "
                         "more days in a row (an empty shelf, a wrong price or a supply gap), newest first.",
                         props(branch_id="e.g. BR-01")),
    "forecast": Tool(forecast, "Daily demand forecast for one product at one branch, with a total.",
                     props(branch_id="e.g. BR-01", sku="the product's SKU")),
    "calculate": Tool(calculate, "Work out a difference, ratio or percentage from figures you already have, "
                      "e.g. (1250.40 - 1100.00) / 1100.00 * 100. Use it for every derived number.",
                      props(expression="arithmetic with + - * / and brackets")),
    "describe": Tool(describe, "Count, mean, median, min, max, sample standard deviation and quartiles of a list "
                     "of figures from other tools.",
                     {"type": "object", "properties": {"values": NUMBERS}, "required": ["values"]}, ("values",)),
    "show_chart": Tool(show_chart, "Draw a chart under the answer from figures other tools returned. One measure "
                       "per chart. Returns the chart number.", CHART_SCHEMA, ("series", "points")),
    "histogram": Tool(histogram, "Draw the distribution of a list of figures from other tools (e.g. daily units) "
                      "as counts per equal-width bin; returns the bin edges and counts.",
                      {"type": "object", "required": ["title", "values"],
                       "properties": {"title": {"type": "string", "maxLength": 80}, "values": NUMBERS,
                                      "bins": {"type": "integer", "minimum": 3, "maximum": 20},
                                      "x_label": {"type": "string", "description": "what the values are"}}},
                      ("values",)),
}  # fmt: skip


@dataclass
class Answer:
    text: str
    status: str  # OK or REFUSED
    model: str
    latency_ms: int
    tools_used: list[str] = field(default_factory=list)
    charts: list[dict] = field(default_factory=list)


def system_prompt(scope: Scope) -> str:
    branches = "every branch" if scope.branch_ids is None else ", ".join(sorted(scope.branch_ids))
    return (
        "You are the analyst for a chain of shops, answering a manager's question about sales, stock, branches "
        f"and products. Today is {scope.today.isoformat()} ({scope.today:%A}). The user can see {branches}. "
        "Get every figure from the tools; never estimate, recall or invent one. For any change, share or average "
        "use the calculate tool and quote its result. Sales figures for today may still be incomplete. "
        "If the tools cannot answer, say so in one sentence. Answer in at most 6 short sentences or bullet lines "
        "starting with '- ', plain text, no tables or headings. Write amounts with 2 decimals and dates as YYYY-MM-DD. "
        "When a comparison, trend, breakdown or distribution is clearer as a picture, also call show_chart (or "
        "histogram for a distribution) with figures from the tools: at most 2 charts, one measure per chart, never "
        "two units on one chart. Use bar to compare branches or products, horizontal_bar for long names, line for "
        "daily or weekly trends, stacked_bar for parts of a whole across groups, pie only for up to 6 parts of one "
        "whole, scatter for how two measures relate. Still answer in text, without reading the chart out point by "
        "point."
    )


async def converse(
    question: str, scope: Scope, model: str, results: list, charts: list, on_tool: Callable[[str], None]
) -> ResultMessage | None:
    def handler(name: str, spec: Tool):
        async def run(args: dict) -> dict:
            on_tool(name)
            return await asyncio.to_thread(use_tool, name, scope, args, results, charts)

        return tool(name, spec.description, spec.schema)(run)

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


def use_tool(name: str, scope: Scope, args: dict, results: list, charts: list) -> dict:
    """Run one tool for Claude and return its MCP reply. The output joins results, the figures an answer may
    use; a drawn chart joins charts. Errors go back to Claude as text so it can fix the call."""
    spec = TOOLS[name]
    try:
        given = {k: v for k, v in args.items() if v not in ("", None)}
        if extra := figures([given.get(k) for k in spec.checked]) - allowed_numbers({"results": results}):
            shown = ", ".join(str(n) for n in sorted(extra)[:10])
            raise ValueError(f"these numbers are in no tool result yet: {shown}. Get them from a tool first.")
        output = spec.run(scope, **given)
        if drawn := output.pop("draw", None):
            if len(charts) >= MAX_CHARTS:
                raise ValueError(f"at most {MAX_CHARTS} charts per answer")
            charts.append(drawn)
            output |= {"chart": len(charts), "ok": True}
    except (ValueError, TypeError) as exc:
        return {"content": [{"type": "text", "text": f"Error: {exc}"}], "is_error": True}
    finally:
        connection.close()  # a worker thread's connection, opened by this call
    results.append(output)
    return {"content": [{"type": "text", "text": json.dumps(output, default=str)}]}


def figures(value) -> set[Decimal]:
    """Every number in a JSON value: numbers as given, sign dropped, and numbers written in its text."""
    if isinstance(value, str):
        return numbers_in(DATE_TEXT.sub("", value))
    if isinstance(value, int | float) and not isinstance(value, bool):
        return {abs(Decimal(str(value)))}
    if isinstance(value, list | tuple):
        return set().union(*map(figures, value))
    if isinstance(value, dict):
        return set().union(*map(figures, value.values()))
    return set()


def unchecked(
    text: str, question: str, scope: Scope, results: list, history: Sequence[dict] = (), charts: Sequence[dict] = ()
) -> set[Decimal]:
    """Numbers in the answer's text or charts that no tool result, the question or today's date holds."""
    # Numbers in earlier answers were checked when those answers were given.
    allowed = allowed_numbers({"results": results, "question": question, "history": list(history),
                               "today": scope.today.isoformat(),
                               "yesterday": (scope.today - timedelta(days=1)).isoformat()})  # fmt: skip
    # ponytail: counting rows in a returned list ("9 lines at 1 unit") is allowed up to the longest list's length.
    allowed |= {Decimal(n) for n in range(1, longest_list(results) + 1)}
    return figures([text, *charts]) - allowed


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
        charts: list = []
        prompt = asked if attempt == 1 else f"{asked}\n\n(Use only figures returned by the tools.)"
        try:
            reply = asyncio.run(asyncio.wait_for(converse(prompt, scope, settings.CLAUDE_MODEL, results, charts, step),
                                                 TIMEOUT_SECONDS))  # fmt: skip
        except Exception as exc:  # the SDK raises its own errors, TimeoutError and bare Exception
            log.warning("analyst attempt %d failed: %r", attempt, exc)
            continue
        if reply is None or reply.is_error or not reply.result:
            log.warning("analyst attempt %d: no answer", attempt)
            continue
        if extra := unchecked(reply.result, question, scope, results, history, charts):
            log.warning("analyst attempt %d: numbers not in any tool result: %s", attempt, sorted(extra))
            continue
        return Answer(reply.result.strip(), "OK", settings.CLAUDE_MODEL, elapsed(started), sorted(set(used)), charts)
    return Answer(REFUSAL, "REFUSED", settings.CLAUDE_MODEL, elapsed(started), sorted(set(used)))


def elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)

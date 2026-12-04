import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import connection, transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth

from .models import (
    AggSalesDaily,
    AggSalesMonthly,
    DimBranch,
    DimProduct,
    DirtyDay,
    FactSalesLine,
    FactStockDaily,
    Status,
    StockCurrent,
)

FINAL_AFTER_DAYS = 3
CENT = Decimal("0.01")
SALE_ORDERS = Count("order_id", distinct=True, filter=Q(entry_type=FactSalesLine.EntryType.SALE))


def day_status(day: date, today: date) -> str:
    return Status.FINAL if day < today - timedelta(days=FINAL_AFTER_DAYS) else Status.PROVISIONAL


def month_bounds(month: str) -> tuple[date, date]:
    year, number = map(int, month.split("-"))
    return date(year, number, 1), date(year, number, calendar.monthrange(year, number)[1])


def lock_until_commit(*key) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [":".join(map(str, key))])


@transaction.atomic
def recompute_day(branch_id: str, day: date, today: date) -> None:
    lock_until_commit("agg_sales_daily", branch_id, day)
    AggSalesDaily.objects.filter(branch_id=branch_id, sale_date=day).delete()
    per_sku = (
        FactSalesLine.objects.filter(branch_id=branch_id, sale_date=day)
        .values("sku")
        .annotate(units=Sum("qty"), revenue=Sum("net_amount"), order_count=SALE_ORDERS)
    )
    status = day_status(day, today)
    AggSalesDaily.objects.bulk_create(
        AggSalesDaily(branch_id=branch_id, sale_date=day, status=status, **row) for row in per_sku
    )


@transaction.atomic
def recompute_month(branch_id: str, month: str, today: date) -> None:
    lock_until_commit("agg_sales_monthly", branch_id, month)
    first, last = month_bounds(month)
    daily = AggSalesDaily.objects.filter(branch_id=branch_id, sale_date__range=(first, last)).aggregate(
        revenue=Sum("revenue"),
        units=Sum("units"),
        provisional=Count("sale_date", filter=Q(status=Status.PROVISIONAL)),
    )
    if daily["revenue"] is None:
        AggSalesMonthly.objects.filter(branch_id=branch_id, month=month).delete()
        return
    closed_days = AggSalesDaily.objects.filter(branch_id=branch_id, sale_date__range=(first, last)).values("sale_date")
    orders = FactSalesLine.objects.filter(branch_id=branch_id, sale_date__in=closed_days).aggregate(n=SALE_ORDERS)["n"]
    final = last < today and daily["provisional"] == 0
    AggSalesMonthly.objects.update_or_create(
        branch_id=branch_id,
        month=month,
        defaults={
            "revenue": daily["revenue"],
            "units": daily["units"],
            "orders": orders,
            "avg_basket": basket(daily["revenue"], orders),
            "status": Status.FINAL if final else Status.PROVISIONAL,
        },
    )


def clear_dirty_if_unchanged(branch_id: str, day: date, marked_at) -> None:
    DirtyDay.objects.filter(branch_id=branch_id, sale_date=day, marked_at=marked_at).delete()


def day_close(today: date) -> str:
    yesterday = today - timedelta(days=1)
    days = {
        (b, d): m
        for b, d, m in DirtyDay.objects.filter(sale_date__lt=today).values_list("branch_id", "sale_date", "marked_at")
    }
    for branch_id in DimBranch.objects.values_list("branch_id", flat=True):
        days.setdefault((branch_id, yesterday), None)
    for (branch_id, day), marked_at in sorted(days.items()):
        with transaction.atomic():
            recompute_day(branch_id, day, today)
            clear_dirty_if_unchanged(branch_id, day, marked_at)
    finalised = AggSalesDaily.objects.filter(
        sale_date__lt=today - timedelta(days=FINAL_AFTER_DAYS), status=Status.PROVISIONAL
    ).update(status=Status.FINAL)
    FactStockDaily.objects.bulk_create(
        [
            FactStockDaily(
                branch_id=s.branch_id,
                sku=s.sku,
                stock_date=yesterday,
                closing_on_hand=s.on_hand,
                stockout_flag=s.on_hand <= 0,
            )
            for s in StockCurrent.objects.all()
        ],
        update_conflicts=True,
        unique_fields=["branch_id", "sku", "stock_date"],
        update_fields=["closing_on_hand", "stockout_flag"],
    )
    months = {(branch_id, day.strftime("%Y-%m")) for branch_id, day in days}
    for branch_id, month in sorted(months):
        recompute_month(branch_id, month, today)
    return f"{len(days)} branch-days recomputed, {finalised} rows made FINAL, {len(months)} branch-months updated"


def month_close(today: date) -> str:
    months = AggSalesDaily.objects.annotate(month=TruncMonth("sale_date")).values_list("branch_id", "month").distinct()
    keys = sorted({(branch_id, month.strftime("%Y-%m")) for branch_id, month in months})
    for branch_id, month in keys:
        recompute_month(branch_id, month, today)
    return f"{len(keys)} branch-months recomputed"


def basket(revenue: Decimal, orders: int) -> Decimal:
    return (revenue / orders).quantize(Decimal("0.01")) if orders else Decimal("0.00")


def daily_sales(branch_id: str | None, first: date, last: date, today: date) -> list[dict]:
    """One row per day, newest first; today live from the facts. branch_id None is the company, as ALL."""
    facts = FactSalesLine.objects.filter(sale_date__range=(first, last))
    closed = AggSalesDaily.objects.filter(sale_date__range=(first, min(last, today - timedelta(days=1))))
    if branch_id:
        facts, closed = facts.filter(branch_id=branch_id), closed.filter(branch_id=branch_id)
    orders = dict(facts.values("sale_date").annotate(n=SALE_ORDERS).values_list("sale_date", "n"))
    days = {
        row["sale_date"]: row
        for row in closed.values("sale_date").annotate(
            revenue=Sum("revenue"),
            units=Sum("units"),
            provisional=Count("sku", filter=Q(status=Status.PROVISIONAL)),
        )
    }
    for row in days.values():
        row["status"] = Status.PROVISIONAL if row["provisional"] else Status.FINAL
    if first <= today <= last:
        live = facts.filter(sale_date=today).aggregate(revenue=Sum("net_amount"), units=Sum("qty"))
        days[today] = {
            "revenue": live["revenue"] or Decimal("0.00"),
            "units": live["units"] or 0,
            "status": Status.PROVISIONAL,
        }
    return [
        {
            "period": day.isoformat(),
            "branch_id": branch_id or "ALL",
            "revenue": f"{row['revenue']:.2f}",
            "units": row["units"],
            "orders": orders.get(day, 0),
            "avg_basket": f"{basket(row['revenue'], orders.get(day, 0)):.2f}",
            "status": row["status"],
        }
        for day, row in sorted(days.items(), reverse=True)
    ]


def closed_days(month: str, today: date) -> int:
    """Days of a YYYY-MM month that agg_sales_monthly covers: all of a past month, up to yesterday for the
    current one, none for a future one. BranchDashboard.tsx still carries its own copy of this rule."""
    first, last = month_bounds(month)
    if today < first:
        return 0
    return last.day if today > last else (today - first).days


def monthly_sales(branch_id: str | None, first: str, last: str, today: date) -> list[dict]:
    """One row per YYYY-MM month from agg_sales_monthly, newest first. That table holds closed days only,
    so the current month runs to yesterday. branch_id None is the company, as ALL: the sum of the branches."""
    months = AggSalesMonthly.objects.filter(month__range=(first, last))
    if branch_id:
        months = months.filter(branch_id=branch_id)
    rows = (
        months.values("month")
        .annotate(
            revenue=Sum("revenue"),
            units=Sum("units"),
            orders=Sum("orders"),
            provisional=Count("branch_id", filter=Q(status=Status.PROVISIONAL)),
        )
        .order_by("-month")
    )
    return [
        {
            "period": r["month"],
            "branch_id": branch_id or "ALL",
            "revenue": f"{r['revenue']:.2f}",
            "units": r["units"],
            "orders": r["orders"],
            "avg_basket": f"{basket(r['revenue'], r['orders']):.2f}",
            "status": Status.PROVISIONAL if r["provisional"] else Status.FINAL,
            "closed_days": (days := closed_days(r["month"], today)),
            "revenue_per_day": f"{(r['revenue'] / days).quantize(CENT, ROUND_HALF_UP)}" if days else None,
        }
        for r in rows
    ]


def branch_compare(month: str | None) -> list[dict]:
    """One row per branch for a YYYY-MM month, biggest revenue first, with growth vs the same month last year.
    month None is every month added up, which has no last year to compare with."""
    months, stock_days, last_year = AggSalesMonthly.objects.all(), FactStockDaily.objects.all(), {}
    if month:
        year, number = map(int, month.split("-"))
        months = months.filter(month=month)
        stock_days = stock_days.filter(stock_date__range=month_bounds(month))
        last_year = dict(
            AggSalesMonthly.objects.filter(month=f"{year - 1}-{number:02d}").values_list("branch_id", "revenue")
        )
    names = dict(DimBranch.objects.values_list("branch_id", "name"))
    stockouts = dict(
        stock_days.filter(stockout_flag=True).values("branch_id").annotate(n=Count("sku")).values_list("branch_id", "n")
    )
    rows = (
        months.values("branch_id")
        .annotate(
            revenue=Sum("revenue"),
            units=Sum("units"),
            orders=Sum("orders"),
            provisional=Count("month", filter=Q(status=Status.PROVISIONAL)),
        )
        .order_by("-revenue", "branch_id")
    )
    return [
        {
            "branch_id": (branch_id := r["branch_id"]),
            "name": names.get(branch_id, ""),
            "revenue": f"{r['revenue']:.2f}",
            "units": r["units"],
            "orders": r["orders"],
            "avg_basket": f"{basket(r['revenue'], r['orders']):.2f}",
            "growth_vs_last_year": (
                f"{r['revenue'] / last_year[branch_id] - 1:.3f}" if last_year.get(branch_id) else None
            ),
            "stockout_days": stockouts.get(branch_id, 0),
            "status": Status.PROVISIONAL if r["provisional"] else Status.FINAL,
        }
        for r in rows
    ]


def top_skus(branch_id: str | None, first: date | None, last: date, limit: int) -> list[dict]:
    """Best sellers by revenue over closed days; branch_id None is the company, first None is from the start."""
    sales = AggSalesDaily.objects.filter(sale_date__lte=last)
    if first:
        sales = sales.filter(sale_date__gte=first)
    if branch_id:
        sales = sales.filter(branch_id=branch_id)
    top = list(
        sales.values("sku").annotate(units=Sum("units"), revenue=Sum("revenue")).order_by("-revenue", "sku")[:limit]
    )
    products = {p.sku: p for p in DimProduct.objects.filter(sku__in=[t["sku"] for t in top])}
    return [
        {
            "sku": t["sku"],
            "name": products[t["sku"]].name if t["sku"] in products else "",
            "category_name": products[t["sku"]].category_name if t["sku"] in products else "",
            "units": t["units"],
            "revenue": f"{t['revenue']:.2f}",
        }
        for t in top
    ]

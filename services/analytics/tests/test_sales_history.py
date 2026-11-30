import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from insights import analyst
from insights.analyst import Scope
from reporting.models import DimProduct, FactSalesLine

MINE, THEIRS = "BR-9901", "BR-9902"
TUESDAY = date(2026, 3, 10)
MONDAY = TUESDAY - timedelta(days=1)
PRODUCTS = {"COLA": ("Drinks", "1.50"), "WATER": ("Drinks", "1.00"), "BREAD": ("Bakery", "2.00"),
            "CHIPS": ("Snacks", "2.00")}  # fmt: skip


def lines(order, branch_id, day, entry_type, *items):
    for line_no, (sku, qty) in enumerate(items, 1):
        sign = 1 if entry_type == "SALE" else -1
        FactSalesLine.objects.create(
            order_id=order, line_no=line_no, entry_type=entry_type, branch_id=branch_id, sku=f"TEST-{sku}",
            sale_date=day, qty=sign * qty, net_amount=sign * qty * Decimal(PRODUCTS[sku][1]),
        )  # fmt: skip


def seed():
    for sku, (category, _) in PRODUCTS.items():
        DimProduct.objects.create(sku=f"TEST-{sku}", name=f"Test {sku.title()}", category_id=uuid.uuid4(),
                                  category_name=category)  # fmt: skip
    old, o1, o2, o4 = (uuid.uuid4() for _ in range(4))
    lines(old, MINE, TUESDAY - timedelta(days=5), "SALE", ("CHIPS", 2))
    lines(o1, MINE, MONDAY, "SALE", ("COLA", 4), ("BREAD", 1))
    lines(o2, MINE, TUESDAY, "SALE", ("COLA", 2), ("WATER", 3))
    lines(o4, THEIRS, TUESDAY, "SALE", ("COLA", 5))
    # Whole orders refunded on Tuesday, as the Sales history page does; the chips were sold before the period.
    lines(o1, MINE, TUESDAY, "REFUND", ("COLA", 4), ("BREAD", 1))
    lines(o4, THEIRS, TUESDAY, "REFUND", ("COLA", 5))
    lines(old, MINE, TUESDAY, "REFUND", ("CHIPS", 2))


def history(scope=None, **args):
    return analyst.sales_history(scope or Scope(None, TUESDAY), date_from=MONDAY.isoformat(), **args)


@pytest.mark.django_db
def test_totals_count_orders_refunds_and_basket_size():
    seed()
    assert history(group_by="none")["total"] == {
        "orders": 3, "units_sold": 15, "sales_amount": "21.50", "refunded_orders": 3, "units_refunded": 12,
        "refund_amount": "19.50", "units_refunded_pct": "80.00",
        "amount_refunded_pct": "90.70", "net_amount": "2.00", "avg_order_value": "7.17",
        "items_per_order": "5.00",
    }  # fmt: skip
    mine = history(Scope({MINE}, TUESDAY), group_by="none")["total"]
    assert (mine["orders"], mine["refunded_orders"], mine["refund_amount"], mine["units_refunded_pct"]) == (
        2, 2, "12.00", "70.00",
    )  # fmt: skip
    with pytest.raises(ValueError, match="No access"):
        history(Scope({MINE}, TUESDAY), branch_id=THEIRS)


@pytest.mark.django_db
def test_most_refunded_products_come_first():
    seed()
    result = history(sort_by="units_refunded")
    assert [(g["name"], g["units_refunded"]) for g in result["groups"]] == [
        ("Test Cola", 9), ("Test Chips", 2), ("Test Bread", 1), ("Test Water", 0),
    ]  # fmt: skip
    cola, water = result["groups"][0], result["groups"][-1]
    assert (cola["units_refunded_pct"], cola["refund_amount"]) == ("81.82", "13.50")
    assert (water["refund_amount"], water["units_refunded_pct"]) == ("0.00", "0.00")
    assert result["groups_with_no_refunds"] == 1


@pytest.mark.django_db
def test_least_refunded_lists_only_products_that_sold_and_counts_the_unrefunded():
    seed()
    result = history(sort_by="units_refunded", order="asc")
    assert [g["sku"] for g in result["groups"]] == ["TEST-BREAD", "TEST-COLA"]
    assert (result["groups_total"], result["groups_with_no_refunds"]) == (2, 1)


@pytest.mark.django_db
def test_weekday_and_category_groups_count_each_order_once():
    seed()
    weekdays = history(group_by="weekday", sort_by="avg_order_value")["groups"]
    assert [(g["weekday"], g["orders"], g["avg_order_value"], g["items_per_order"]) for g in weekdays] == [
        ("Monday", 1, "8.00", "5.00"), ("Tuesday", 2, "6.75", "5.00"),
    ]  # fmt: skip
    busiest = history(group_by="weekday", sort_by="orders", limit=1)
    assert ([g["weekday"] for g in busiest["groups"]], busiest["groups_total"]) == (["Tuesday"], 2)

    drinks = history(group_by="category", category="drink")["groups"]
    assert [(g["category"], g["orders"], g["sales_amount"], g["avg_order_value"]) for g in drinks] == [
        ("Drinks", 3, "19.50", "6.50"),
    ]  # fmt: skip
    with pytest.raises(ValueError):
        history(group_by="month")

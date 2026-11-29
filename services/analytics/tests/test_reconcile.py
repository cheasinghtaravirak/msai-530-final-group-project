import uuid
from datetime import date
from decimal import Decimal

import pytest
from reporting import reconcile
from reporting.models import FactSalesLine

pytestmark = pytest.mark.django_db

BRANCH = "BR-9901"
TODAY = date(2024, 3, 10)  # before the seeded history, so only this test's rows are on these days
YESTERDAY = date(2024, 3, 9)


def line(order_id, entry_type, day, amount):
    sign = 1 if entry_type == "SALE" else -1
    FactSalesLine.objects.create(
        order_id=order_id,
        line_no=1,
        entry_type=entry_type,
        branch_id=BRANCH,
        sku="TEST-COLA",
        sale_date=day,
        qty=sign,
        net_amount=sign * Decimal(amount),
    )


def test_totals_count_sales_and_net_refunds_on_the_refund_day():
    sold_yesterday, sold_today = uuid.uuid4(), uuid.uuid4()
    line(sold_yesterday, "SALE", YESTERDAY, "5.00")
    line(sold_today, "SALE", TODAY, "3.00")
    line(sold_yesterday, "REFUND", TODAY, "5.00")  # a refund counts on its own day, like Order's summary

    assert reconcile.analytics_totals(YESTERDAY)[BRANCH] == (1, Decimal("5.00"))
    assert reconcile.analytics_totals(TODAY)[BRANCH] == (1, Decimal("-2.00"))


def test_reconcile_rereads_kafka_only_on_a_mismatch(monkeypatch):
    line(uuid.uuid4(), "SALE", TODAY, "3.00")
    order = {YESTERDAY: {}, TODAY: {BRANCH: (1, Decimal("3.00"))}}
    monkeypatch.setattr(reconcile, "order_totals", lambda day: order[day])
    calls = []

    def fake_reread(since):
        calls.append(since)
        line(uuid.uuid4(), "SALE", TODAY, "4.50")  # the missed event, applied by the re-read
        return 12, 0, True

    monkeypatch.setattr(reconcile, "reread", fake_reread)

    assert reconcile.reconcile(TODAY) == "2024-03-09 and 2024-03-10: every branch matches Order"
    assert calls == []

    order[TODAY] = {BRANCH: (2, Decimal("7.50"))}
    message = reconcile.reconcile(TODAY)

    assert str(calls[0]) == "2024-03-09 23:00:00+07:00"  # an hour before the day that is off
    assert message.splitlines() == [
        "2024-03-10: BR-9901 1 orders $3.00 vs Order 2 orders $7.50",
        "Re-read 12 order events from Kafka since 2024-03-09 23:00: restored 1 sales lines",
        "Now every branch matches Order",
    ]

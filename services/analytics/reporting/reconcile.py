"""J1 reconcile (design doc §8.2, S7): find sales events Analytics missed and re-read them from Kafka.

For yesterday and today, compare each branch's order count and net total in fact_sales_line with
Order's /internal/sales-summary. On a mismatch, read order.completed and order.refunded again from
an hour before the earliest day that is off, with a consumer outside the main group (its offsets
stay untouched), and re-apply every event through the normal handler. The handler skips lines that
are already stored. It runs even for events marked processed, so a lost fact row comes back too.
Nothing is sent anywhere; day_close then recomputes the days the handler marked dirty.
"""

import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
from confluent_kafka import Consumer, TopicPartition
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from retail_common.consumer import HANDLERS
from retail_common.kafka import consumer_config
from retail_common.models import ProcessedEvent
from retail_common.topics import topic_for

from . import handlers  # noqa: F401 - registers the order handlers apply_event needs
from .models import FactSalesLine

log = logging.getLogger(__name__)

EVENT_TYPES = ("order.completed", "order.refunded")
MARGIN = timedelta(hours=1)
REREAD_SECONDS = 120

Totals = dict[str, tuple[int, Decimal]]  # branch_id -> (order count, net total)


def order_totals(day: date) -> Totals:
    response = httpx.get(
        f"{settings.ORDER_URL}/internal/sales-summary",
        params={"date": day.isoformat()},
        headers={"X-Service-Token": settings.SERVICE_TOKEN},
        timeout=10,
    )
    response.raise_for_status()
    return {r["branch_id"]: (r["order_count"], Decimal(r["total_amount"])) for r in response.json()}


def analytics_totals(day: date) -> Totals:
    """The same numbers from our facts: refund lines are dated on the refund day, like Order nets them."""
    rows = (
        FactSalesLine.objects.filter(sale_date=day)
        .values("branch_id")
        .annotate(orders=Count("order_id", filter=Q(entry_type="SALE"), distinct=True), total=Sum("net_amount"))
    )
    return {r["branch_id"]: (r["orders"], r["total"]) for r in rows}


def mismatches(day: date) -> dict[str, tuple[tuple[int, Decimal], tuple[int, Decimal]]]:
    """Branches whose totals differ: branch_id -> (analytics, order)."""
    ours, theirs = analytics_totals(day), order_totals(day)
    zero = (0, Decimal("0.00"))
    return {
        branch: (ours.get(branch, zero), theirs.get(branch, zero))
        for branch in sorted(ours.keys() | theirs.keys())
        if ours.get(branch, zero) != theirs.get(branch, zero)
    }


def reapply(envelope: dict) -> None:
    """Like apply_event, but without skipping events already marked processed: the handler is idempotent."""
    if envelope.get("event_type") not in EVENT_TYPES:
        return
    with transaction.atomic():
        ProcessedEvent.objects.get_or_create(
            event_id=envelope["event_id"], defaults={"event_type": envelope["event_type"]}
        )
        HANDLERS[envelope["event_type"]](envelope)


def reread(since: datetime) -> tuple[int, int, bool]:
    """Re-apply every order event from `since` to the end of each partition as it was when we started.

    Returns (events read, events that failed, finished before the time limit).
    """
    consumer = Consumer(consumer_config(f"{settings.SERVICE_NAME}-reconcile-{uuid.uuid4().hex[:8]}"))
    read = failed = 0
    try:
        since_ms = int(since.timestamp() * 1000)
        partitions = [
            TopicPartition(name, p, since_ms)
            for name in sorted({topic_for(t).name for t in EVENT_TYPES})
            for p in consumer.list_topics(name, timeout=10).topics[name].partitions
        ]
        ends = {(tp.topic, tp.partition): consumer.get_watermark_offsets(tp, timeout=10)[1] for tp in partitions}
        # offset -1: nothing at or after `since` in that partition.
        starts = [tp for tp in consumer.offsets_for_times(partitions, timeout=10) if 0 <= tp.offset]
        todo = {(tp.topic, tp.partition) for tp in starts if tp.offset < ends[(tp.topic, tp.partition)]}
        consumer.assign([tp for tp in starts if (tp.topic, tp.partition) in todo])

        deadline = time.monotonic() + REREAD_SECONDS
        while todo and time.monotonic() < deadline:
            msg = consumer.poll(1.0)
            if msg is None or msg.error():
                continue
            if msg.value() is not None:
                read += 1
                try:
                    reapply(json.loads(msg.value()))
                except Exception:  # one bad event (the main consumer sent it to the DLQ) must not stop the rest
                    failed += 1
                    log.exception("Reconcile could not apply %s offset %s", msg.topic(), msg.offset())
            if msg.offset() + 1 >= ends[(msg.topic(), msg.partition())]:
                todo.discard((msg.topic(), msg.partition()))
        return read, failed, not todo
    finally:
        consumer.close()


def describe(off: dict) -> str:
    return "; ".join(
        f"{branch} {ours[0]} orders ${ours[1]:.2f} vs Order {theirs[0]} orders ${theirs[1]:.2f}"
        for branch, (ours, theirs) in off.items()
    )


def reconcile(today: date) -> str:
    days = [today - timedelta(days=1), today]
    before = {day: mismatches(day) for day in days}
    if not any(before.values()):
        return f"{days[0]} and {days[1]}: every branch matches Order"

    lines = [f"{day}: {describe(off)}" for day, off in before.items() if off]
    earliest = min(day for day, off in before.items() if off)
    since = datetime.combine(earliest, datetime.min.time(), tzinfo=timezone.get_current_timezone()) - MARGIN
    stored = FactSalesLine.objects.filter(sale_date__gte=earliest).count
    lines_before = stored()
    read, failed, finished = reread(since)
    restored = stored() - lines_before
    lines.append(
        f"Re-read {read} order events from Kafka since {since:%Y-%m-%d %H:%M}: restored {restored} sales lines"
    )
    if failed:
        lines.append(f"{failed} could not be applied (see the log)")
    if not finished:
        lines.append(f"Stopped after {REREAD_SECONDS} s before reaching the end of the topics")

    after = {day: mismatches(day) for day in days}
    still = [f"{day}: {describe(off)}" for day, off in after.items() if off]
    lines.append("Still off: " + " | ".join(still) if still else "Now every branch matches Order")
    message = "\n".join(lines)
    log.warning("Reconcile found a mismatch:\n%s", message)
    return message

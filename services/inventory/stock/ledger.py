from dataclasses import dataclass
from datetime import datetime

from django.db import connection, transaction

from retail_common.events import publish_event

from .models import MovementReason, StockLevel, StockMovement

MOVE = """
WITH movement AS (
    INSERT INTO stock_movement
        (movement_id, branch_id, sku, qty_delta, reason, source_ref, source_line, note, created_by, occurred_at)
    VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (source_ref, source_line, branch_id, reason) DO NOTHING
    RETURNING branch_id, sku, qty_delta
)
INSERT INTO stock_level (branch_id, sku, on_hand, on_order, version, updated_at)
SELECT branch_id, sku, qty_delta, GREATEST(%s, 0), 1, now() FROM movement
ON CONFLICT (branch_id, sku) DO UPDATE
    SET on_hand = stock_level.on_hand + EXCLUDED.on_hand,
        on_order = GREATEST(stock_level.on_order + %s, 0),
        version = stock_level.version + 1,
        updated_at = now()
RETURNING on_hand, on_order, version
"""

# A purchase order changes on_order only, so it writes no movement (design doc §6.3 E8).
# GREATEST: seeded on_order may not match open POs, and a receipt must never fail on it.
ORDER = """
INSERT INTO stock_level (branch_id, sku, on_hand, on_order, version, updated_at)
VALUES (%s, %s, 0, GREATEST(%s, 0), 1, now())
ON CONFLICT (branch_id, sku) DO UPDATE
    SET on_order = GREATEST(stock_level.on_order + %s, 0), version = stock_level.version + 1, updated_at = now()
RETURNING on_hand, on_order, version
"""
ON_ORDER_REASON = "PURCHASE_ORDER"


@dataclass(frozen=True)
class Cause:
    reason: str
    source_ref: str
    source_line: int


def move_stock(
    branch_id: str,
    sku: str,
    qty_delta: int,
    cause: Cause,
    occurred_at: datetime | str,
    *,
    note: str = "",
    created_by: str | None = None,
    on_order_delta: int = 0,
) -> StockLevel | None:
    """Write one movement and apply it to stock_level, once per (source_ref, source_line, branch, reason)."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            MOVE,
            [
                branch_id,
                sku,
                qty_delta,
                cause.reason,
                str(cause.source_ref),
                cause.source_line,
                note,
                created_by,
                occurred_at,
                on_order_delta,
                on_order_delta,
            ],
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return publish_level(branch_id, sku, qty_delta, cause.reason, row, occurred_at)


@dataclass(frozen=True)
class Shortage:
    sku: str
    requested: int
    on_hand: int


class InsufficientStock(Exception):
    def __init__(self, shortages: list[Shortage]):
        super().__init__(shortages)
        self.shortages = shortages


def locked_on_hand(branch_id: str, skus) -> dict[str, int]:
    """Lock the branch's stock rows for these SKUs and return their counts. A SKU with no row is absent.

    Every writer of more than one row calls this first, so they all lock in the database's SKU order and
    cannot deadlock each other.
    """
    rows = StockLevel.objects.select_for_update().filter(branch_id=branch_id, sku__in=list(skus)).order_by("sku")
    return dict(rows.values_list("sku", "on_hand"))


def deduct_sale(order_id: str, branch_id: str, lines: list[dict], occurred_at: datetime | str) -> bool:
    """Deduct every line or none. False when this order was already deducted. Raises InsufficientStock."""
    need: dict[str, int] = {}
    for line in lines:
        need[line["sku"]] = need.get(line["sku"], 0) + line["qty"]
    with transaction.atomic():
        on_hand = locked_on_hand(branch_id, need)
        sold = StockMovement.objects.filter(source_ref=str(order_id), branch_id=branch_id, reason=MovementReason.SALE)
        if sold.exists():
            return False
        short = [
            Shortage(sku, need[sku], on_hand.get(sku, 0))
            for sku in sorted(need)
            if need[sku] > max(on_hand.get(sku, 0), 0)
        ]
        if short:
            raise InsufficientStock(short)
        for line in lines:
            cause = Cause(MovementReason.SALE, str(order_id), line["line_no"])
            move_stock(branch_id, line["sku"], -line["qty"], cause, occurred_at)
    return True


def change_on_order(branch_id: str, sku: str, delta: int, occurred_at: datetime | str) -> StockLevel:
    """Raise or lower on_order without a movement. The caller makes it idempotent (e.g. UNIQUE recommendation_id)."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ORDER, [branch_id, sku, delta, delta])
        return publish_level(branch_id, sku, 0, ON_ORDER_REASON, cursor.fetchone(), occurred_at)


def publish_level(branch_id: str, sku: str, qty_delta: int, reason: str, row, occurred_at) -> StockLevel:
    on_hand, on_order, version = row
    publish_event(
        "stock.adjusted",
        {
            "branch_id": branch_id,
            "sku": sku,
            "qty_delta": qty_delta,
            "reason": reason,
            "on_hand": on_hand,
            "on_order": on_order,
            "version": version,
            "occurred_at": occurred_at,
        },
        key=f"{branch_id}:{sku}",
    )
    return StockLevel(branch_id=branch_id, sku=sku, on_hand=on_hand, on_order=on_order, version=version)

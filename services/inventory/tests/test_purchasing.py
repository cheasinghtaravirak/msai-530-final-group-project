import uuid

import purchasing.handlers  # noqa: F401
import pytest
from purchasing.models import PoLine, PurchaseOrder
from stock.models import StockLevel

from retail_common.auth import BRANCH_MANAGER
from retail_common.consumer import apply_event
from retail_common.events import build_envelope
from retail_common.models import Outbox
from tests.test_stock import BRANCH, BREAD, COLA, OTHER_BRANCH, client_for, known_skus, receipt_body  # noqa: F401

pytestmark = pytest.mark.django_db


def approved(qty=24, sku=COLA, type="REORDER", recommendation_id=None):
    return build_envelope(
        "replenishment.approved",
        {
            "recommendation_id": recommendation_id or str(uuid.uuid4()),
            "type": type,
            "branch_id": BRANCH,
            "sku": sku,
            "qty": qty,
            "supplier_id": str(uuid.uuid4()),
            "source_branch_id": None,
            "approved_by": str(uuid.uuid4()),
            "approved_at": "2026-11-29T08:00:00+07:00",
        },
    )


def level(sku=COLA):
    row = StockLevel.objects.filter(branch_id=BRANCH, sku=sku).first()
    return (row.on_hand, row.on_order) if row else None


def test_an_approved_reorder_becomes_one_po_and_raises_on_order():
    event = approved(qty=24)

    apply_event(event)
    apply_event(event | {"event_id": str(uuid.uuid4())})  # redelivered under a new event id
    apply_event(approved(type="TRANSFER"))

    po = PurchaseOrder.objects.get(branch_id=BRANCH)
    assert (po.status, str(po.recommendation_id)) == ("OPEN", event["payload"]["recommendation_id"])
    assert list(po.lines.values_list("sku", "qty_ordered", "qty_received")) == [(COLA, 24, 0)]
    assert level() == (0, 24)
    published = Outbox.objects.filter(event_type="stock.adjusted", key=f"{BRANCH}:{COLA}").order_by("created_at").last()
    assert (published.envelope["payload"]["on_order"], published.envelope["payload"]["reason"]) == (
        24,
        "PURCHASE_ORDER",
    )


def test_receiving_against_a_po_moves_stock_from_on_order_to_on_hand():
    apply_event(approved(qty=24))
    po_id = str(PurchaseOrder.objects.get(branch_id=BRANCH).po_id)
    manager = client_for(BRANCH_MANAGER)

    def receive(qty, sku=COLA, **fields):
        body = receipt_body(po_id=po_id, lines=[{"sku": sku, "qty": qty}]) | fields
        return manager.post("/receipts", body, format="json")

    first = receive(10)
    assert first.status_code == 201 and first.json()["po_id"] == po_id
    assert (level(), PurchaseOrder.objects.get(pk=po_id).status) == ((10, 14), "PARTIAL")

    assert receive(15).json()["error"]["details"] == {COLA: ["At most 14 left to receive."]}
    assert receive(1, sku=BREAD).json()["error"]["details"] == {BREAD: ["Not on this purchase order."]}
    assert receive(1, branch_id=OTHER_BRANCH).status_code == 403
    assert level() == (10, 14)

    assert receive(14).status_code == 201
    assert (level(), PurchaseOrder.objects.get(pk=po_id).status) == ((24, 0), "RECEIVED")
    assert PoLine.objects.get(po_id=po_id).qty_received == 24
    assert receive(1).json()["error"]["code"] == "PO_CLOSED"


def test_purchase_orders_list_with_names_and_branch_scope():
    apply_event(approved(qty=12, sku=BREAD))
    manager = client_for(BRANCH_MANAGER)

    body = manager.get("/purchase-orders", {"branch_id": BRANCH, "status": "OPEN"}).json()

    assert body["count"] == 1
    assert body["results"][0]["lines"] == [{"sku": BREAD, "name": "Test bread", "qty_ordered": 12, "qty_received": 0}]
    assert manager.get("/purchase-orders", {"branch_id": BRANCH, "status": "RECEIVED"}).json()["count"] == 0
    assert client_for(BRANCH_MANAGER, OTHER_BRANCH).get("/purchase-orders", {"branch_id": BRANCH}).status_code == 403
    assert client_for(BRANCH_MANAGER, OTHER_BRANCH).get("/purchase-orders").json()["count"] == 0

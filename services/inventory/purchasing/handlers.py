import logging

from stock.ledger import change_on_order

from retail_common.consumer import handles

from .models import PoLine, PurchaseOrder

log = logging.getLogger(__name__)


@handles("replenishment.approved")
def on_replenishment_approved(event: dict) -> None:
    """E8: an approved REORDER becomes a purchase order and raises on_order. Transfers are deferred."""
    p = event["payload"]
    if p["type"] != "REORDER":
        log.info("Skipping %s %s: transfers are deferred", p["type"], p["recommendation_id"])
        return
    if PurchaseOrder.objects.filter(recommendation_id=p["recommendation_id"]).exists():
        return
    po = PurchaseOrder.objects.create(
        branch_id=p["branch_id"], supplier_id=p["supplier_id"], recommendation_id=p["recommendation_id"]
    )
    PoLine.objects.create(po=po, sku=p["sku"], qty_ordered=p["qty"])
    change_on_order(p["branch_id"], p["sku"], p["qty"], p["approved_at"])

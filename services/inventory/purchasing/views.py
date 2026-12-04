from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from refs.models import SkuRef
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView
from stock.ledger import Cause, locked_on_hand, move_stock
from stock.models import MovementReason
from stock.views import local_iso, paginated, require_known_skus

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HasRole
from retail_common.models import SKU_MAX_LENGTH

from .models import GoodsReceipt, PoLine, PoStatus, PurchaseOrder, ReceiptLine


class ReceiptLineInput(serializers.Serializer):
    sku = serializers.CharField(max_length=SKU_MAX_LENGTH)
    qty = serializers.IntegerField(min_value=1, max_value=100_000)


class ReceiptInput(serializers.Serializer):
    receipt_id = serializers.UUIDField()
    po_id = serializers.UUIDField(required=False, allow_null=True)
    branch_id = serializers.CharField(max_length=10)
    lines = ReceiptLineInput(many=True, allow_empty=False, max_length=500)

    def validate_lines(self, lines: list[dict]) -> list[dict]:
        if len({line["sku"] for line in lines}) != len(lines):
            raise serializers.ValidationError("A SKU may appear on one line only.")
        return lines


def receipt_body(receipt: GoodsReceipt, lines: list[dict]) -> dict:
    return {
        "receipt_id": str(receipt.receipt_id),
        "po_id": str(receipt.po_id) if receipt.po_id else None,
        "branch_id": receipt.branch_id,
        "received_by": str(receipt.received_by),
        "received_at": local_iso(receipt.received_at),
        "lines": lines,
    }


def replayed_receipt(receipt_id, branch_id: str) -> Response | None:
    receipt = GoodsReceipt.objects.filter(pk=receipt_id).first()
    if receipt is None:
        return None
    if receipt.branch_id != branch_id:
        raise ApiError(
            "RECEIPT_ID_CONFLICT", "This receipt_id belongs to another branch", status=status.HTTP_409_CONFLICT
        )
    lines = [{"sku": line.sku, "qty": line.qty} for line in receipt.lines.order_by("sku")]
    return Response(receipt_body(receipt, lines))


def locked_po(po_id, branch_id: str, lines: list[dict]) -> PurchaseOrder:
    """Lock the PO and check the receipt fits it: same branch, still open, each SKU on it, no over-receipt."""
    po = PurchaseOrder.objects.select_for_update().filter(pk=po_id).first()
    if po is None or po.branch_id != branch_id:
        raise ApiError("NOT_FOUND", "No such purchase order at this branch", status=status.HTTP_404_NOT_FOUND)
    if po.status not in (PoStatus.OPEN, PoStatus.PARTIAL):
        raise ApiError("PO_CLOSED", f"Purchase order is {po.status}", status=status.HTTP_409_CONFLICT)
    remaining = {line.sku: line.qty_ordered - line.qty_received for line in po.lines.all()}
    problems = {
        line["sku"]: [f"At most {remaining[line['sku']]} left to receive."]
        if line["sku"] in remaining
        else ["Not on this purchase order."]
        for line in lines
        if line["qty"] > remaining.get(line["sku"], 0)
    }
    if problems:
        raise ApiError("VALIDATION_ERROR", "The receipt does not match the purchase order", details=problems)
    return po


def record_on_po(po: PurchaseOrder, lines: list[dict]) -> None:
    for line in lines:
        PoLine.objects.filter(po=po, sku=line["sku"]).update(qty_received=F("qty_received") + line["qty"])
    open_lines = po.lines.filter(qty_received__lt=F("qty_ordered")).exists()
    po.status = PoStatus.PARTIAL if open_lines else PoStatus.RECEIVED
    po.save(update_fields=["status"])


class ReceiptsView(APIView):
    """POST /receipts: ad hoc, or against a PO (raises qty_received, lowers on_order, moves the PO's status)."""

    permission_classes = [HasRole(BRANCH_MANAGER, branch_from="branch_id")]

    def post(self, request):
        body = ReceiptInput(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        if replay := replayed_receipt(data["receipt_id"], data["branch_id"]):
            return replay
        require_known_skus([line["sku"] for line in data["lines"]])
        now = timezone.localtime()
        try:
            with transaction.atomic():
                po = locked_po(data["po_id"], data["branch_id"], data["lines"]) if data.get("po_id") else None
                receipt = GoodsReceipt.objects.create(
                    receipt_id=data["receipt_id"],
                    po=po,
                    branch_id=data["branch_id"],
                    received_by=request.user.id,
                    received_at=now,
                )
                ReceiptLine.objects.bulk_create(ReceiptLine(receipt=receipt, **line) for line in data["lines"])
                locked_on_hand(data["branch_id"], {line["sku"] for line in data["lines"]})
                for position, line in enumerate(data["lines"], start=1):
                    cause = Cause(MovementReason.RECEIPT, str(receipt.receipt_id), position)
                    move_stock(
                        data["branch_id"],
                        line["sku"],
                        line["qty"],
                        cause,
                        now,
                        created_by=request.user.id,
                        on_order_delta=-line["qty"] if po else 0,
                    )
                if po:
                    record_on_po(po, data["lines"])
        except IntegrityError:
            if replay := replayed_receipt(data["receipt_id"], data["branch_id"]):
                return replay
            raise
        return Response(receipt_body(receipt, data["lines"]), status=status.HTTP_201_CREATED)


class PoQuery(serializers.Serializer):
    branch_id = serializers.CharField(max_length=10, required=False)
    status = serializers.ChoiceField(PoStatus.values, required=False)


def po_rows(pos: list[PurchaseOrder]) -> list[dict]:
    skus = {line.sku for po in pos for line in po.lines.all()}
    names = dict(SkuRef.objects.filter(sku__in=skus).values_list("sku", "name"))
    return [
        {
            "po_id": str(po.po_id),
            "branch_id": po.branch_id,
            "supplier_id": str(po.supplier_id),
            "recommendation_id": str(po.recommendation_id) if po.recommendation_id else None,
            "status": po.status,
            "created_at": local_iso(po.created_at),
            "lines": [
                {
                    "sku": line.sku,
                    "name": names.get(line.sku, ""),
                    "qty_ordered": line.qty_ordered,
                    "qty_received": line.qty_received,
                }
                for line in sorted(po.lines.all(), key=lambda line: line.sku)
            ],
        }
        for po in pos
    ]


class PurchaseOrdersView(APIView):
    """GET /purchase-orders?branch_id=&status=: newest first. Without branch_id, every branch the manager runs."""

    permission_classes = [HasRole(BRANCH_MANAGER, branch_from="branch_id")]

    def get(self, request):
        query = PoQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        pos = PurchaseOrder.objects.prefetch_related("lines").order_by("-created_at", "po_id")
        if "branch_id" in params:
            pos = pos.filter(branch_id=params["branch_id"])
        elif (allowed := request.user.branch_ids(BRANCH_MANAGER)) is not None:
            pos = pos.filter(branch_id__in=allowed)
        if "status" in params:
            pos = pos.filter(status=params["status"])
        return paginated(request, self, pos, po_rows)

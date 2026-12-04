from django.db import transaction
from django.utils import timezone
from reporting.models import DimBranch, DimProduct
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole, require_branch_access
from retail_common.events import publish_event

from .models import Decision, Recommendation, SupplierTerms

ROLES = (HQ_ADMIN, BRANCH_MANAGER)


class ListQuery(serializers.Serializer):
    branch_id = serializers.CharField(max_length=10, required=False)
    status = serializers.ChoiceField(Recommendation.Status.values, default=Recommendation.Status.PENDING)


def recommendation_data(rec: Recommendation, names: dict[str, str]) -> dict:
    return {
        "recommendation_id": rec.recommendation_id,
        "run_id": rec.run_id,
        "branch_id": rec.branch_id,
        "sku": rec.sku,
        "name": names.get(rec.sku, ""),
        "type": rec.type,
        "suggested_qty": rec.suggested_qty,
        "supplier_id": rec.supplier_id,
        "source_branch_id": rec.source_branch_id,
        "reason": rec.reason,
        "status": rec.status,
        "fallback": rec.run_id is None,
    }


class RecommendationListView(APIView):
    """GET /recommendations?branch_id=&status=PENDING. Without branch_id: every branch the user can see."""

    permission_classes = [HasRole(*ROLES, branch_from="branch_id")]

    def get(self, request):
        query = ListQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = Recommendation.objects.filter(status=params["status"]).order_by("branch_id", "sku")
        if "branch_id" in params:
            qs = qs.filter(branch_id=params["branch_id"])
        elif (allowed := request.user.branch_ids(*ROLES)) is not None:
            qs = qs.filter(branch_id__in=allowed)
        recs = list(qs)
        names = dict(DimProduct.objects.filter(sku__in={r.sku for r in recs}).values_list("sku", "name"))
        return Response({"results": [recommendation_data(r, names) for r in recs], "count": len(recs)})


class DecisionBody(serializers.Serializer):
    outcome = serializers.ChoiceField(Decision.Outcome.values)
    final_qty = serializers.IntegerField(min_value=1, max_value=100_000, required=False)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


def require_supplier_terms(sku: str, qty: int) -> None:
    terms = SupplierTerms.objects.filter(pk=sku).first()
    if terms is None:
        return
    if qty % terms.pack_size:
        message = f"Order in packs of {terms.pack_size}"
    elif qty < terms.min_order_qty:
        message = f"The supplier's minimum order is {terms.min_order_qty}"
    else:
        return
    raise ApiError("VALIDATION_ERROR", message, details={"final_qty": [message]})


class DecisionView(APIView):
    """POST /recommendations/{id}/decision. APPROVED and EDITED publish replenishment.approved (E8)."""

    permission_classes = [HasRole(*ROLES)]

    def post(self, request, recommendation_id):
        body = DecisionBody(data=request.data)
        body.is_valid(raise_exception=True)
        outcome, final_qty = body.validated_data["outcome"], body.validated_data.get("final_qty")
        if outcome == Decision.Outcome.EDITED and final_qty is None:
            raise ApiError("VALIDATION_ERROR", "final_qty is required for EDITED", details={"final_qty": ["Required."]})

        with transaction.atomic():
            rec = Recommendation.objects.select_for_update().filter(pk=recommendation_id).first()
            if rec is None:
                raise ApiError("NOT_FOUND", "No such recommendation", status=status.HTTP_404_NOT_FOUND)
            require_branch_access(request, rec.branch_id, *ROLES)
            if rec.status != Recommendation.Status.PENDING:
                raise ApiError("ALREADY_DECIDED", f"Recommendation is {rec.status}", status=status.HTTP_409_CONFLICT)
            if outcome == Decision.Outcome.APPROVED:
                if final_qty not in (None, rec.suggested_qty):
                    raise ApiError("VALIDATION_ERROR", "Use outcome EDITED to change the quantity")
                final_qty = rec.suggested_qty
            elif outcome == Decision.Outcome.REJECTED:
                final_qty = 0
            else:
                require_supplier_terms(rec.sku, final_qty)
            closed = DimBranch.objects.filter(pk=rec.branch_id, status="CLOSED").exists()
            if closed and outcome != Decision.Outcome.REJECTED:
                raise ApiError("BRANCH_CLOSED", f"Branch {rec.branch_id} is closed", status=status.HTTP_409_CONFLICT)

            decision = Decision.objects.create(
                recommendation=rec,
                decided_by=request.user.id,
                final_qty=final_qty,
                outcome=outcome,
                note=body.validated_data["note"],
            )
            rec.status = outcome
            rec.save(update_fields=["status"])
            if outcome != Decision.Outcome.REJECTED:
                publish_event(
                    "replenishment.approved",
                    {
                        "recommendation_id": str(rec.recommendation_id),
                        "type": rec.type,
                        "branch_id": rec.branch_id,
                        "sku": rec.sku,
                        "qty": final_qty,
                        "supplier_id": str(rec.supplier_id) if rec.supplier_id else None,
                        "source_branch_id": rec.source_branch_id,
                        "approved_by": str(decision.decided_by),
                        "approved_at": timezone.localtime(decision.decided_at).isoformat(),
                    },
                    key=str(rec.recommendation_id),
                )

        return Response(
            {
                "recommendation_id": rec.recommendation_id,
                "outcome": decision.outcome,
                "final_qty": decision.final_qty,
                "note": decision.note,
                "decided_by": decision.decided_by,
                "decided_at": timezone.localtime(decision.decided_at),
            },
            status=status.HTTP_201_CREATED,
        )

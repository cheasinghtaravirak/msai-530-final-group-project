from datetime import timedelta

from django.db import transaction
from reporting.models import AggSalesDaily, DimProduct
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError, Pagination
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole, require_branch_access
from retail_common.models import SKU_MAX_LENGTH

from .models import DemandForecast, ForecastRun, SalesAnomaly

ACTUAL_DAYS = 56
ROLES = (HQ_ADMIN, BRANCH_MANAGER)


class ForecastQuery(serializers.Serializer):
    branch_id = serializers.CharField(max_length=10)
    sku = serializers.CharField(max_length=SKU_MAX_LENGTH)


def score(value):
    return None if value is None else str(value)


class ForecastView(APIView):
    """GET /forecasts?branch_id=&sku=: the latest finished forecast plus 56 days of actuals."""

    permission_classes = [HasRole(*ROLES, branch_from="branch_id")]

    def get(self, request):
        query = ForecastQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        branch_id, sku = query.validated_data["branch_id"], query.validated_data["sku"]

        latest = (
            DemandForecast.objects.filter(branch_id=branch_id, sku=sku, run__status=ForecastRun.Status.DONE)
            .order_by("-run__data_cutoff", "-run__finished_at")
            .values_list("run_id", flat=True)
            .first()
        )
        if latest is None:
            raise ApiError("NOT_FOUND", "No forecast for this branch and SKU yet", status=status.HTTP_404_NOT_FOUND)
        run = ForecastRun.objects.get(pk=latest)
        days = list(
            DemandForecast.objects.filter(run=run, branch_id=branch_id, sku=sku)
            .order_by("target_date")
            .values("target_date", "method", "units_low", "units_mid", "units_high")
        )

        first = run.data_cutoff - timedelta(days=ACTUAL_DAYS - 1)
        sold = dict(
            AggSalesDaily.objects.filter(
                branch_id=branch_id, sku=sku, sale_date__range=(first, run.data_cutoff)
            ).values_list("sale_date", "units")
        )
        actuals = [
            {"date": day, "units": max(0, sold.get(day, 0))}
            for day in (first + timedelta(days=n) for n in range(ACTUAL_DAYS))
        ]
        return Response(
            {
                "branch_id": branch_id,
                "sku": sku,
                "run": {
                    "run_id": run.run_id,
                    "method": days[0]["method"],
                    "data_cutoff": run.data_cutoff,
                    "wape": score(run.wape),
                    "baseline_wape": score(run.baseline_wape),
                },
                "actuals": actuals,
                "forecast": [
                    {
                        "target_date": d["target_date"],
                        "units_low": str(d["units_low"]),
                        "units_mid": str(d["units_mid"]),
                        "units_high": str(d["units_high"]),
                    }
                    for d in days
                ],
            }
        )


class AnomalyQuery(serializers.Serializer):
    branch_id = serializers.CharField(max_length=10, required=False)
    status = serializers.ChoiceField(SalesAnomaly.Status.values, default=SalesAnomaly.Status.OPEN)


class AnomalyBody(serializers.Serializer):
    status = serializers.ChoiceField([SalesAnomaly.Status.CHECKED, SalesAnomaly.Status.DISMISSED])


def anomaly_data(a: SalesAnomaly, names: dict[str, str]) -> dict:
    return {
        "anomaly_id": a.anomaly_id,
        "run_id": a.run_id,
        "branch_id": a.branch_id,
        "sku": a.sku,
        "name": names.get(a.sku, ""),
        "sale_date": a.sale_date,
        "actual_units": a.actual_units,
        "expected_low": str(a.expected_low),
        "days_below": a.days_below,
        "status": a.status,
    }


def product_names(alerts) -> dict[str, str]:
    return dict(DimProduct.objects.filter(sku__in={a.sku for a in alerts}).values_list("sku", "name"))


class AnomalyListView(APIView):
    """GET /anomalies?branch_id=&status=OPEN, newest first. Without branch_id: every branch the user can see."""

    permission_classes = [HasRole(*ROLES, branch_from="branch_id")]

    def get(self, request):
        query = AnomalyQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = SalesAnomaly.objects.filter(status=params["status"]).order_by(
            "-sale_date", "-days_below", "branch_id", "sku"
        )
        if "branch_id" in params:
            qs = qs.filter(branch_id=params["branch_id"])
        elif (allowed := request.user.branch_ids(*ROLES)) is not None:
            qs = qs.filter(branch_id__in=allowed)
        paginator = Pagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        names = product_names(page)
        return Response({"results": [anomaly_data(a, names) for a in page], "count": paginator.page.paginator.count})


class AnomalyDetailView(APIView):
    """PATCH /anomalies/{id} {"status": "CHECKED" | "DISMISSED"}"""

    permission_classes = [HasRole(*ROLES)]

    def patch(self, request, anomaly_id):
        body = AnomalyBody(data=request.data)
        body.is_valid(raise_exception=True)
        with transaction.atomic():
            alert = SalesAnomaly.objects.select_for_update().filter(pk=anomaly_id).first()
            if alert is None:
                raise ApiError("NOT_FOUND", "No such sales alert", status=status.HTTP_404_NOT_FOUND)
            require_branch_access(request, alert.branch_id, *ROLES)
            alert.status = body.validated_data["status"]
            alert.save(update_fields=["status"])
        return Response(anomaly_data(alert, product_names([alert])))

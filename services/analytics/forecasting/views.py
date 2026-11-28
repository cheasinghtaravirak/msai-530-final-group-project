from datetime import timedelta

from reporting.models import AggSalesDaily
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole
from retail_common.models import SKU_MAX_LENGTH

from .models import DemandForecast, ForecastRun

ACTUAL_DAYS = 56


class ForecastQuery(serializers.Serializer):
    branch_id = serializers.CharField(max_length=10)
    sku = serializers.CharField(max_length=SKU_MAX_LENGTH)


def score(value):
    return None if value is None else str(value)


class ForecastView(APIView):
    """GET /forecasts?branch_id=&sku=: the latest finished forecast plus 56 days of actuals."""

    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER, branch_from="branch_id")]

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

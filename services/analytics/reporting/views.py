from datetime import timedelta

from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole

from .models import AggSalesDaily, AggSalesMonthly, DimBranch, DimProduct, FactStockDaily
from .rollups import daily_sales, month_bounds

MAX_DAYS = 366


class DimBranchListView(APIView):
    """GET /dims/branches: branches as seen by Analytics (debug view of the event-fed copy)."""

    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER)]

    def get(self, request):
        rows = list(DimBranch.objects.values("branch_id", "name", "region", "status"))
        return Response({"results": rows, "count": len(rows)})


SalesQuery = type(
    "SalesQuery",
    (serializers.Serializer,),
    {
        "scope": serializers.ChoiceField(["branch", "company"], default="branch"),
        "branch_id": serializers.CharField(max_length=10, required=False),
        "grain": serializers.ChoiceField(["day", "month"]),
        "from": serializers.DateField(required=False),
        "to": serializers.DateField(required=False),
    },
)


class SalesReportView(APIView):
    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER, branch_from="branch_id")]

    def get(self, request):
        query = SalesQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        if params["scope"] != "branch" or params["grain"] != "day":
            raise ApiError("VALIDATION_ERROR", "Only scope=branch with grain=day is available until Phase 4")
        if "branch_id" not in params:
            raise ApiError("VALIDATION_ERROR", "branch_id is required", details={"branch_id": ["Required."]})
        today = timezone.localdate()
        first, last = params.get("from", today), params.get("to", today)
        if not 0 <= (last - first).days < MAX_DAYS:
            raise ApiError("VALIDATION_ERROR", f"from must be on or before to, at most {MAX_DAYS} days apart")
        rows = daily_sales(params["branch_id"], first, last, today)
        return Response({"results": rows, "count": len(rows)})


class CompareQuery(serializers.Serializer):
    month = serializers.RegexField(r"^\d{4}-(0[1-9]|1[0-2])$", required=False)


class BranchCompareView(APIView):
    """GET /reports/branches/compare?month=YYYY-MM (HQ): one row per branch, biggest revenue first."""

    permission_classes = [HasRole(HQ_ADMIN)]

    def get(self, request):
        query = CompareQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        month = query.validated_data.get("month") or timezone.localdate().strftime("%Y-%m")
        year, number = map(int, month.split("-"))
        first, last = month_bounds(month)
        last_year = dict(
            AggSalesMonthly.objects.filter(month=f"{year - 1}-{number:02d}").values_list("branch_id", "revenue")
        )
        names = dict(DimBranch.objects.values_list("branch_id", "name"))
        stockouts = dict(
            FactStockDaily.objects.filter(stock_date__range=(first, last), stockout_flag=True)
            .values("branch_id")
            .annotate(n=Count("sku"))
            .values_list("branch_id", "n")
        )
        rows = [
            {
                "branch_id": m.branch_id,
                "name": names.get(m.branch_id, ""),
                "revenue": f"{m.revenue:.2f}",
                "units": m.units,
                "orders": m.orders,
                "avg_basket": f"{m.avg_basket:.2f}",
                "growth_vs_last_year": (
                    f"{m.revenue / last_year[m.branch_id] - 1:.3f}" if last_year.get(m.branch_id) else None
                ),
                "stockout_days": stockouts.get(m.branch_id, 0),
                "status": m.status,
            }
            for m in AggSalesMonthly.objects.filter(month=month).order_by("-revenue", "branch_id")
        ]
        return Response({"month": month, "results": rows, "count": len(rows)})


TopSkusQuery = type(
    "TopSkusQuery",
    (serializers.Serializer,),
    {
        "branch_id": serializers.CharField(max_length=10, required=False),
        "from": serializers.DateField(required=False),
        "to": serializers.DateField(required=False),
        "limit": serializers.IntegerField(min_value=1, max_value=50, default=10),
    },
)


class TopSkusView(APIView):
    """GET /reports/top-skus?branch_id=&from=&to=&limit=10. Closed days only; without branch_id, the company (HQ)."""

    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER, branch_from="branch_id")]

    def get(self, request):
        query = TopSkusQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        if "branch_id" not in params and not request.user.is_hq_admin:
            raise exceptions.PermissionDenied("branch_id is required for a branch manager")
        last = params.get("to", timezone.localdate() - timedelta(days=1))
        first = params.get("from", last - timedelta(days=29))
        if not 0 <= (last - first).days < MAX_DAYS:
            raise ApiError("VALIDATION_ERROR", f"from must be on or before to, at most {MAX_DAYS} days apart")
        sales = AggSalesDaily.objects.filter(sale_date__range=(first, last))
        if "branch_id" in params:
            sales = sales.filter(branch_id=params["branch_id"])
        top = list(
            sales.values("sku")
            .annotate(units=Sum("units"), revenue=Sum("revenue"))
            .order_by("-revenue", "sku")[: params["limit"]]
        )
        products = {p.sku: p for p in DimProduct.objects.filter(sku__in=[t["sku"] for t in top])}
        rows = [
            {
                "sku": t["sku"],
                "name": products[t["sku"]].name if t["sku"] in products else "",
                "category_name": products[t["sku"]].category_name if t["sku"] in products else "",
                "units": t["units"],
                "revenue": f"{t['revenue']:.2f}",
            }
            for t in top
        ]
        return Response({"results": rows, "count": len(rows)})

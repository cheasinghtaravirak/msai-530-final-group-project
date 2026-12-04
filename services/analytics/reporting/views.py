import re
from datetime import date, timedelta

from django.utils import timezone
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole

from .models import DimBranch
from .rollups import branch_compare, daily_sales, monthly_sales, top_skus

MAX_DAYS = 366
MAX_MONTHS = 24
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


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
        "from": serializers.CharField(required=False),  # YYYY-MM-DD for grain=day, YYYY-MM for grain=month
        "to": serializers.CharField(required=False),
    },
)


def month_number(month: str) -> int:
    year, number = map(int, month.split("-"))
    return year * 12 + number


def day_range(params: dict, today: date) -> tuple[date, date]:
    try:
        first, last = (date.fromisoformat(params[k]) if k in params else today for k in ("from", "to"))
    except ValueError:
        raise ApiError("VALIDATION_ERROR", "from and to are YYYY-MM-DD dates for grain=day") from None
    if not 0 <= (last - first).days < MAX_DAYS:
        raise ApiError("VALIDATION_ERROR", f"from must be on or before to, at most {MAX_DAYS} days apart")
    return first, last


def month_range(params: dict, today: date) -> tuple[str, str]:
    first, last = (params.get(k, today.strftime("%Y-%m")) for k in ("from", "to"))
    if not (MONTH.match(first) and MONTH.match(last)):
        raise ApiError("VALIDATION_ERROR", "from and to are YYYY-MM months for grain=month")
    if not 0 <= month_number(last) - month_number(first) < MAX_MONTHS:
        raise ApiError("VALIDATION_ERROR", f"from must be on or before to, at most {MAX_MONTHS} months apart")
    return first, last


class SalesReportView(APIView):
    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER, branch_from="branch_id")]

    def get(self, request):
        query = SalesQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        if params["scope"] == "company":
            if not request.user.is_hq_admin:
                raise exceptions.PermissionDenied("The company report is for head office")
            branch_id = None
        elif "branch_id" in params:
            branch_id = params["branch_id"]
        else:
            raise ApiError("VALIDATION_ERROR", "branch_id is required", details={"branch_id": ["Required."]})
        today = timezone.localdate()
        if params["grain"] == "day":
            rows = daily_sales(branch_id, *day_range(params, today), today)
        else:
            rows = monthly_sales(branch_id, *month_range(params, today), today)
        return Response({"results": rows, "count": len(rows)})


class CompareQuery(serializers.Serializer):
    month = serializers.RegexField(r"^(all|\d{4}-(0[1-9]|1[0-2]))$", required=False)


class BranchCompareView(APIView):
    """GET /reports/branches/compare?month=YYYY-MM|all (HQ): one row per branch, biggest revenue first."""

    permission_classes = [HasRole(HQ_ADMIN)]

    def get(self, request):
        query = CompareQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        month = query.validated_data.get("month") or timezone.localdate().strftime("%Y-%m")
        rows = branch_compare(None if month == "all" else month)
        return Response({"month": month, "results": rows, "count": len(rows)})


TopSkusQuery = type(
    "TopSkusQuery",
    (serializers.Serializer,),
    {
        "branch_id": serializers.CharField(max_length=10, required=False),
        "from": serializers.DateField(required=False),
        "to": serializers.DateField(required=False),
        "all": serializers.BooleanField(default=False),
        "limit": serializers.IntegerField(min_value=1, max_value=50, default=10),
    },
)


class TopSkusView(APIView):
    """GET /reports/top-skus?branch_id=&from=&to=&all=&limit=10. Closed days only; no branch_id is the company (HQ)."""

    permission_classes = [HasRole(HQ_ADMIN, BRANCH_MANAGER, branch_from="branch_id")]

    def get(self, request):
        query = TopSkusQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        if "branch_id" not in params and not request.user.is_hq_admin:
            raise exceptions.PermissionDenied("branch_id is required for a branch manager")
        last = params.get("to", timezone.localdate() - timedelta(days=1))
        first = None if params["all"] else params.get("from", last - timedelta(days=29))
        if first and not 0 <= (last - first).days < MAX_DAYS:
            raise ApiError("VALIDATION_ERROR", f"from must be on or before to, at most {MAX_DAYS} days apart")
        rows = top_skus(params.get("branch_id"), first, last, params["limit"])
        return Response({"results": rows, "count": len(rows)})

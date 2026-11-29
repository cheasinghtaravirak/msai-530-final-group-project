from django.utils import timezone
from replenishment.models import Recommendation
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole, require_branch_access

from .briefing import explain
from .models import AiBriefing

ROLES = (HQ_ADMIN, BRANCH_MANAGER)


class BriefingQuery(serializers.Serializer):
    branch_id = serializers.CharField(max_length=10)
    date = serializers.DateField(required=False)


class BriefingView(APIView):
    """GET /briefings?branch_id=&date=. branch_id=ALL is the company briefing, which only HQ holds a grant for."""

    permission_classes = [HasRole(*ROLES, branch_from="branch_id")]

    def get(self, request):
        query = BriefingQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        day = params.get("date", timezone.localdate())
        briefing = AiBriefing.objects.filter(branch_id=params["branch_id"], briefing_date=day).first()
        if briefing is None:
            raise ApiError("NOT_FOUND", f"No briefing for {day} yet", status=status.HTTP_404_NOT_FOUND)
        return Response(
            {
                "briefing_id": briefing.briefing_id,
                "branch_id": briefing.branch_id,
                "briefing_date": briefing.briefing_date,
                "status": briefing.status,
                "model": briefing.model,
                "prompt_version": briefing.prompt_version,
                "output": briefing.output_json,
                "created_at": timezone.localtime(briefing.created_at),
            }
        )


class ExplainView(APIView):
    """POST /recommendations/{id}/explain: the stored "Why?" text, generated first if missing."""

    permission_classes = [HasRole(*ROLES)]

    def post(self, request, recommendation_id):
        rec = Recommendation.objects.filter(pk=recommendation_id).first()
        if rec is None:
            raise ApiError("NOT_FOUND", "No such recommendation", status=status.HTTP_404_NOT_FOUND)
        require_branch_access(request, rec.branch_id, *ROLES)
        explanation = explain(rec)
        return Response(
            {
                "recommendation_id": rec.recommendation_id,
                "text": explanation.text,
                "status": explanation.status,
                "model": explanation.model,
                "created_at": timezone.localtime(explanation.created_at),
            }
        )

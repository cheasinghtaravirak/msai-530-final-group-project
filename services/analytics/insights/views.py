import contextvars
import json
import logging
import queue
import threading

from django.http import StreamingHttpResponse
from django.utils import timezone
from replenishment.models import Recommendation
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from retail_common.api import ApiError
from retail_common.auth import BRANCH_MANAGER, HQ_ADMIN, HasRole, require_branch_access

from .analyst import Scope, ask
from .briefing import explain
from .models import AiBriefing

log = logging.getLogger(__name__)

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


class EarlierTurn(serializers.Serializer):
    question = serializers.CharField(max_length=500)
    answer = serializers.CharField(max_length=4000)


class AskBody(serializers.Serializer):
    question = serializers.CharField(max_length=500, trim_whitespace=True)
    history = EarlierTurn(many=True, required=False, max_length=4)


class AnalystView(APIView):
    """POST /analyst/ask: a free-text question answered from the analytics tables the user may see.

    The reply is NDJSON, one event per line: {"type": "step", "tool"} as each tool starts, then one
    {"type": "answer", ..., "charts"} or {"type": "error", "message"}.
    """

    permission_classes = [HasRole(*ROLES)]

    def post(self, request):
        body = AskBody(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        scope = Scope(branch_ids=request.user.branch_ids(*ROLES), today=timezone.localdate())
        events: queue.Queue[dict | None] = queue.Queue()

        def work():
            try:
                answer = ask(
                    data["question"],
                    scope,
                    data.get("history", []),
                    on_step=lambda tool: events.put({"type": "step", "tool": tool}),
                )
                events.put(
                    {
                        "type": "answer",
                        "answer": answer.text,
                        "status": answer.status,
                        "model": answer.model,
                        "latency_ms": answer.latency_ms,
                        "tools_used": answer.tools_used,
                        "charts": answer.charts,
                    }
                )
            except Exception:
                log.exception("analyst failed")
                events.put({"type": "error", "message": "The analyst stopped unexpectedly. Try again."})
            finally:
                events.put(None)

        # copy_context keeps the request id on the worker thread's log lines.
        threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True).start()
        response = StreamingHttpResponse(
            (json.dumps(event) + "\n" for event in iter(events.get, None)), content_type="application/x-ndjson"
        )
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"  # the nginx gateway must pass each line through as it comes
        return response

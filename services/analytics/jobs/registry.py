"""The jobs Analytics runs (design doc §8.2). Each job returns a short message for job_run."""

import logging
from collections.abc import Callable

from django.utils import timezone
from forecasting.anomalies import run_anomaly_check
from forecasting.job import run_forecast
from insights.briefing import run_briefing
from replenishment.job import run_replenishment
from reporting import reconcile as j1
from reporting import rollups

log = logging.getLogger(__name__)


def reconcile() -> str:  # J1, 00:15: yesterday, and today for "Run now" in the demo
    return j1.reconcile(timezone.localdate())


def day_close() -> str:  # J2
    return rollups.day_close(timezone.localdate())


def month_close() -> str:  # J6, 4th of the month
    return rollups.month_close(timezone.localdate())


def forecast() -> str:  # J3
    return run_forecast(timezone.localdate())


def anomaly_check() -> str:  # J4
    return run_anomaly_check(timezone.localdate())


def replenishment() -> str:  # J5
    return run_replenishment(timezone.localdate())


def briefing() -> str:  # J7, LLM
    return run_briefing(timezone.localdate())


NIGHTLY_STEPS = [
    "day_close",
    "forecast",
    "anomaly_check",
    "replenishment",
    "briefing",  # last, so an LLM problem never blocks the others
]


def nightly() -> str:
    """J2 -> J3 -> J4 -> J5 -> J7, stopping at the first failure."""
    messages = []
    for name in NIGHTLY_STEPS:
        log.info("Nightly step %s", name)
        messages.append(f"{name}: {JOBS[name]()}")
    return "\n".join(messages)


JOBS: dict[str, Callable[[], str]] = {
    "reconcile": reconcile,
    "day_close": day_close,
    "month_close": month_close,
    "forecast": forecast,
    "anomaly_check": anomaly_check,
    "replenishment": replenishment,
    "briefing": briefing,
    "nightly": nightly,
}

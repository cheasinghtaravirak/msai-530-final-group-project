from django.urls import include, path

from retail_common.health import health

urlpatterns = [
    path("health", health),
    path("", include("reporting.urls")),
    path("", include("jobs.urls")),
    path("", include("forecasting.urls")),
    path("", include("replenishment.urls")),
    path("", include("insights.urls")),
]

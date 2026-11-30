from django.urls import path

from . import views

urlpatterns = [
    path("forecasts", views.ForecastView.as_view()),
    path("anomalies", views.AnomalyListView.as_view()),
    path("anomalies/<uuid:anomaly_id>", views.AnomalyDetailView.as_view()),
]

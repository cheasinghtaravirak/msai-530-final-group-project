from django.urls import path

from . import views

urlpatterns = [
    path("forecasts", views.ForecastView.as_view()),
]

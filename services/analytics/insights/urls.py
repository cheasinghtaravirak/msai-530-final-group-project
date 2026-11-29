from django.urls import path

from . import views

urlpatterns = [
    path("briefings", views.BriefingView.as_view()),
    path("recommendations/<uuid:recommendation_id>/explain", views.ExplainView.as_view()),
]

from django.urls import path

from . import views

urlpatterns = [
    path("recommendations", views.RecommendationListView.as_view()),
    path("recommendations/<uuid:recommendation_id>/decision", views.DecisionView.as_view()),
]

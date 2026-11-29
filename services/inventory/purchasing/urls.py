from django.urls import path

from . import views

urlpatterns = [
    path("receipts", views.ReceiptsView.as_view()),
    path("purchase-orders", views.PurchaseOrdersView.as_view()),
]

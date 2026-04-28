from django.urls import path
from . import views

urlpatterns = [
    path('merchants/', views.merchant_list, name='merchant-list'),
    path('merchants/<uuid:merchant_id>/', views.merchant_dashboard, name='merchant-dashboard'),
    path('merchants/<uuid:merchant_id>/payouts/', views.create_or_list_payouts, name='merchant-payouts'),
    path('merchants/<uuid:merchant_id>/payouts/<uuid:payout_id>/', views.payout_detail, name='payout-detail'),
    # Spec-required endpoint: POST /api/v1/payouts with merchant_id in body
    path('payouts/', views.create_payout_v1, name='create-payout-v1'),
]

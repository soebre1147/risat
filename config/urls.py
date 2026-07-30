from django.contrib import admin
from django.urls import path

from payments import views


urlpatterns = [
    path("admin/", admin.site.urls),
    path("item/<int:item_id>", views.item_page, name="item-page"),
    path("item/<int:item_id>/payment", views.item_payment_page, name="item-payment-page"),
    path("buy/<int:item_id>", views.buy_item, name="buy-item"),
    path("payment-intent/<int:item_id>", views.create_item_payment_intent, name="item-payment-intent"),
    path("orders/<uuid:order_id>/buy", views.buy_order, name="buy-order"),
    path(
        "orders/<uuid:order_id>/payment-intent",
        views.create_order_payment_intent,
        name="order-payment-intent",
    ),
    path("orders", views.create_order, name="create-order"),
    path("stripe/webhook", views.stripe_webhook, name="stripe-webhook"),
    path("health", views.health_check, name="health"),
    path("success", views.payment_success, name="payment-success"),
    path("cancel", views.payment_cancel, name="payment-cancel"),
]

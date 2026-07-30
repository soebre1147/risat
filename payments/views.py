import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.db import transaction
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
import stripe

from .models import Discount, Item, Order, OrderItem, Tax
from .services import (
    create_item_checkout_session,
    create_item_payment_intent as build_item_payment_intent,
    create_order_checkout_session,
    create_order_payment_intent as build_order_payment_intent,
)


def service_error_response(error):
    if isinstance(error, ValidationError):
        message = "; ".join(error.messages)
        return JsonResponse({"error": message}, status=400)
    if isinstance(error, (KeyError, TypeError, ValueError)):
        message = str(error) or "Invalid request."
        return JsonResponse({"error": message}, status=400)
    return JsonResponse({"error": str(error)}, status=502)


@require_GET
def item_page(request, item_id):
    item = get_object_or_404(Item, pk=item_id, active=True)
    return render(
        request,
        "payments/item_detail.html",
        {"item": item, "stripe_publishable_key": settings.STRIPE_PUBLISHABLE_KEY},
    )


@require_GET
def item_payment_page(request, item_id):
    item = get_object_or_404(Item, pk=item_id, active=True)
    return render(
        request,
        "payments/payment_intent.html",
        {"item": item, "stripe_publishable_key": settings.STRIPE_PUBLISHABLE_KEY},
    )


@require_GET
def buy_item(request, item_id):
    item = get_object_or_404(Item, pk=item_id, active=True)
    try:
        session = create_item_checkout_session(request, item)
    except (ValidationError, stripe.StripeError) as error:
        return service_error_response(error)
    return JsonResponse({"id": session.id, "url": getattr(session, "url", None)})


@require_GET
def create_item_payment_intent(request, item_id):
    item = get_object_or_404(Item, pk=item_id, active=True)
    try:
        intent = build_item_payment_intent(item)
    except (ValidationError, stripe.StripeError) as error:
        return service_error_response(error)
    return JsonResponse({"id": intent.id, "client_secret": intent.client_secret})


@require_GET
def buy_order(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    try:
        session = create_order_checkout_session(request, order)
    except (ValidationError, stripe.StripeError) as error:
        return service_error_response(error)
    return JsonResponse({"id": session.id, "url": getattr(session, "url", None)})


@require_GET
def create_order_payment_intent(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    try:
        intent = build_order_payment_intent(order)
    except (ValidationError, stripe.StripeError) as error:
        return service_error_response(error)
    return JsonResponse({"id": intent.id, "client_secret": intent.client_secret})


@require_POST
def create_order(request):
    """Create an order from item IDs and quantities before starting payment."""
    try:
        payload = json.loads(request.body or "{}")
        raw_items = payload.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            raise ValidationError("items must be a non-empty list.")

        quantities = {}
        for line in raw_items:
            item_id = int(line["id"])
            quantity = int(line.get("quantity", 1))
            if quantity < 1:
                raise ValidationError("quantity must be at least 1.")
            quantities[item_id] = quantities.get(item_id, 0) + quantity

        items = {item.id: item for item in Item.objects.filter(id__in=quantities, active=True)}
        if len(items) != len(quantities):
            raise ValidationError("One or more items do not exist or are inactive.")

        discount = None
        discount_code = payload.get("discount")
        if discount_code:
            discount = Discount.objects.filter(code=str(discount_code).strip()).first()
            if not discount or not discount.is_valid:
                raise ValidationError("The discount code is invalid or expired.")

        tax = None
        if payload.get("tax_id") is not None:
            tax = Tax.objects.filter(pk=payload["tax_id"], active=True).first()
            if not tax:
                raise ValidationError("The selected tax is invalid or inactive.")

        with transaction.atomic():
            order = Order.objects.create(discount=discount, tax=tax)
            for item_id, quantity in quantities.items():
                item = items[item_id]
                OrderItem.objects.create(order=order, item=item, quantity=quantity, unit_price=item.price)
            totals = order.calculate_totals()

        return JsonResponse(
            {
                "id": str(order.id),
                "currency": totals["currency"],
                "subtotal": str(totals["subtotal"]),
                "discount": str(totals["discount"]),
                "tax": str(totals["tax"]),
                "total": str(totals["total"]),
            },
            status=201,
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, ValidationError) as error:
        return service_error_response(error)


@csrf_exempt
@require_POST
def stripe_webhook(request):
    if not settings.STRIPE_WEBHOOK_SECRET:
        return JsonResponse({"error": "STRIPE_WEBHOOK_SECRET is not configured."}, status=503)
    signature = request.headers.get("Stripe-Signature", "")
    try:
        event = stripe.Webhook.construct_event(
            request.body,
            signature,
            settings.STRIPE_WEBHOOK_SECRET,
        )
    except ValueError:
        return JsonResponse({"error": "Invalid webhook payload."}, status=400)
    except stripe.SignatureVerificationError:
        return JsonResponse({"error": "Invalid webhook signature."}, status=400)

    event_type = event.get("type")
    stripe_object = event.get("data", {}).get("object", {})
    metadata = stripe_object.get("metadata") or {}
    order_id = metadata.get("order_id")
    if order_id:
        order = Order.objects.filter(pk=order_id).first()
        if order:
            if event_type == "checkout.session.completed":
                order.status = Order.Status.PAID
                order.stripe_checkout_session_id = stripe_object.get("id", order.stripe_checkout_session_id)
                order.stripe_payment_intent_id = stripe_object.get(
                    "payment_intent", order.stripe_payment_intent_id
                ) or order.stripe_payment_intent_id
            elif event_type == "payment_intent.succeeded":
                order.status = Order.Status.PAID
                order.stripe_payment_intent_id = stripe_object.get("id", order.stripe_payment_intent_id)
            elif event_type == "payment_intent.payment_failed":
                order.status = Order.Status.FAILED
                order.stripe_payment_intent_id = stripe_object.get("id", order.stripe_payment_intent_id)
            elif event_type == "payment_intent.canceled" or event_type == "checkout.session.expired":
                order.status = Order.Status.CANCELED
            order.save(update_fields=["status", "stripe_checkout_session_id", "stripe_payment_intent_id", "updated_at"])

    return JsonResponse({"received": True})


@require_GET
def health_check(request):
    return JsonResponse({"status": "ok"})


@require_GET
def payment_success(request):
    return render(request, "payments/payment_status.html", {"success": True})


@require_GET
def payment_cancel(request):
    return render(request, "payments/payment_status.html", {"success": False})

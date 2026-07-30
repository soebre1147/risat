from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP
from threading import RLock

import stripe
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from .models import Discount, Item, Order


_STRIPE_KEY_LOCK = RLock()


@contextmanager
def stripe_key_for_currency(currency):
    """Temporarily select the Stripe account/key configured for a currency.

    The lock protects the legacy stripe.api_key global used by stripe-python.
    In production, a process-local lock is still safe because requests do not
    share a Stripe client object; the key is restored in a finally block.
    """
    currency = currency.lower()
    key = {
        "usd": settings.STRIPE_SECRET_KEY_USD,
        "eur": settings.STRIPE_SECRET_KEY_EUR,
    }.get(currency) or settings.STRIPE_SECRET_KEY
    if not key:
        raise ValidationError("Stripe secret key is not configured.")
    with _STRIPE_KEY_LOCK:
        previous_key = stripe.api_key
        stripe.api_key = key
        try:
            yield
        finally:
            stripe.api_key = previous_key


def amount_to_minor_units(amount):
    return int((Decimal(amount) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def absolute_url(request, setting_name, route_name):
    configured = getattr(settings, setting_name)
    if configured.startswith("http"):
        return configured
    return request.build_absolute_uri(reverse(route_name))


def item_line_item(item, quantity=1, tax_rate_id=None):
    line = {
        "price_data": {
            "currency": item.currency,
            "product_data": {
                "name": item.name,
                "description": item.description[:500] if item.description else None,
            },
            "unit_amount": amount_to_minor_units(item.price),
        },
        "quantity": quantity,
    }
    if not line["price_data"]["product_data"]["description"]:
        del line["price_data"]["product_data"]["description"]
    if tax_rate_id:
        line["tax_rates"] = [tax_rate_id]
    return line


def stripe_tax_rate_id(tax, currency):
    if not tax or not tax.active:
        return None
    currency = currency.lower()
    tax_rate_id = tax.stripe_tax_rate_ids.get(currency)
    if tax_rate_id:
        return tax_rate_id
    with stripe_key_for_currency(currency):
        tax_rate = stripe.TaxRate.create(
            display_name=tax.name,
            percentage=float(tax.percentage),
            inclusive=tax.inclusive,
        )
    tax.stripe_tax_rate_ids = {**tax.stripe_tax_rate_ids, currency: tax_rate.id}
    tax.save(update_fields=["stripe_tax_rate_ids"])
    return tax_rate.id


def stripe_coupon_id(discount, currency):
    if not discount or not discount.is_valid:
        return None
    if discount.amount_off and discount.currency != currency:
        raise ValidationError("The discount currency must match the order currency.")
    currency = currency.lower()
    coupon_id = discount.stripe_coupon_ids.get(currency)
    if coupon_id:
        return coupon_id
    params = {"name": discount.code, "duration": "once"}
    if discount.percent_off:
        params["percent_off"] = float(discount.percent_off)
    else:
        params["amount_off"] = amount_to_minor_units(discount.amount_off)
        params["currency"] = currency
    with stripe_key_for_currency(currency):
        coupon = stripe.Coupon.create(**params)
    discount.stripe_coupon_ids = {**discount.stripe_coupon_ids, currency: coupon.id}
    discount.save(update_fields=["stripe_coupon_ids"])
    return coupon.id


def create_item_checkout_session(request, item):
    params = {
        "mode": "payment",
        "line_items": [item_line_item(item)],
        "success_url": absolute_url(request, "STRIPE_SUCCESS_URL", "payment-success"),
        "cancel_url": absolute_url(request, "STRIPE_CANCEL_URL", "payment-cancel"),
        "metadata": {"item_id": str(item.id)},
    }
    with stripe_key_for_currency(item.currency):
        return stripe.checkout.Session.create(**params)


def create_item_payment_intent(item):
    params = {
        "amount": amount_to_minor_units(item.price),
        "currency": item.currency,
        "description": item.name,
        "metadata": {"item_id": str(item.id)},
        "automatic_payment_methods": {"enabled": True},
    }
    with stripe_key_for_currency(item.currency):
        return stripe.PaymentIntent.create(**params)


def order_stripe_params(request, order):
    totals = order.calculate_totals()
    tax_rate_id = stripe_tax_rate_id(order.tax, totals["currency"])
    line_items = [
        item_line_item(line.item, line.quantity, tax_rate_id)
        for line in order.order_items.select_related("item").all()
    ]
    params = {
        "mode": "payment",
        "line_items": line_items,
        "success_url": absolute_url(request, "STRIPE_SUCCESS_URL", "payment-success"),
        "cancel_url": absolute_url(request, "STRIPE_CANCEL_URL", "payment-cancel"),
        "client_reference_id": str(order.id),
        "metadata": {"order_id": str(order.id)},
    }
    coupon_id = stripe_coupon_id(order.discount, totals["currency"])
    if coupon_id:
        params["discounts"] = [{"coupon": coupon_id}]
    return params, totals


@transaction.atomic
def create_order_checkout_session(request, order):
    params, totals = order_stripe_params(request, order)
    with stripe_key_for_currency(totals["currency"]):
        session = stripe.checkout.Session.create(**params)
    order.stripe_checkout_session_id = session.id
    order.currency = totals["currency"]
    order.save(update_fields=["stripe_checkout_session_id", "currency", "updated_at"])
    return session


@transaction.atomic
def create_order_payment_intent(order):
    totals = order.calculate_totals()
    params = {
        "amount": amount_to_minor_units(totals["total"]),
        "currency": totals["currency"],
        "description": f"Order {order.id}",
        "metadata": {
            "order_id": str(order.id),
            "subtotal": str(totals["subtotal"]),
            "discount": str(totals["discount"]),
            "tax": str(totals["tax"]),
        },
        "automatic_payment_methods": {"enabled": True},
    }
    with stripe_key_for_currency(totals["currency"]):
        intent = stripe.PaymentIntent.create(**params)
    order.stripe_payment_intent_id = intent.id
    order.currency = totals["currency"]
    order.save(update_fields=["stripe_payment_intent_id", "currency", "updated_at"])
    return intent

import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from payments.models import Discount, Item, Order, OrderItem, Tax


@override_settings(
    STRIPE_PUBLISHABLE_KEY="pk_test_public",
    STRIPE_SECRET_KEY="sk_test_default",
    STRIPE_SECRET_KEY_USD="sk_test_usd",
    STRIPE_SECRET_KEY_EUR="sk_test_eur",
    STRIPE_WEBHOOK_SECRET="whsec_test",
)
class PaymentApiTests(TestCase):
    def setUp(self):
        self.item = Item.objects.create(
            name="Item 1",
            description="Description of Item 1",
            price=Decimal("11.11"),
            currency="usd",
        )

    def test_item_page_contains_buy_button_and_endpoint(self):
        response = self.client.get(f"/item/{self.item.id}")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Item 1")
        self.assertContains(response, "Description of Item 1")
        self.assertContains(response, f"/buy/{self.item.id}")
        self.assertContains(response, "redirectToCheckout")
        self.assertContains(response, "PaymentIntent")

    def test_payment_intent_page_contains_payment_element(self):
        response = self.client.get(f"/item/{self.item.id}/payment")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "payment-element")
        self.assertContains(response, f"/payment-intent/{self.item.id}")

    @patch("payments.services.stripe.checkout.Session.create")
    def test_buy_item_creates_checkout_session(self, create_session):
        create_session.return_value = SimpleNamespace(id="cs_test_item", url="https://checkout.stripe.test/cs_test_item")

        response = self.client.get(f"/buy/{self.item.id}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "cs_test_item", "url": "https://checkout.stripe.test/cs_test_item"})
        params = create_session.call_args.kwargs
        self.assertEqual(params["mode"], "payment")
        self.assertEqual(params["line_items"][0]["price_data"]["unit_amount"], 1111)
        self.assertEqual(params["line_items"][0]["price_data"]["currency"], "usd")
        self.assertEqual(params["metadata"], {"item_id": str(self.item.id)})

    @patch("payments.services.stripe.PaymentIntent.create")
    def test_payment_intent_endpoint_returns_client_secret(self, create_intent):
        create_intent.return_value = SimpleNamespace(id="pi_test_item", client_secret="pi_secret")

        response = self.client.get(f"/payment-intent/{self.item.id}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "pi_test_item", "client_secret": "pi_secret"})
        self.assertEqual(create_intent.call_args.kwargs["amount"], 1111)

    def test_order_total_supports_discount_and_tax(self):
        second_item = Item.objects.create(name="Second", price=Decimal("9.00"), currency="usd")
        discount = Discount.objects.create(code="SAVE10", percent_off=Decimal("10"))
        tax = Tax.objects.create(name="VAT", percentage=Decimal("20"))
        order = Order.objects.create(discount=discount, tax=tax)
        OrderItem.objects.create(order=order, item=self.item, quantity=1, unit_price=self.item.price)
        OrderItem.objects.create(order=order, item=second_item, quantity=2, unit_price=second_item.price)

        totals = order.calculate_totals()

        self.assertEqual(totals["subtotal"], Decimal("29.11"))
        self.assertEqual(totals["discount"], Decimal("2.91"))
        self.assertEqual(totals["tax"], Decimal("5.24"))
        self.assertEqual(totals["total"], Decimal("31.44"))
        self.assertEqual(totals["currency"], "usd")

    def test_order_rejects_mixed_currencies(self):
        eur_item = Item.objects.create(name="Euro item", price=Decimal("10.00"), currency="eur")
        order = Order.objects.create()
        OrderItem.objects.create(order=order, item=self.item, unit_price=self.item.price)
        OrderItem.objects.create(order=order, item=eur_item, unit_price=eur_item.price)

        with self.assertRaises(ValidationError):
            order.calculate_totals()

    def test_inclusive_tax_is_reported_but_not_added_to_total(self):
        tax = Tax.objects.create(name="VAT", percentage=Decimal("20"), inclusive=True)
        order = Order.objects.create(tax=tax)
        OrderItem.objects.create(order=order, item=self.item, unit_price=self.item.price)

        totals = order.calculate_totals()

        self.assertEqual(totals["tax"], Decimal("1.85"))
        self.assertEqual(totals["total"], Decimal("11.11"))

    @patch("payments.services.stripe.PaymentIntent.create")
    def test_order_payment_intent_uses_calculated_order_total(self, create_intent):
        order = Order.objects.create()
        OrderItem.objects.create(order=order, item=self.item, unit_price=self.item.price)
        create_intent.return_value = SimpleNamespace(id="pi_test_order", client_secret="pi_order_secret")

        response = self.client.get(f"/orders/{order.id}/payment-intent")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": "pi_test_order", "client_secret": "pi_order_secret"})
        self.assertEqual(create_intent.call_args.kwargs["amount"], 1111)
        self.assertEqual(Order.objects.get(pk=order.pk).stripe_payment_intent_id, "pi_test_order")

    def test_create_order_api_creates_multiple_lines(self):
        second_item = Item.objects.create(name="Second", price=Decimal("9.00"), currency="usd")

        response = self.client.post(
            "/orders",
            data=json.dumps({"items": [{"id": self.item.id, "quantity": 2}, {"id": second_item.id}]}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        order = Order.objects.get(pk=response.json()["id"])
        self.assertEqual(order.order_items.count(), 2)
        self.assertEqual(order.order_items.get(item=self.item).quantity, 2)
        self.assertEqual(response.json()["total"], "31.22")

    @patch("payments.views.stripe.Webhook.construct_event")
    def test_webhook_marks_order_paid(self, construct_event):
        order = Order.objects.create()
        OrderItem.objects.create(order=order, item=self.item, unit_price=self.item.price)
        construct_event.return_value = {
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_webhook", "metadata": {"order_id": str(order.id)}}},
        }

        response = self.client.post(
            "/stripe/webhook",
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="t=1,v1=test",
        )

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PAID)
        self.assertEqual(order.stripe_payment_intent_id, "pi_webhook")

    def test_health_check(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    @patch("payments.services.stripe.Coupon.create")
    @patch("payments.services.stripe.TaxRate.create")
    @patch("payments.services.stripe.checkout.Session.create")
    def test_order_checkout_passes_discount_and_tax_to_stripe(self, create_session, create_tax_rate, create_coupon):
        discount = Discount.objects.create(code="SAVE10", percent_off=Decimal("10"))
        tax = Tax.objects.create(name="VAT", percentage=Decimal("20"))
        order = Order.objects.create(discount=discount, tax=tax)
        OrderItem.objects.create(order=order, item=self.item, unit_price=self.item.price)
        create_tax_rate.return_value = SimpleNamespace(id="txr_test")
        create_coupon.return_value = SimpleNamespace(id="coupon_test")
        create_session.return_value = SimpleNamespace(id="cs_test_order", url=None)

        response = self.client.get(f"/orders/{order.id}/buy")

        self.assertEqual(response.status_code, 200)
        params = create_session.call_args.kwargs
        self.assertEqual(params["discounts"], [{"coupon": "coupon_test"}])
        self.assertEqual(params["line_items"][0]["tax_rates"], ["txr_test"])
        self.assertEqual(Order.objects.get(pk=order.pk).stripe_checkout_session_id, "cs_test_order")

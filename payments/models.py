import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


CURRENCY_CHOICES = [("usd", "USD"), ("eur", "EUR")]


class Item(models.Model):
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default="usd")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.name} ({self.price} {self.currency.upper()})"


class Discount(models.Model):
    code = models.CharField(max_length=50, unique=True)
    percent_off = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("100"))],
    )
    amount_off = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, blank=True)
    active = models.BooleanField(default=True)
    valid_from = models.DateTimeField(blank=True, null=True)
    valid_until = models.DateTimeField(blank=True, null=True)
    # Coupon IDs belong to a Stripe account, so keep one ID per currency/keypair.
    stripe_coupon_ids = models.JSONField(default=dict, blank=True)

    def clean(self):
        super().clean()
        if bool(self.percent_off) == bool(self.amount_off):
            raise ValidationError("Set exactly one of percent_off or amount_off.")
        if self.amount_off and not self.currency:
            raise ValidationError("Currency is required for a fixed-amount discount.")

    @property
    def is_valid(self):
        now = timezone.now()
        return (
            self.active
            and (self.valid_from is None or self.valid_from <= now)
            and (self.valid_until is None or self.valid_until >= now)
        )

    def __str__(self):
        return self.code


class Tax(models.Model):
    name = models.CharField(max_length=100)
    percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("100"))],
    )
    inclusive = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    # Tax Rate IDs belong to a Stripe account, so keep one ID per currency/keypair.
    stripe_tax_rate_ids = models.JSONField(default=dict, blank=True)

    def __str__(self):
        suffix = " inclusive" if self.inclusive else " exclusive"
        return f"{self.name} ({self.percentage}%{suffix})"


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        CANCELED = "canceled", "Canceled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    discount = models.ForeignKey(Discount, null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")
    tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")
    stripe_checkout_session_id = models.CharField(max_length=255, blank=True)
    stripe_payment_intent_id = models.CharField(max_length=255, blank=True)
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Order {self.pk}"

    def calculate_totals(self):
        items = list(self.order_items.select_related("item").all())
        if not items:
            raise ValidationError("An order must contain at least one item.")
        currencies = {line.item.currency for line in items}
        if len(currencies) != 1:
            raise ValidationError("All items in an order must use the same currency.")
        currency = currencies.pop()
        subtotal = sum((line.line_total for line in items), Decimal("0.00"))
        discount_amount = Decimal("0.00")
        if self.discount and self.discount.is_valid:
            if self.discount.percent_off:
                discount_amount = (subtotal * self.discount.percent_off / Decimal("100")).quantize(Decimal("0.01"))
            elif self.discount.amount_off:
                if self.discount.currency != currency:
                    raise ValidationError("The discount currency must match the order currency.")
                discount_amount = min(self.discount.amount_off, subtotal)
        taxable = max(subtotal - discount_amount, Decimal("0.00"))
        tax_amount = Decimal("0.00")
        if self.tax and self.tax.active:
            if self.tax.inclusive:
                tax_amount = (taxable * self.tax.percentage / (Decimal("100") + self.tax.percentage)).quantize(
                    Decimal("0.01")
                )
                total = taxable
            else:
                tax_amount = (taxable * self.tax.percentage / Decimal("100")).quantize(Decimal("0.01"))
                total = taxable + tax_amount
        else:
            total = taxable
        self.currency = currency
        return {
            "currency": currency,
            "subtotal": subtotal,
            "discount": discount_amount,
            "tax": tax_amount,
            "total": total,
        }


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="order_items")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="order_lines")
    quantity = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["order", "item"], name="unique_item_per_order")]

    @property
    def line_total(self):
        return self.unit_price * self.quantity

    def save(self, *args, **kwargs):
        if not self.unit_price:
            self.unit_price = self.item.price
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.item.name} x {self.quantity}"

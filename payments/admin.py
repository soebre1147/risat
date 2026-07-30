from django.contrib import admin

from .models import Discount, Item, Order, OrderItem, Tax


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "price", "currency", "active", "created_at")
    list_filter = ("currency", "active")
    search_fields = ("name", "description")


@admin.register(Discount)
class DiscountAdmin(admin.ModelAdmin):
    list_display = ("code", "percent_off", "amount_off", "currency", "active")
    list_filter = ("active", "currency")
    search_fields = ("code",)


@admin.register(Tax)
class TaxAdmin(admin.ModelAdmin):
    list_display = ("name", "percentage", "inclusive", "active")
    list_filter = ("active", "inclusive")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ("unit_price",)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "status", "currency", "stripe_checkout_session_id", "stripe_payment_intent_id", "created_at")
    list_filter = ("status", "currency")
    search_fields = ("id", "stripe_checkout_session_id", "stripe_payment_intent_id")
    readonly_fields = ("id", "created_at", "updated_at")
    inlines = (OrderItemInline,)

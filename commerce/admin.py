from django.contrib import admin

from .models import Audit, Claim, Company, Delivery, Membership, Order, Outbox, Picking, Product, Site, SitePrice


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("sku", "name", "category", "unit", "available", "stock_at", "active")
    search_fields = ("sku", "name", "external_id")
    list_filter = ("active", "category")
    readonly_fields = ("available", "stock_version", "stock_at")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "site", "status", "payment_status", "exchange_status", "total_minor")
    list_filter = ("status", "payment_status", "exchange_status")
    search_fields = ("id",)
    exclude = ("request_hash", "idempotency_key", "initial_result")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class IntegrationAdmin(ReadOnlyAdmin):
    exclude = ("payload",)
    list_display = ("id", "order_id", "external_id", "created_at", "acknowledged_at")


admin.site.register([Company, Site, SitePrice, Membership])
admin.site.register([Delivery, Picking, Audit, Claim], ReadOnlyAdmin)
admin.site.register(Outbox, IntegrationAdmin)

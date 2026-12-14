from django.contrib import admin
from django import forms
from django.core.validators import RegexValidator

from .models import (Audit, Claim, Company, ContentImage, Delivery, DeliveryWindow, Membership, Order, Outbox, Picking,
                     Product, ReportActivity, PromoCode, PromoRedemption, Site, SitePrice)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("sku", "name", "category", "unit", "available", "stock_at", "active")
    search_fields = ("sku", "name", "external_id")
    list_filter = ("active", "category")
    readonly_fields = ("available", "stock_version", "stock_at")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "image":
            kwargs["queryset"] = ContentImage.objects.only("alt").order_by("alt", "pk")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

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


@admin.register(ReportActivity)
class ReportActivityAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "actor", "action", "dataset", "file_format")
    list_filter = ("action", "dataset", "file_format")
    list_select_related = ("actor",)
    ordering = ("-created_at", "-pk")
    readonly_fields = ("created_at", "actor", "preset", "action", "dataset", "filters", "file_format")


class IntegrationAdmin(ReadOnlyAdmin):
    exclude = ("payload",)
    list_display = ("id", "order_id", "external_id", "created_at", "acknowledged_at")


admin.site.register([Company, Site, SitePrice, Membership])
admin.site.register([Delivery, Picking, Audit, Claim], ReadOnlyAdmin)
admin.site.register(Outbox, IntegrationAdmin)
admin.site.register(PromoRedemption, ReadOnlyAdmin)


class PromoForm(forms.ModelForm):
    class Meta:
        model = PromoCode
        fields = "__all__"

    def clean_code(self):
        code = self.cleaned_data["code"].upper()
        RegexValidator(r"^[A-Z0-9][A-Z0-9_-]{1,39}$")(code)
        return code


@admin.register(PromoCode)
class PromoCodeAdmin(admin.ModelAdmin):
    form = PromoForm
    list_display = ("code", "name", "starts_at", "ends_at", "active")
    list_filter = ("active", "audience_segment")
    search_fields = ("code", "name")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DeliveryWindow)
class DeliveryWindowAdmin(admin.ModelAdmin):
    list_display = ("name", "channel", "zone", "starts_at", "ends_at", "capacity", "fee_minor", "active")
    list_filter = ("channel", "zone", "active")

    def has_delete_permission(self, request, obj=None):
        return False

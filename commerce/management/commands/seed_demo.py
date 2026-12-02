import os

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from commerce.models import Company, Membership, Product, Site, SitePrice, StaffProfile


class Command(BaseCommand):
    help = "Create synthetic data for the local Barkad walkthrough."

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.BARKAD_DEMO:
            raise CommandError("Only available with BARKAD_DEMO=1.")
        password = os.environ.get("BARKAD_DEMO_PASSWORD", "")
        if len(password) < 12:
            raise CommandError("Set BARKAD_DEMO_PASSWORD to at least 12 characters.")
        users = get_user_model()
        for name, role in [
            ("demo-partner", None), ("demo-manager", "manager"), ("demo-warehouse", "warehouse"),
            ("demo-logist", "logist"), ("demo-courier", "courier"), ("demo-expediter", "expediter"),
            ("demo-director", "director"), ("demo-quality", "quality"),
        ]:
            user, created = users.objects.get_or_create(
                username=name, defaults={"is_staff": role in {"manager", "warehouse", "logist"}},
            )
            if created:
                user.set_password(password)
                user.save(update_fields=("password",))
            if role:
                StaffProfile.objects.get_or_create(user=user, defaults={"role": role})
        for name, permissions in (
            ("demo-admin", ("manage_staffprofile", "manage_publicsettings", "manage_delivery_zones")),
            ("demo-finance", ("view_accountsnapshot", "view_accountingdocument", "view_gopaypayment", "view_refundcase")),
            ("demo-marketing", ("manage_marketing_plans", "manage_word_campaign", "manage_referrals")),
            ("demo-editor", ("change_contentpage", "publish_contentpage")),
        ):
            user, created = users.objects.get_or_create(username=name)
            if created:
                user.set_password(password)
                user.save(update_fields=("password",))
                user.user_permissions.add(*Permission.objects.filter(
                    content_type__app_label="commerce", codename__in=permissions,
                ))
        company, _ = Company.objects.get_or_create(name="Демонстрационный партнёр")
        site, _ = Site.objects.get_or_create(company=company, name="Учебная торговая точка")
        Membership.objects.get_or_create(user=users.objects.get(username="demo-partner"), site=site)
        for sku, name, description, price in [
            ("TEST-MANTI", "Манты", "Замороженный полуфабрикат для приготовления на пару.", 32900),
            ("TEST-PELMENI", "Пельмени", "Замороженный полуфабрикат для варки.", 29900),
            ("TEST-VARENIKI", "Вареники", "Замороженные вареники с картофелем.", 21900),
        ]:
            product, _ = Product.objects.get_or_create(external_id=sku, defaults={
                "sku": sku, "name": name, "description": description, "category": "Замороженная продукция",
                "unit": "уп.", "retail_price_minor": price, "available": 40, "stock_version": 1,
                "stock_at": timezone.now(),
            })
            SitePrice.objects.get_or_create(site=site, product=product,
                                            defaults={"amount_minor": price - 3500, "multiple": 2})
        self.stdout.write(self.style.SUCCESS("Synthetic catalog and accounts are ready."))

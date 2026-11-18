import uuid

from django.conf import settings
from django.db import models


class Identified(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class Company(Identified):
    name = models.CharField(max_length=180)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Site(Identified):
    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    name = models.CharField(max_length=180)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.company} · {self.name}"


class Membership(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    site = models.ForeignKey(Site, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "site"], name="unique_user_site")]


class StaffProfile(models.Model):
    class Role(models.TextChoices):
        MANAGER = "manager", "Менеджер"
        WAREHOUSE = "warehouse", "Склад"
        LOGIST = "logist", "Логист"
        COURIER = "courier", "Курьер"
        EXPEDITER = "expediter", "Экспедитор"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="staff_profile")
    role = models.CharField(max_length=24, choices=Role.choices)


class Product(Identified):
    external_id = models.CharField(max_length=160, unique=True)
    sku = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=180)
    category = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    unit = models.CharField(max_length=36)
    retail_price_minor = models.PositiveIntegerField()
    available = models.PositiveIntegerField(default=0)
    stock_version = models.PositiveBigIntegerField(default=0)
    stock_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.sku} · {self.name}"


class SitePrice(models.Model):
    site = models.ForeignKey(Site, on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    amount_minor = models.PositiveIntegerField()
    multiple = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["site", "product"], name="unique_site_product"),
            models.CheckConstraint(condition=models.Q(multiple__gte=1), name="positive_site_multiple"),
        ]


class Order(Identified):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    site = models.ForeignKey(Site, null=True, blank=True, on_delete=models.PROTECT)
    contact = models.CharField(max_length=32)
    address = models.CharField(max_length=400)
    comment = models.CharField(max_length=500, blank=True)
    total_minor = models.PositiveBigIntegerField()
    payment_method = models.CharField(max_length=32)
    status = models.CharField(max_length=24, default="accepted")
    payment_status = models.CharField(max_length=24, default="unpaid")
    exchange_status = models.CharField(max_length=24, default="pending")
    version = models.PositiveIntegerField(default=1)
    idempotency_key = models.CharField(max_length=80)
    request_hash = models.CharField(max_length=64)
    initial_result = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "idempotency_key"], name="unique_order_replay")]


class OrderLine(models.Model):
    order = models.ForeignKey(Order, related_name="lines", on_delete=models.PROTECT)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    sku = models.CharField(max_length=64)
    name = models.CharField(max_length=180)
    unit = models.CharField(max_length=36)
    unit_price_minor = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField()
    held = models.BooleanField(default=True)

    class Meta:
        indexes = [models.Index(fields=["product", "held"])]


class Picking(Identified):
    order = models.OneToOneField(Order, related_name="picking", on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="pending")
    version = models.PositiveIntegerField(default=1)
    actual_lines = models.JSONField(default=dict, blank=True)


class Delivery(Identified):
    order = models.OneToOneField(Order, related_name="delivery", on_delete=models.PROTECT)
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="assigned")
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    actual_lines = models.JSONField(default=dict, blank=True)


class Claim(Identified):
    line = models.ForeignKey(OrderLine, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    reason = models.CharField(max_length=400)
    status = models.CharField(max_length=24, default="open")
    idempotency_key = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "idempotency_key"], name="unique_claim_replay"),
        ]


class Outbox(Identified):
    order = models.OneToOneField(Order, related_name="outbox", on_delete=models.PROTECT)
    payload = models.JSONField()
    external_id = models.CharField(max_length=160, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)


class Audit(models.Model):
    order = models.ForeignKey(Order, related_name="audit", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    previous = models.CharField(max_length=40, blank=True)
    current = models.CharField(max_length=40)
    reason = models.CharField(max_length=400, blank=True)
    happened_at = models.DateTimeField(auto_now_add=True)


class ApiSession(models.Model):
    digest = models.CharField(max_length=64, primary_key=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    expires_at = models.DateTimeField()


class PhoneChallenge(Identified):
    phone = models.CharField(max_length=16, unique=True)
    digest = models.CharField(max_length=64, blank=True)
    issued_at = models.DateTimeField()
    window_started_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used = models.BooleanField(default=False)

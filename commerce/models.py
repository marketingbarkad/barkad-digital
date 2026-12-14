import uuid
from datetime import time

from django.conf import settings
from django.db import models


class Identified(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class Company(Identified):
    name = models.CharField(max_length=180)
    active = models.BooleanField(default=True)
    tax_id = models.CharField(max_length=14, unique=True, null=True, blank=True)
    business_type = models.CharField(max_length=16, blank=True)
    contact_name = models.CharField(max_length=160, blank=True)
    phone = models.CharField(max_length=16, blank=True)
    email = models.EmailField(blank=True)
    legal_address = models.CharField(max_length=400, blank=True)
    cooperation_terms = models.TextField(max_length=4000, blank=True)
    return_terms = models.TextField(max_length=4000, blank=True)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        permissions = [("bulk_transfer_company", "Can transfer responsibility for selected companies")]

    def __str__(self):
        return self.name


class Site(Identified):
    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    name = models.CharField(max_length=180)
    active = models.BooleanField(default=True)
    address = models.CharField(max_length=400, blank=True)

    def __str__(self):
        return f"{self.company} · {self.name}"


class Membership(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    site = models.ForeignKey(Site, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)
    finance_access = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "site"], name="unique_user_site")]


class StaffProfile(models.Model):
    class Role(models.TextChoices):
        MANAGER = "manager", "Менеджер"
        WAREHOUSE = "warehouse", "Склад"
        LOGIST = "logist", "Логист"
        COURIER = "courier", "Курьер"
        EXPEDITER = "expediter", "Экспедитор"
        DIRECTOR = "director", "Руководитель"
        QUALITY = "quality", "Контроль качества"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="staff_profile")
    role = models.CharField(max_length=24, choices=Role.choices)
    display_name = models.CharField(max_length=160, blank=True)
    lifecycle = models.CharField(max_length=16, blank=True)
    client_phone = models.CharField(max_length=16, blank=True)
    client_email = models.EmailField(blank=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        permissions = [("manage_staffprofile", "Can manage operational staff accounts")]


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
    image = models.ForeignKey("ContentImage", null=True, blank=True, on_delete=models.PROTECT)

    def __str__(self):
        return f"{self.sku} · {self.name}"


class StockUpdate(models.Model):
    product_id = models.UUIDField()
    external_id = models.CharField(max_length=160)
    sku = models.CharField(max_length=64)
    previous_version = models.PositiveBigIntegerField()
    version = models.PositiveBigIntegerField()
    previous_available = models.PositiveIntegerField()
    available = models.PositiveIntegerField()
    released_lines = models.PositiveIntegerField()
    applied_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["product_id", "version"], name="unique_stock_update_version")]


class StockRejection(models.Model):
    class Reason(models.TextChoices):
        CONFLICT = "version_conflict", "Конфликт версии остатка"
        UNKNOWN_PRODUCT = "unknown_product", "Товар не найден"
        INVALID_PRODUCT = "invalid_product", "Некорректный ID товара"
        INVALID_QUANTITY = "invalid_quantity", "Некорректное количество"
        INVALID_VERSION = "invalid_version", "Некорректная версия остатка"
        INVALID_ORDER_LIST = "invalid_order_list", "Некорректный список заказов"
        INVALID_ORDER_REFERENCE = "invalid_order_reference", "Некорректная ссылка на заказ"

    reason = models.CharField(max_length=24, choices=Reason.choices)
    external_id = models.CharField(max_length=160, blank=True)
    sku = models.CharField(max_length=64, blank=True)
    version = models.PositiveBigIntegerField(null=True)
    available = models.PositiveIntegerField(null=True)
    rejected_at = models.DateTimeField(auto_now_add=True, db_index=True)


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
    class SourceChannel(models.TextChoices):
        UNKNOWN = "unknown", "Не указан"
        WEB = "web", "Сайт"
        MOBILE = "mobile", "Приложение"

    source_channel = models.CharField(max_length=8, choices=SourceChannel.choices, default=SourceChannel.UNKNOWN)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    site = models.ForeignKey(Site, null=True, blank=True, on_delete=models.PROTECT)
    contact = models.CharField(max_length=32)
    address = models.CharField(max_length=400)
    comment = models.CharField(max_length=500, blank=True)
    total_minor = models.PositiveBigIntegerField()
    pricing = models.JSONField(default=dict, blank=True)
    delivery_window = models.ForeignKey("DeliveryWindow", null=True, blank=True, on_delete=models.PROTECT)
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


class ProductReview(Identified):
    class Status(models.TextChoices):
        PENDING = "pending", "На модерации"
        PUBLISHED = "published", "Опубликован"
        REJECTED = "rejected", "Отклонён"

    product = models.ForeignKey(Product, related_name="reviews", on_delete=models.PROTECT)
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    order_line = models.ForeignKey(OrderLine, on_delete=models.PROTECT)
    rating = models.PositiveSmallIntegerField()
    text = models.TextField(max_length=1000, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    moderator = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="moderated_product_reviews",
                                  null=True, blank=True, on_delete=models.PROTECT)
    reason = models.CharField(max_length=400, blank=True)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    moderated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "buyer"], name="one_review_per_product_buyer"),
            models.CheckConstraint(condition=models.Q(rating__range=(1, 5)), name="product_review_rating_1_to_5"),
        ]
        indexes = [models.Index(fields=["product", "status", "-moderated_at"])]


class Picking(Identified):
    class Priority(models.TextChoices):
        HIGH = "high", "Высокий"
        NORMAL = "normal", "Обычный"
        LOW = "low", "Низкий"

    order = models.OneToOneField(Order, related_name="picking", on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="pending")
    version = models.PositiveIntegerField(default=1)
    actual_lines = models.JSONField(default=dict, blank=True)
    lots = models.JSONField(default=dict, blank=True)
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    quality_required = models.BooleanField(default=False)
    priority = models.CharField(max_length=6, choices=Priority.choices, default=Priority.NORMAL)
    warehouse = models.CharField(max_length=80, blank=True, default="")
    due_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [("dispatch_picking", "Can assign picking to another employee")]


class PickingCheck(models.Model):
    task = models.ForeignKey(Picking, related_name="checks", on_delete=models.PROTECT)
    audit = models.OneToOneField("Audit", on_delete=models.PROTECT)
    checks = models.JSONField(default=dict, blank=True)
    actual_lines = models.JSONField(default=dict)
    lots = models.JSONField(default=dict, blank=True)
    temperature_c = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)


class DeliveryPlan(Identified):
    name = models.CharField(max_length=160)
    day = models.DateField()
    shift = models.CharField(max_length=80)
    vehicle = models.CharField(max_length=80)
    channel = models.CharField(max_length=3)
    capacity = models.PositiveIntegerField()
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="closed_delivery_plans",
                                  null=True, blank=True, on_delete=models.PROTECT)


class Delivery(Identified):
    order = models.ForeignKey(Order, related_name="delivery_attempts", on_delete=models.PROTECT)
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="assigned")
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    actual_lines = models.JSONField(default=dict, blank=True)
    reviewed_content_hash = models.CharField(max_length=64, blank=True, default="")
    acceptance = models.JSONField(default=dict, blank=True)
    completion_temperature_c = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    plan = models.ForeignKey(DeliveryPlan, related_name="stops", null=True, blank=True, on_delete=models.PROTECT)
    position = models.PositiveIntegerField(null=True, blank=True)
    attempt = models.PositiveIntegerField(default=1)
    is_current = models.BooleanField(default=True)
    retry_starts_at = models.DateTimeField(null=True, blank=True)
    retry_ends_at = models.DateTimeField(null=True, blank=True)
    handoff_scheduled_at = models.DateTimeField(null=True, blank=True)
    transport_notes = models.CharField(max_length=400, blank=True, default="")

    class Meta:
        permissions = [("confirm_warehouse_handoff", "Can confirm warehouse handoffs for other pickers")]
        constraints = [
            models.UniqueConstraint(fields=["plan", "position"], name="unique_plan_stop_position"),
            models.UniqueConstraint(fields=["order", "attempt"], name="unique_order_delivery_attempt"),
            models.UniqueConstraint(fields=["order"], condition=models.Q(is_current=True), name="unique_current_delivery"),
        ]


class DeliveryHandoff(models.Model):
    delivery = models.ForeignKey(Delivery, related_name="handoffs", on_delete=models.PROTECT)
    collector = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="warehouse_receipts", on_delete=models.PROTECT)
    delivery_version = models.PositiveIntegerField()
    status = models.CharField(max_length=16)
    packed_lines = models.JSONField()
    lots = models.JSONField(default=dict, blank=True)
    received_lines = models.JSONField()
    places = models.PositiveIntegerField()
    reason = models.CharField(max_length=400, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    warehouse_user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="warehouse_confirmations",
                                       null=True, on_delete=models.PROTECT)
    warehouse_at = models.DateTimeField(null=True)
    collector_temperature_c = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    warehouse_temperature_c = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    warehouse_reason = models.CharField(max_length=400, blank=True)
    retry_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    retry_approved_at = models.DateTimeField(null=True)
    retry_approval_reason = models.CharField(max_length=400, blank=True)

    class Meta:
        permissions = [("approve_handoff_retry", "Can approve a retry after a warehouse handoff rejection")]
        constraints = [models.UniqueConstraint(fields=["delivery", "delivery_version"], name="unique_handoff_revision")]


class DeliveryActionReceipt(models.Model):
    delivery = models.ForeignKey(Delivery, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key = models.CharField(max_length=80)
    request_hash = models.CharField(max_length=64)
    result = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["delivery", "actor", "key"], name="unique_delivery_action_key")]


class ClaimCause(models.TextChoices):
    SHORTAGE = "shortage", "Недостача"
    DAMAGE = "damage", "Повреждение товара или упаковки"
    QUALITY = "quality", "Качество товара"
    WRONG_ITEM = "wrong_item", "Ошибка комплектации"
    TEMPERATURE = "temperature", "Нарушение температурного режима"
    OTHER = "other", "Другая причина"


class Claim(Identified):
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    related_name="assigned_claims", on_delete=models.PROTECT)
    due_on = models.DateField(null=True, blank=True)
    line = models.ForeignKey(OrderLine, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    reason = models.CharField(max_length=400)
    cause = models.CharField(max_length=24, choices=ClaimCause.choices, blank=True, default="")
    status = models.CharField(max_length=24, default="open")
    idempotency_key = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "idempotency_key"], name="unique_claim_replay"),
        ]


class ClaimLot(models.Model):
    claim = models.ForeignKey(Claim, related_name="lot_links", on_delete=models.PROTECT)
    handoff = models.ForeignKey(DeliveryHandoff, on_delete=models.PROTECT)
    code = models.CharField(max_length=64)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("claim", "code"), name="unique_claim_lot_code")]


class ClaimRepeatLink(models.Model):
    repeat = models.OneToOneField(Claim, related_name="repeat_link", on_delete=models.PROTECT)
    original = models.ForeignKey(Claim, related_name="repeat_links", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    note = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.CheckConstraint(condition=~models.Q(repeat=models.F("original")), name="claim_repeat_distinct"),
        ]


class ClaimAssignment(models.Model):
    claim = models.ForeignKey(Claim, related_name="assignments", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="claim_allocations", on_delete=models.PROTECT)
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    due_on = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=400, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")


class ClaimComment(Identified):
    claim = models.ForeignKey(Claim, related_name="comments", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    author = models.CharField(max_length=8, choices=[("partner", "Партнёр"), ("manager", "Менеджер")])
    body = models.CharField(max_length=1000)
    idempotency_key = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(fields=["claim", "actor", "idempotency_key"], name="unique_claim_comment_replay"),
        ]


class ClaimPhoto(Identified):
    claim = models.ForeignKey(Claim, related_name="photos", on_delete=models.CASCADE)
    body = models.BinaryField()
    digest = models.CharField(max_length=64, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
        constraints = [
            models.UniqueConstraint(fields=["claim", "digest"], name="unique_claim_photo_digest"),
        ]


class AccountSnapshot(models.Model):
    site = models.ForeignKey(Site, related_name="account_snapshots", on_delete=models.PROTECT)
    version = models.PositiveBigIntegerField()
    as_of = models.DateTimeField()
    amounts = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["site", "version"], name="unique_site_balance_version")]


class AccountingDocument(Identified):
    site = models.ForeignKey(Site, on_delete=models.PROTECT)
    external_id = models.CharField(max_length=100)
    order = models.ForeignKey(Order, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["site", "external_id"], name="unique_site_accounting_document")]


class AccountingDocumentRevision(models.Model):
    document = models.ForeignKey(AccountingDocument, related_name="revisions", on_delete=models.PROTECT)
    version = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=20)
    number = models.CharField(max_length=100)
    status = models.CharField(max_length=16)
    issued_on = models.DateField(null=True)
    file_sha256 = models.CharField(max_length=64, blank=True)
    payload = models.BinaryField(null=True, editable=False)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["document", "version"], name="unique_accounting_document_version")]


class Outbox(Identified):
    order = models.OneToOneField(Order, related_name="outbox", on_delete=models.PROTECT)
    payload = models.JSONField()
    external_id = models.CharField(max_length=160, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    first_exposed_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=20, default="pending")
    version = models.PositiveIntegerField(default=1)
    failures = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=40, blank=True)
    updated_at = models.DateTimeField(null=True)

    class Meta:
        permissions = [("operate_exchange", "Can inspect and retry the exchange queue")]


class Audit(models.Model):
    claim = models.ForeignKey(Claim, null=True, blank=True, on_delete=models.CASCADE)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                  related_name="private_order_events", on_delete=models.CASCADE)
    order = models.ForeignKey(Order, related_name="audit", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    delivery = models.ForeignKey(Delivery, null=True, blank=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    previous = models.CharField(max_length=40, blank=True)
    current = models.CharField(max_length=40)
    reason = models.CharField(max_length=400, blank=True)
    happened_at = models.DateTimeField(auto_now_add=True)


class OrderCorrection(models.Model):
    order = models.ForeignKey(Order, related_name="corrections", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    before = models.JSONField()
    after = models.JSONField()
    reason = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["order", "version"], name="unique_order_correction_version")]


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
    sms_state = models.CharField(max_length=16, default="legacy")
    sms_reference = models.CharField(max_length=12, blank=True)


class NikitaSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    sender = models.CharField(max_length=14, blank=True)
    ciphertext = models.BinaryField(default=bytes, editable=False)
    enabled = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        permissions = [("manage_nikita", "Can configure the Nikita SMS integration")]
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="singleton_nikita_settings")]


class NikitaSettingsChange(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(unique=True)
    enabled = models.BooleanField()
    sender = models.CharField(max_length=14, blank=True)
    credentials_changed = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)


class GoPayPayment(Identified):
    order = models.OneToOneField(Order, related_name="gopay_payment", on_delete=models.PROTECT)
    amount_minor = models.PositiveBigIntegerField()
    provider_id = models.CharField(max_length=32, null=True, unique=True)
    checkout_url = models.URLField(blank=True)
    status = models.CharField(max_length=16, default="creating")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class FreedomPayTestPayment(Identified):
    provider_id = models.CharField(max_length=20, unique=True)
    order_ref = models.CharField(max_length=50, unique=True)
    amount_minor = models.PositiveBigIntegerField()
    status = models.CharField(max_length=16, default="created")
    source = models.CharField(max_length=16, default="create")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)


class GoPayStatusChange(models.Model):
    payment = models.ForeignKey(GoPayPayment, related_name="status_changes", on_delete=models.CASCADE)
    previous = models.CharField(max_length=16)
    current = models.CharField(max_length=16)
    source = models.CharField(max_length=16)
    happened_at = models.DateTimeField()


class GoPayDiscrepancy(models.Model):
    fingerprint = models.CharField(max_length=64, unique=True)
    order_ref = models.CharField(max_length=32, db_index=True)
    provider_id = models.CharField(max_length=32, blank=True)
    event = models.CharField(max_length=32)
    reason = models.CharField(max_length=24)
    amount_minor = models.PositiveBigIntegerField(null=True)
    expected_minor = models.PositiveBigIntegerField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class GoPayDiscrepancyReview(models.Model):
    discrepancy = models.OneToOneField(GoPayDiscrepancy, related_name="review", on_delete=models.PROTECT)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    note = models.CharField(max_length=400)
    reviewed_at = models.DateTimeField(auto_now_add=True)


class RefundCase(Identified):
    payment = models.ForeignKey(GoPayPayment, related_name="refund_cases", on_delete=models.PROTECT)
    proposed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                    related_name="proposed_refund_cases")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT,
                                    related_name="reviewed_refund_cases")
    amount_minor = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=400)
    review_reason = models.CharField(max_length=400, blank=True)
    idempotency_key = models.CharField(max_length=80)
    status = models.CharField(max_length=16, default="pending_review")
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True)
    execution_status = models.CharField(max_length=24, default="not_submitted")

    class Meta:
        permissions = [
            ("review_refundcase", "Can independently review a refund request"),
            ("execute_refundcase", "Can execute and reconcile a simulated refund"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["proposed_by", "idempotency_key"], name="unique_refund_proposal_replay"),
            models.CheckConstraint(condition=models.Q(amount_minor__gt=0), name="positive_refund_case_amount"),
        ]


class DemoRefundReceipt(Identified):
    case = models.OneToOneField(RefundCase, related_name="demo_receipt", on_delete=models.PROTECT)
    amount_minor = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class ContentPage(Identified):
    class Language(models.TextChoices):
        RUSSIAN = "ru", "Русский"
        KYRGYZ = "ky", "Кыргызча"

    class Kind(models.TextChoices):
        PAGE = "page", "Страница"
        BANNER = "banner", "Баннер"
        NEWS = "news", "Новость"
        RECIPE = "recipe", "Рецепт"
        B2B_OFFER = "b2b_offer", "Акция для партнёров"

    slug = models.SlugField(max_length=80)
    language = models.CharField(max_length=2, choices=Language.choices)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    title = models.CharField(max_length=160)
    body = models.TextField()
    seo_description = models.CharField(max_length=300, blank=True)
    seo_fields = models.JSONField(default=dict, blank=True)
    translation_of = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT,
                                          related_name="kyrgyz_translation")
    recipe_product_ids = models.JSONField(default=list, blank=True)
    indexable = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    image = models.ForeignKey("ContentImage", null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        permissions = [("publish_contentpage", "Can publish and withdraw content")]
        constraints = [models.UniqueConstraint(fields=["language", "slug"], name="unique_content_path")]


class WebsiteMenuItem(Identified):
    class Area(models.TextChoices):
        MAIN = "main", "Основное меню"
        SECONDARY = "secondary", "Дополнительное меню"
        FOOTER = "footer", "Подвал"
        MOBILE = "mobile", "Меню мобильной версии сайта"

    language = models.CharField(max_length=2, choices=ContentPage.Language.choices)
    area = models.CharField(max_length=12, choices=Area.choices)
    title = models.CharField(max_length=80)
    rank = models.PositiveSmallIntegerField(default=10)
    enabled = models.BooleanField(default=True)
    parent = models.ForeignKey("self", null=True, blank=True, related_name="children", on_delete=models.PROTECT)
    page = models.ForeignKey(ContentPage, null=True, blank=True, on_delete=models.PROTECT)
    route = models.CharField(max_length=20, blank=True)
    external_url = models.URLField(max_length=2048, blank=True)
    version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["language", "area", "rank"])]
        constraints = [models.CheckConstraint(
            condition=(models.Q(page__isnull=False, route="", external_url="") |
                       (models.Q(page__isnull=True, external_url="") & ~models.Q(route="")) |
                       (models.Q(page__isnull=True, route="") & ~models.Q(external_url=""))),
            name="website_menu_one_destination",
        )]


class CatalogTranslation(models.Model):
    SOURCE = "source"
    PRODUCT_LANGUAGES = [*ContentPage.Language.choices, (SOURCE, "Исходные характеристики")]

    product = models.ForeignKey(Product, on_delete=models.CASCADE, null=True, blank=True)
    category = models.CharField(max_length=120, blank=True)
    language = models.CharField(max_length=6, choices=PRODUCT_LANGUAGES)
    draft = models.JSONField(default=dict, blank=True)
    published = models.JSONField(default=dict, blank=True)
    version = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(product__isnull=False, category="") |
                           (models.Q(product__isnull=True) & ~models.Q(category=""))),
                name="catalog_translation_one_source",
            ),
            models.UniqueConstraint(
                fields=("product", "language"), condition=models.Q(product__isnull=False),
                name="catalog_translation_product_language",
            ),
            models.UniqueConstraint(
                fields=("category", "language"), condition=models.Q(product__isnull=True),
                name="catalog_translation_category_language",
            ),
        ]


class CatalogTranslationRevision(models.Model):
    translation = models.ForeignKey(CatalogTranslation, on_delete=models.CASCADE, related_name="revisions")
    version = models.PositiveIntegerField()
    action = models.CharField(max_length=10)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    draft = models.JSONField(default=dict, blank=True)
    published = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("translation", "version"), name="catalog_translation_revision_version"),
        ]


class CatalogPath(models.Model):
    translation = models.ForeignKey(CatalogTranslation, related_name="paths", on_delete=models.PROTECT)
    language = models.CharField(max_length=2, choices=ContentPage.Language.choices)
    kind = models.CharField(max_length=8, choices=(("product", "Товар"), ("category", "Категория")))
    slug = models.SlugField(max_length=80)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["language", "kind", "slug"], name="unique_catalog_seo_path")]


class HomeBlock(Identified):
    class Kind(models.TextChoices):
        BANNER = "banner", "Баннер"
        COLLECTION = "collection", "Подборка товаров"

    class CatalogSection(models.TextChoices):
        NEW = "new", "Новинки"
        OFFERS = "offers", "Акции"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    catalog_section = models.CharField(max_length=6, choices=CatalogSection.choices, blank=True)
    language = models.CharField(max_length=2, choices=ContentPage.Language.choices)
    rank = models.PositiveSmallIntegerField(default=10)
    website = models.BooleanField(default=True)
    mobile = models.BooleanField(default=False)
    enabled = models.BooleanField(default=False)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    banner = models.ForeignKey(ContentPage, null=True, blank=True, on_delete=models.PROTECT)
    target = models.CharField(max_length=12, blank=True)
    button_label = models.CharField(max_length=45, blank=True)
    title = models.CharField(max_length=140, blank=True)
    body = models.CharField(max_length=280, blank=True)
    product_ids = models.JSONField(default=list, blank=True)
    version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["language", "enabled", "rank"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(website=True) | models.Q(mobile=True),
                                   name="homepage_block_has_channel"),
            models.CheckConstraint(
                condition=(models.Q(starts_at__isnull=True) | models.Q(ends_at__isnull=True)
                           | models.Q(ends_at__gt=models.F("starts_at"))),
                name="homepage_block_valid_schedule",
            ),
        ]


class ContentRevision(Identified):
    page = models.ForeignKey(ContentPage, related_name="revisions", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    action = models.CharField(max_length=12)
    reason = models.CharField(max_length=400, blank=True)
    title = models.CharField(max_length=160)
    body = models.TextField()
    seo_description = models.CharField(max_length=300, blank=True)
    seo_fields = models.JSONField(default=dict, blank=True)
    translation_of = models.ForeignKey(ContentPage, null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="localized_publications")
    recipe_product_ids = models.JSONField(default=list, blank=True)
    indexable = models.BooleanField(default=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    website = models.BooleanField(default=False)
    mobile = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    image = models.ForeignKey("ContentImage", null=True, blank=True, on_delete=models.PROTECT)

    audience_segment = models.ForeignKey("AudienceSegment", null=True, blank=True, on_delete=models.PROTECT,
                                         related_name="banner_publications")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["page", "version"], name="unique_publication_version")]


class MediaFolder(Identified):
    name = models.CharField(max_length=80)
    name_key = models.CharField(max_length=240, unique=True, editable=False)

    class Meta:
        ordering = ("name_key",)

    def __str__(self):
        return self.name


class MediaTag(Identified):
    name = models.CharField(max_length=40)
    name_key = models.CharField(max_length=120, unique=True, editable=False)

    class Meta:
        ordering = ("name_key",)

    def __str__(self):
        return self.name


class ContentImage(Identified):
    tags = models.ManyToManyField(MediaTag, blank=True, related_name="images")
    folder = models.ForeignKey(MediaFolder, null=True, blank=True, on_delete=models.PROTECT)
    alt = models.CharField(max_length=160)
    body = models.BinaryField(editable=False)
    width = models.PositiveSmallIntegerField()
    height = models.PositiveSmallIntegerField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.alt


class ContentImageFile(models.Model):
    class Kind(models.TextChoices):
        ORIGINAL = "original", "Оригинал"
        THUMBNAIL = "thumbnail", "Миниатюра"
        CATALOG = "catalog", "Каталог"

    image = models.ForeignKey(ContentImage, on_delete=models.CASCADE, related_name="files")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    filename = models.CharField(max_length=255, blank=True)
    body = models.BinaryField(editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["image", "kind"], name="unique_content_image_file_kind")]


class ContentRoute(models.Model):
    page = models.ForeignKey(ContentPage, on_delete=models.PROTECT)
    language = models.CharField(max_length=2)
    slug = models.SlugField(max_length=80)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    reason = models.CharField(max_length=400, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["language", "slug"], name="unique_content_route")]


class PartnerApplication(Identified):
    class BusinessType(models.TextChoices):
        STORE = "store", "Магазин"
        CHAIN = "chain", "Торговая сеть"
        HORECA = "horeca", "HoReCa"
        DISTRIBUTOR = "distributor", "Дистрибьютор"
        OTHER = "other", "Другое"

    class Status(models.TextChoices):
        NEW = "new", "Новая"
        REVIEWING = "reviewing", "В обработке"
        CLARIFICATION = "clarification", "Ожидает уточнения"
        REJECTED = "rejected", "Отклонена"
        APPROVED = "approved", "Одобрена"

    company_name = models.CharField(max_length=180)
    tax_id = models.CharField(max_length=14, db_index=True)
    kind = models.CharField(max_length=16, choices=BusinessType.choices)
    contact_name = models.CharField(max_length=160)
    phone = models.CharField(max_length=16, db_index=True)
    email = models.EmailField(blank=True)
    legal_address = models.CharField(max_length=400, blank=True)
    site_name = models.CharField(max_length=180)
    delivery_address = models.CharField(max_length=400)
    expected_volume = models.CharField(max_length=180, blank=True)
    comment = models.CharField(max_length=1000, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    version = models.PositiveIntegerField(default=1)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    site = models.ForeignKey(Site, null=True, on_delete=models.PROTECT)
    idempotency_key = models.CharField(max_length=80, unique=True)
    request_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class PartnerDecision(models.Model):
    application = models.ForeignKey(PartnerApplication, related_name="decisions", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    action = models.CharField(max_length=16)
    before = models.CharField(max_length=16)
    after = models.CharField(max_length=16)
    reason = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)


class ClaimDecision(models.Model):
    claim = models.ForeignKey(Claim, related_name="decisions", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    state = models.CharField(max_length=24)
    reason = models.CharField(max_length=400)
    cause = models.CharField(max_length=24, choices=ClaimCause.choices, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)


class WarehouseReturn(Identified):
    delivery = models.OneToOneField(Delivery, related_name="warehouse_return", on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="expected")
    version = models.PositiveIntegerField(default=1)
    expected_lines = models.JSONField()
    actual_lines = models.JSONField(default=dict)
    decision = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    received_at = models.DateTimeField(null=True)
    assessed_at = models.DateTimeField(null=True)
    conditions = models.JSONField(null=True, blank=True)
    transport_notes = models.CharField(max_length=400, blank=True)

    def quantities(self):
        for sku in sorted(self.expected_lines.keys() | self.actual_lines.keys()):
            expected = self.expected_lines.get(sku, 0)
            received = self.actual_lines.get(sku, 0)
            yield sku, expected, received, max(0, expected - received)


class ReturnMeasurement(models.Model):
    audit = models.OneToOneField(Audit, related_name="return_measurement", on_delete=models.PROTECT)
    temperature_c = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    minutes_outside_storage = models.PositiveIntegerField(null=True, blank=True)


class UnidentifiedReturn(Identified):
    reported_product = models.CharField(max_length=120, blank=True)
    quantity = models.PositiveIntegerField()
    condition = models.CharField(max_length=12)
    notes = models.CharField(max_length=400)
    registered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                      related_name="unidentified_returns_registered")
    created_at = models.DateTimeField(auto_now_add=True)
    warehouse_return = models.ForeignKey(WarehouseReturn, null=True, blank=True, on_delete=models.PROTECT,
                                         related_name="identified_entries")
    identified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT,
                                      related_name="unidentified_returns_identified")
    identified_at = models.DateTimeField(null=True)
    resolution = models.CharField(max_length=400, blank=True)


class Cancellation(Identified):
    order = models.ForeignKey(Order, related_name="cancellations", on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="pending_review")
    version = models.PositiveIntegerField(default=1)
    reason = models.CharField(max_length=400)
    review_reason = models.CharField(max_length=400, blank=True)
    idempotency_key = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["order", "idempotency_key"], name="unique_cancellation_replay"),
            models.UniqueConstraint(fields=["order"], condition=models.Q(status__in=["pending_review", "external_pending"]),
                                    name="one_active_cancellation"),
        ]


class NotificationReceipt(models.Model):
    event = models.ForeignKey(Audit, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["event", "user"], name="unique_inbox_receipt")]


class CustomerProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="customer_profile")
    name = models.CharField(max_length=120, blank=True)
    language = models.CharField(max_length=2, choices=ContentPage.Language.choices, default=ContentPage.Language.RUSSIAN)
    marketing_opt_in = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)


class MarketingConsent(models.Model):
    profile = models.ForeignKey(CustomerProfile, related_name="consents", on_delete=models.CASCADE)
    allowed = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)


class AudienceSegment(Identified):
    class PurchaseHistory(models.TextChoices):
        ALL = "all", "Любая история покупок"
        NONE = "none", "Без доставленных заказов"
        PURCHASED = "purchased", "От одного доставленного заказа"
        REPEAT = "repeat", "От двух доставленных заказов"

    name = models.CharField(max_length=120)
    language = models.CharField(max_length=3, default="all")
    purchase_history = models.CharField(max_length=9, choices=PurchaseHistory.choices, default=PurchaseHistory.ALL)
    purchase_category = models.CharField(max_length=120, blank=True)
    category_min_orders = models.PositiveSmallIntegerField(null=True, blank=True)
    category_period_days = models.PositiveSmallIntegerField(null=True, blank=True)
    avg_order_min_minor = models.PositiveBigIntegerField(null=True, blank=True)
    avg_order_period_days = models.PositiveSmallIntegerField(null=True, blank=True)
    promo_min_orders = models.PositiveSmallIntegerField(null=True, blank=True)
    promo_period_days = models.PositiveSmallIntegerField(null=True, blank=True)
    registration_period_days = models.PositiveSmallIntegerField(null=True, blank=True)
    inactivity_period_days = models.PositiveSmallIntegerField(null=True, blank=True)
    frequency_min_orders = models.PositiveSmallIntegerField(null=True, blank=True)
    frequency_period_days = models.PositiveSmallIntegerField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [("manage_marketing_plans", "Can manage audiences and campaign drafts")]


    @property
    def avg_order_min_som(self):
        if self.avg_order_min_minor is None:
            return ""
        whole, fraction = divmod(self.avg_order_min_minor, 100)
        return f"{whole}.{fraction:02}"

    def __str__(self):
        return self.name


class AudienceSnapshot(models.Model):
    segment = models.ForeignKey(AudienceSegment, related_name="snapshots", on_delete=models.CASCADE)
    segment_version = models.PositiveIntegerField()
    criteria = models.JSONField()
    audience_count = models.PositiveIntegerField()
    calculated_at = models.DateTimeField()
    day = models.DateField()
    scheduled = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=("segment", "segment_version", "-calculated_at", "-id"),
                                name="audience_snapshot_latest")]
        constraints = [models.UniqueConstraint(fields=("segment", "segment_version", "day"),
                                               condition=models.Q(scheduled=True), name="audience_daily_snapshot")]


class CampaignDraft(Identified):
    segment = models.ForeignKey(AudienceSegment, on_delete=models.PROTECT)
    name = models.CharField(max_length=120)
    channel = models.CharField(max_length=12)
    message = models.CharField(max_length=2000)
    planned_at = models.DateTimeField(null=True, blank=True)
    budget_minor = models.PositiveBigIntegerField(null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    launched_at = models.DateTimeField(null=True, blank=True)
    launched_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="launched_marketing_campaigns")
    launch_report = models.JSONField(default=dict, blank=True)
    scheduled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name="scheduled_marketing_campaigns")
    scheduled_segment_version = models.PositiveIntegerField(null=True, blank=True)
    schedule_error = models.CharField(max_length=32, blank=True)

    @property
    def status(self):
        if self.launched_at:
            return "launched"
        if self.schedule_error:
            return "schedule_blocked"
        return "scheduled" if self.scheduled_by_id else "draft"

    class Meta:
        permissions = [("launch_campaign", "Can launch internal marketing campaigns")]
        indexes = [models.Index(fields=("planned_at", "id"), name="campaign_schedule_due",
                                condition=models.Q(scheduled_by__isnull=False, launched_at__isnull=True,
                                                   schedule_error=""))]


class MarketingScenario(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    enabled_since = models.DateTimeField(null=True, blank=True)
    authorized_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    channel = models.CharField(max_length=12, default="in_app")
    message_ru = models.CharField(max_length=2000, blank=True)
    message_ky = models.CharField(max_length=2000, blank=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True


class FirstPurchaseScenario(MarketingScenario):
    delay_hours = models.PositiveSmallIntegerField(default=24)
    promo = models.ForeignKey("PromoCode", null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="first_purchase_singleton")]


class CartReminderScenario(MarketingScenario):
    delay_hours = models.PositiveSmallIntegerField(default=24)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="cart_reminder_singleton")]


class ReactivationScenario(MarketingScenario):
    delay_days = models.PositiveSmallIntegerField(default=30)
    promo = models.ForeignKey("PromoCode", null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="reactivation_singleton")]


class CampaignNotice(Identified):
    campaign = models.ForeignKey(CampaignDraft, null=True, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    sent_at = models.DateTimeField()
    read_at = models.DateTimeField(null=True, blank=True)
    scenario_label = models.CharField(max_length=120, blank=True)
    scenario_message = models.TextField(blank=True)
    cart_version = models.PositiveIntegerField(null=True, blank=True)
    reactivation_order = models.ForeignKey(Order, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("campaign", "user"), name="unique_campaign_recipient"),
            models.UniqueConstraint(fields=("user",), condition=models.Q(campaign__isnull=True, cart_version__isnull=True,
                                                                          reactivation_order__isnull=True),
                                    name="unique_first_purchase_recipient"),
            models.UniqueConstraint(fields=("user", "reactivation_order"), condition=models.Q(reactivation_order__isnull=False),
                                    name="unique_reactivation_period"),
            models.UniqueConstraint(fields=("user", "cart_version"), condition=models.Q(cart_version__isnull=False),
                                    name="unique_cart_reminder_version"),
        ]
        indexes = [models.Index(fields=("user", "-sent_at"), name="campaign_notice_user_sent")]


class PushDevice(Identified):
    session = models.OneToOneField(ApiSession, on_delete=models.CASCADE)
    installation_id = models.CharField(max_length=128, unique=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)


class CampaignPush(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued"
        SENT = "sent"
        SKIPPED = "skipped"
        FAILED = "failed"

    notice = models.ForeignKey(CampaignNotice, on_delete=models.CASCADE, related_name="push_deliveries")
    device_id = models.UUIDField()
    status = models.CharField(max_length=7, choices=Status.choices, default=Status.QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("notice", "device_id"), name="unique_campaign_push_device")]
        indexes = [models.Index(fields=("status", "next_attempt_at"), name="campaign_push_schedule")]


class CampaignPreview(models.Model):
    campaign = models.ForeignKey(CampaignDraft, related_name="previews", on_delete=models.PROTECT)
    campaign_version = models.PositiveIntegerField()
    segment_version = models.PositiveIntegerField()
    criteria = models.JSONField()
    audience_count = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    calculated_at = models.DateTimeField(auto_now_add=True)


class WordCampaign(Identified):
    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ACTIVE = "active", "Опубликована"
        CLOSED = "closed", "Завершена"

    title = models.CharField(max_length=120, default="Собери слово БАРКАД")
    word = models.CharField(max_length=12, default="БАРКАД")
    minimum_minor = models.PositiveBigIntegerField(default=150_000)
    rare_letter = models.CharField(max_length=1, default="К")
    rarest_letter = models.CharField(max_length=1, default="Д")
    rare_every = models.PositiveIntegerField(default=100)
    rarest_every = models.PositiveIntegerField(default=150)
    prize_title = models.CharField(max_length=120, default="Корзина со всей продукцией БАРКАД")
    prize_details = models.CharField(max_length=400, blank=True)
    prize_limit = models.PositiveIntegerField(null=True, blank=True)
    prize_items = models.JSONField(default=list)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    version = models.PositiveIntegerField(default=1)
    orders_counted = models.PositiveBigIntegerField(default=0)
    rare_issued = models.PositiveBigIntegerField(default=0)
    rarest_issued = models.PositiveBigIntegerField(default=0)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)

    class Meta:
        permissions = [
            ("manage_word_campaign", "Can configure word campaigns and record prize handover"),
            ("confirm_word_purchase", "Can confirm cash receipts for a word campaign"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["status"], condition=models.Q(status="active"),
                                    name="single_published_word_campaign"),
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")),
                                   name="valid_word_campaign_period"),
            models.CheckConstraint(condition=models.Q(rare_every__gte=2, rarest_every__gt=models.F("rare_every")),
                                   name="valid_word_campaign_frequency"),
        ]


class WordAward(models.Model):
    campaign = models.ForeignKey(WordCampaign, related_name="awards", on_delete=models.PROTECT)
    order = models.OneToOneField(Order, related_name="word_award", on_delete=models.PROTECT)
    ordinal = models.PositiveBigIntegerField()
    letter = models.CharField(max_length=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "ordinal"], name="unique_word_award_position"),
        ]


class WordPrize(Identified):
    campaign = models.ForeignKey(WordCampaign, related_name="prizes", on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="word_prizes")
    award = models.OneToOneField(WordAward, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    handed_at = models.DateTimeField(null=True, blank=True)
    handed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT,
                                  related_name="handed_word_prizes")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "user"], name="one_word_prize_per_customer")]


class RetailReceipt(models.Model):
    order = models.OneToOneField(Order, on_delete=models.PROTECT)
    reference = models.CharField(max_length=100, unique=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now_add=True)


class ReferralProgram(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    reward_minor = models.PositiveBigIntegerField(null=True, blank=True)
    minimum_minor = models.PositiveBigIntegerField(null=True, blank=True)
    enabled = models.BooleanField(default=False)
    spend_enabled = models.BooleanField(default=False)
    android_url = models.URLField(blank=True)
    ios_url = models.URLField(blank=True)
    version = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [("manage_referrals", "Can configure the retail referral program")]
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="singleton_referral_program")]


def new_referral_code():
    return uuid.uuid4().hex


class ReferralWallet(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="referral_wallet")
    code = models.CharField(max_length=32, unique=True, default=new_referral_code, editable=False)
    balance_minor = models.PositiveBigIntegerField(default=0)


class ReferralInvitation(models.Model):
    wallet = models.ForeignKey(ReferralWallet, related_name="invitations", on_delete=models.PROTECT)
    invitee = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reward_minor = models.PositiveBigIntegerField()
    minimum_minor = models.PositiveBigIntegerField()
    program_version = models.PositiveIntegerField()
    awarded_order = models.OneToOneField(Order, null=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class BonusLedgerEntry(models.Model):
    wallet = models.ForeignKey(ReferralWallet, related_name="entries", on_delete=models.PROTECT)
    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="bonus_entries")
    kind = models.CharField(max_length=10)
    delta_minor = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["order", "kind"], name="unique_bonus_operation_per_order"),
            models.CheckConstraint(condition=models.Q(kind="spend", delta_minor__lt=0)
                                   | models.Q(kind__in=("reward", "restore"), delta_minor__gt=0),
                                   name="valid_bonus_entry_amount"),
        ]


class SharedCart(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    version = models.PositiveIntegerField(default=0)
    quantities = models.JSONField(default=dict, blank=True)
    changed_at = models.DateTimeField(null=True, db_index=True)


class SavedAddress(Identified):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    label = models.CharField(max_length=80)
    address = models.CharField(max_length=400)
    is_default = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user"], condition=models.Q(is_default=True, active=True),
                                               name="unique_default_address")]


class Favorite(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "product"], name="unique_customer_favorite")]


class DeliveryZone(Identified):
    name = models.CharField(max_length=140)
    addresses = models.JSONField(default=list)
    active = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        permissions = [("manage_delivery_zones", "Can configure delivery zones and address coverage")]

    def __str__(self):
        return self.name


class DeliveryZoneChange(models.Model):
    zone = models.ForeignKey(DeliveryZone, related_name="history", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    before = models.JSONField(default=dict)
    after = models.JSONField()
    reason = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("zone", "version"), name="unique_delivery_zone_change")]


class DeliveryWindow(Identified):
    name = models.CharField(max_length=180)
    channel = models.CharField(max_length=3, choices=[("b2c", "Розница"), ("b2b", "Опт")])
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    capacity = models.PositiveIntegerField()
    fee_minor = models.PositiveIntegerField()
    minimum_minor = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=False)
    zone = models.ForeignKey(DeliveryZone, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(capacity__gte=1), name="delivery_window_positive_capacity"),
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="delivery_window_valid_range"),
        ]

    def __str__(self):
        return f"{self.name} · {self.starts_at}"


class PromoCode(Identified):
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=180)
    name_ky = models.CharField("Название на кыргызском", max_length=180, blank=True)
    audience_segment = models.ForeignKey(AudienceSegment, verbose_name="Сегмент B2C", null=True, blank=True,
                                         on_delete=models.PROTECT)
    fixed_minor = models.PositiveIntegerField(null=True, blank=True)
    rate_bps = models.PositiveIntegerField(null=True, blank=True)
    minimum_minor = models.PositiveIntegerField(default=0)
    category = models.CharField(max_length=120, blank=True)
    target_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    max_uses = models.PositiveIntegerField(null=True, blank=True)
    per_user_limit = models.PositiveIntegerField(default=1)
    budget_minor = models.PositiveIntegerField(null=True, blank=True)
    active = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="promo_valid_range"),
            models.CheckConstraint(condition=models.Q(per_user_limit__gte=1), name="promo_positive_user_limit"),
            models.CheckConstraint(condition=(
                models.Q(fixed_minor__isnull=False, fixed_minor__gte=1, rate_bps__isnull=True)
                | models.Q(fixed_minor__isnull=True, rate_bps__isnull=False, rate_bps__gte=1, rate_bps__lte=10000)
            ), name="promo_single_positive_discount"),
        ]

    def __str__(self):
        return self.code


class PromoRedemption(models.Model):
    promo = models.ForeignKey(PromoCode, related_name="redemptions", on_delete=models.PROTECT)
    order = models.OneToOneField(Order, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    discount_minor = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class StaffInvitation(models.Model):
    profile = models.ForeignKey(StaffProfile, related_name="invitations", on_delete=models.PROTECT)
    digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)
    revoked = models.BooleanField(default=False)


class StaffChange(models.Model):
    profile = models.ForeignKey(StaffProfile, related_name="changes", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=16)
    previous = models.CharField(max_length=16, blank=True)
    current = models.CharField(max_length=16)
    reason = models.CharField(max_length=400, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class CompanyNote(Identified):
    company = models.ForeignKey(Company, related_name="notes", on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    text = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)


class CompanyTransfer(models.Model):
    company = models.ForeignKey(Company, related_name="transfers", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT)
    previous_manager = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="+", null=True, on_delete=models.PROTECT)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT)
    reason = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)


class ReportPreset(Identified):
    class Cadence(models.TextChoices):
        DAILY = "daily", "Ежедневно"
        WEEKLY = "weekly", "Еженедельно"
        MONTHLY = "monthly", "Ежемесячно"

    class FileFormat(models.TextChoices):
        CSV = "csv", "CSV"
        XLSX = "xlsx", "Excel (XLSX)"

    class DeliveryMode(models.TextChoices):
        ATTACHMENT = "attachment", "Файл во вложении"
        LINK = "link", "Ссылка с входом в Back Office"

    class ReportLanguage(models.TextChoices):
        TECHNICAL = "", "Технические заголовки"
        RUSSIAN = "ru", "Русский"
        KYRGYZ = "ky", "Кыргызча"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=120)
    parameters = models.JSONField()
    report_cadence = models.CharField(max_length=7, choices=Cadence.choices, default=Cadence.DAILY)
    daily_from = models.DateField(null=True, blank=True)
    daily_result = models.JSONField(default=dict, blank=True)
    daily_email_to = models.EmailField(blank=True)
    daily_email_mode = models.CharField(max_length=10, choices=DeliveryMode.choices, default=DeliveryMode.ATTACHMENT)
    daily_email_format = models.CharField(max_length=4, choices=FileFormat.choices, default=FileFormat.CSV)
    report_language = models.CharField(max_length=2, choices=ReportLanguage.choices, blank=True,
                                       default=ReportLanguage.TECHNICAL)
    daily_email_send_time = models.TimeField(default=time(0, 0))
    daily_email_delivery = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "name"], name="unique_report_preset_name")]


class ReportActivity(models.Model):
    class Action(models.TextChoices):
        GENERATE = "generate", "Формирование по расписанию"
        EXPORT = "export", "Скачивание"

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    preset = models.ForeignKey(ReportPreset, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=8, choices=Action.choices)
    dataset = models.CharField(max_length=16)
    filters = models.JSONField()
    file_format = models.CharField(max_length=4, choices=ReportPreset.FileFormat.choices, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class BulkTransfer(Identified):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    idempotency_key = models.CharField(max_length=80)
    request_hash = models.CharField(max_length=64)
    items = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["actor", "idempotency_key"], name="unique_bulk_transfer_key")]


class PublicSettings(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    values = models.JSONField()
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="single_public_settings")]
        permissions = [("manage_publicsettings", "Can change public application settings")]


class SettingsRevision(models.Model):
    version = models.PositiveIntegerField(unique=True)
    action = models.CharField(max_length=16)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    before = models.JSONField()
    after = models.JSONField()
    reason = models.CharField(max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)

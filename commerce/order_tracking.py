from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware


STAGE_LABELS = {
    "accepted": "Заказ принят",
    "confirmed": "Заказ подтверждён",
    "picking": "Заказ собирают",
    "ready": "Заказ собран",
    "collected": "Заказ передан курьеру",
    "in_transit": "Заказ в пути",
    "delivered": "Заказ доставлен",
    "failed": "Не удалось доставить заказ",
    "partial": "Заказ принят частично",
    "retry": "Назначена повторная доставка",
    "cancelled": "Заказ отменён",
    "fulfilled": "Выполнен",
    "in_progress": "Заказ в работе",
    "exception": "Заказ требует уточнения",
}
EVENT_STAGES = {
    "accept": "accepted",
    "confirm": "confirmed",
    "picking_start": "picking",
    "picking_discrepancy": "exception",
    "picking_reopen": "picking",
    "picking_ready": "ready",
    "picking_submit": "ready",
    "picking_quality": "ready",
    "delivery_collect": "collected",
    "delivery_depart": "in_transit",
    "delivery_deliver": "delivered",
    "delivery_fail": "failed",
    "delivery_partial": "partial",
    "delivery_retry": "retry",
    "order_cancel_local": "cancelled",
    "order_cancel_external": "cancelled",
}
PAYMENT_LABELS = {
    "cash_on_delivery": "Оплата при получении",
    "gopay": "Онлайн-оплата GoPay",
    "bonuses": "Оплата бонусами",
}
PAYMENT_STATUS_LABELS = {
    "unpaid": "Ожидает оплаты",
    "paid": "Оплачен",
    "test_paid": "Тестовая оплата подтверждена",
    "refunded": "Возврат выполнен",
}
DELIVERY_STAGES = {"collected", "in_transit", "delivered", "failed", "partial"}


def delivery_window(pricing):
    window = pricing.get("delivery_window")
    if not isinstance(window, dict):
        return None
    name = window.get("name")
    if not all(isinstance(window.get(field), str) for field in ("name", "starts_at", "ends_at")):
        return None
    try:
        start, end = parse_datetime(window["starts_at"]), parse_datetime(window["ends_at"])
    except ValueError:
        return None
    if not start or not end or not is_aware(start) or not is_aware(end) or start >= end:
        return None
    return {"name": name, "starts_at": start, "ends_at": end}


def attempt_window(pricing, delivery):
    if delivery is None or delivery.attempt == 1:
        return delivery_window(pricing)
    if not delivery.retry_starts_at or not delivery.retry_ends_at:
        return None
    return {
        "name": "Повторная доставка",
        "name_ky": "Кайра жеткирүү",
        "starts_at": delivery.retry_starts_at,
        "ends_at": delivery.retry_ends_at,
    }


def current_stage(status, delivery_status, last_event_stage):
    if status == "cancelled":
        return "cancelled"
    if delivery_status in DELIVERY_STAGES:
        return delivery_status
    if status == "fulfilled":
        return "fulfilled"
    if last_event_stage:
        return last_event_stage
    return status if status in STAGE_LABELS else "accepted"


def view(order, delivery, history):
    labels = STAGE_LABELS if order.site_id is None else STAGE_LABELS | {"collected": "Заказ передан экспедитору"}
    events = []
    last_stage = None
    for row in history:
        stage = EVENT_STAGES.get(row["action"])
        if stage == "ready" and row["current"] != "ready":
            stage = "exception" if row["current"] == "discrepancy" else None
        if stage is None:
            continue
        events.append({"event": row["action"], "label": labels[stage], "created_at": row["happened_at"]})
        last_stage = stage
    stage = current_stage(order.status, delivery.status if delivery else None, last_stage)
    return {
        "stage": stage,
        "label": labels[stage],
        "payment_label": PAYMENT_LABELS.get(order.payment_method),
        "payment_status_label": PAYMENT_STATUS_LABELS.get(order.payment_status) if order.site_id else None,
        "delivery_window": attempt_window(order.pricing, delivery),
        "events": events,
    }

from collections import defaultdict

from django.db.models import Q

from .models import Audit, Delivery, DeliveryHandoff
from .operations import RETURN_DECISIONS


COMPLETION = {
    "delivery_deliver": "Доставка завершена",
    "delivery_partial": "Частичная доставка",
    "delivery_fail": "Неудачная доставка",
}


def measurement(stage, actor, at, temperature, *, minutes=None, result=""):
    return {"stage": stage, "actor": actor.get_username() if actor else "", "at": at,
            "temperature": temperature, "minutes": minutes, "result": result}


def history(order_id):
    attempts = defaultdict(list)
    # Initial picking may precede driver assignment. On a retry the same picking
    # task is reset, so the retry audit marks the boundary for subsequent checks.
    picking_attempt = 1 if Delivery.objects.filter(order_id=order_id, attempt=1).exists() else None
    events = (Audit.objects.filter(order_id=order_id)
              .filter(Q(action__in=("delivery_retry", *COMPLETION))
                      | Q(pickingcheck__temperature_c__isnull=False)
                      | Q(return_measurement__isnull=False))
              .select_related("actor", "delivery", "pickingcheck", "return_measurement")
              .order_by("happened_at", "pk"))
    for event in events:
        delivery = event.delivery
        if event.action == "delivery_retry" and delivery:
            picking_attempt = delivery.attempt
        elif check := getattr(event, "pickingcheck", None):
            if check.temperature_c is not None:
                result = {"ready": "Пройден", "discrepancy": "Выявлено расхождение"}.get(event.current, "")
                attempts[picking_attempt].append(measurement(
                    "ОТК при сборке", event.actor, event.happened_at, check.temperature_c, result=result,
                ))
        elif delivery and event.action in COMPLETION and delivery.completion_temperature_c is not None:
            attempts[delivery.attempt].append(measurement(
                COMPLETION[event.action], event.actor, event.happened_at, delivery.completion_temperature_c,
            ))
        elif delivery and (record := getattr(event, "return_measurement", None)):
            receipt = event.action == "warehouse_receive"
            attempts[delivery.attempt].append(measurement(
                "Приёмка возврата" if receipt else "ОТК возврата", event.actor, event.happened_at,
                record.temperature_c, minutes=record.minutes_outside_storage,
                result=RETURN_DECISIONS.get(event.current, "") if not receipt else "",
            ))

    handoffs = (DeliveryHandoff.objects.filter(delivery__order_id=order_id)
                .filter(Q(collector_temperature_c__isnull=False) | Q(warehouse_temperature_c__isnull=False))
                .select_related("delivery", "collector", "warehouse_user").order_by("delivery_version", "pk"))
    for handoff in handoffs:
        attempt = handoff.delivery.attempt
        if handoff.collector_temperature_c is not None:
            attempts[attempt].append(measurement(
                "Получение со склада", handoff.collector, handoff.received_at, handoff.collector_temperature_c,
            ))
        if handoff.warehouse_temperature_c is not None and handoff.warehouse_at:
            attempts[attempt].append(measurement(
                "Подтверждение склада", handoff.warehouse_user, handoff.warehouse_at, handoff.warehouse_temperature_c,
                result="Передано" if handoff.status == "confirmed" else "Расхождение",
            ))
    return [{"attempt": attempt, "events": sorted(attempts[attempt], key=lambda row: row["at"])}
            for attempt in sorted(attempts, key=lambda number: number or 0)]

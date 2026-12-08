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
    return history_for_orders({order_id}).get(order_id, [])


def history_for_orders(order_ids):
    attempts = defaultdict(lambda: defaultdict(list))
    # Initial picking may precede driver assignment. On a retry the same picking
    # task is reset, so the retry audit marks the boundary for subsequent checks.
    picking_attempts = dict.fromkeys(Delivery.objects.filter(order_id__in=order_ids, attempt=1)
                                    .values_list("order_id", flat=True), 1)
    events = (Audit.objects.filter(order_id__in=order_ids)
              .filter(Q(action__in=("delivery_retry", *COMPLETION))
                      | Q(pickingcheck__temperature_c__isnull=False)
                      | Q(return_measurement__isnull=False))
              .select_related("actor", "delivery", "pickingcheck", "return_measurement")
              .order_by("happened_at", "pk"))
    for event in events:
        delivery = event.delivery
        if event.action == "delivery_retry" and delivery:
            picking_attempts[event.order_id] = delivery.attempt
        elif check := getattr(event, "pickingcheck", None):
            if check.temperature_c is not None:
                result = {"ready": "Пройден", "discrepancy": "Выявлено расхождение"}.get(event.current, "")
                attempts[event.order_id][picking_attempts.get(event.order_id)].append(measurement(
                    "ОТК при сборке", event.actor, event.happened_at, check.temperature_c, result=result,
                ))
        elif delivery and event.action in COMPLETION and delivery.completion_temperature_c is not None:
            attempts[event.order_id][delivery.attempt].append(measurement(
                COMPLETION[event.action], event.actor, event.happened_at, delivery.completion_temperature_c,
            ))
        elif delivery and (record := getattr(event, "return_measurement", None)):
            receipt = event.action == "warehouse_receive"
            attempts[event.order_id][delivery.attempt].append(measurement(
                "Приёмка возврата" if receipt else "ОТК возврата", event.actor, event.happened_at,
                record.temperature_c, minutes=record.minutes_outside_storage,
                result=RETURN_DECISIONS.get(event.current, "") if not receipt else "",
            ))

    handoffs = (DeliveryHandoff.objects.filter(delivery__order_id__in=order_ids)
                .filter(Q(collector_temperature_c__isnull=False) | Q(warehouse_temperature_c__isnull=False))
                .select_related("delivery", "collector", "warehouse_user").order_by("delivery_version", "pk"))
    for handoff in handoffs:
        attempt = handoff.delivery.attempt
        if handoff.collector_temperature_c is not None:
            attempts[handoff.delivery.order_id][attempt].append(measurement(
                "Получение со склада", handoff.collector, handoff.received_at, handoff.collector_temperature_c,
            ))
        if handoff.warehouse_temperature_c is not None and handoff.warehouse_at:
            attempts[handoff.delivery.order_id][attempt].append(measurement(
                "Подтверждение склада", handoff.warehouse_user, handoff.warehouse_at, handoff.warehouse_temperature_c,
                result="Передано" if handoff.status == "confirmed" else "Расхождение",
            ))
    return {
        order_id: [{"attempt": attempt, "events": sorted(groups[attempt], key=lambda row: row["at"])}
                   for attempt in sorted(groups, key=lambda number: number or 0)]
        for order_id, groups in attempts.items()
    }

import json
from collections import Counter, defaultdict
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from commerce.gopay import PAYMENT_ID, STATUSES
from commerce.models import GoPayPayment


MAX_FILE_BYTES = 1024 * 1024
MAX_ORDERS = 500
COMPARISON_FIELDS = ("provider_id", "amount_minor", "status")
ACCOUNTING_STATUSES = {status.lower() for status in STATUSES}


def load_sample(path):
    try:
        with Path(path).open("rb") as document:
            raw = document.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise CommandError("Учебная выгрузка превышает 1 МиБ.")
        return json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        raise CommandError("Не удалось прочитать учебную выгрузку в формате JSON UTF-8.") from error


def order_ref(value, field):
    try:
        return UUID(value)
    except (TypeError, ValueError, AttributeError) as error:
        raise CommandError(f"Поле {field} должно содержать UUID заказа.") from error


def accounting_row(data, index, scope):
    field = f"payments[{index}]"
    if not isinstance(data, dict):
        raise CommandError(f"Ожидалась запись в {field}.")
    ref = order_ref(data.get("order_ref"), f"{field}.order_ref")
    if ref not in scope:
        raise CommandError(f"Заказ в {field} находится вне списка order_refs.")
    provider_id = data.get("provider_id")
    if not isinstance(provider_id, str) or not PAYMENT_ID.fullmatch(provider_id):
        raise CommandError(f"Некорректный идентификатор GoPay в {field}.provider_id.")
    amount = data.get("amount_minor")
    if type(amount) is not int or not 0 < amount <= 2**63 - 1:
        raise CommandError(f"Поле {field}.amount_minor должно содержать положительную сумму в тыйынах.")
    status = data.get("status")
    if not isinstance(status, str) or status not in ACCOUNTING_STATUSES:
        raise CommandError(f"Неизвестный статус GoPay в {field}.status.")
    return ref, {"provider_id": provider_id, "amount_minor": amount, "status": status}


def read_scope(data):
    if not isinstance(data, dict) or data.get("currency") != "KGS":
        raise CommandError("Выгрузка должна содержать currency со значением KGS.")
    raw_as_of = data.get("as_of")
    try:
        as_of = parse_datetime(raw_as_of) if isinstance(raw_as_of, str) else None
    except (ValueError, OverflowError):
        as_of = None
    if as_of is None or timezone.is_naive(as_of):
        raise CommandError("Поле as_of должно содержать дату и время с часовым поясом.")
    raw_refs = data.get("order_refs")
    if not isinstance(raw_refs, list) or not 1 <= len(raw_refs) <= MAX_ORDERS:
        raise CommandError(f"Поле order_refs должно содержать от 1 до {MAX_ORDERS} UUID заказов.")
    refs = [order_ref(value, "order_refs") for value in raw_refs]
    scope = set(refs)
    if len(scope) != len(refs):
        raise CommandError("Список order_refs содержит повторяющиеся заказы.")
    records = data.get("payments")
    if not isinstance(records, list):
        raise CommandError("Поле payments должно содержать список записей.")
    accounting = defaultdict(list)
    for index, record in enumerate(records):
        ref, row = accounting_row(record, index, scope)
        accounting[ref].append(row)
    return as_of, refs, accounting


def compare(backend, accounting, provider_counts):
    if len(accounting) > 1 or any(provider_counts[row["provider_id"]] > 1 for row in accounting):
        return "ambiguous", []
    if backend is None:
        return ("missing_backend" if accounting else "missing_both"), []
    if not accounting:
        return "missing_accounting", []
    differences = [field for field in COMPARISON_FIELDS if backend[field] != accounting[0][field]]
    return ("mismatch" if differences else "matched"), differences


class Command(BaseCommand):
    help = "Сравнивает тестовые платежи GoPay с учебной выгрузкой учёта в KGS без изменения БД."

    def add_arguments(self, parser):
        parser.add_argument("sample", help="Путь к учебной выгрузке JSON")

    def handle(self, *args, **options):
        as_of, refs, accounting = read_scope(load_sample(options["sample"]))
        payments = GoPayPayment.objects.filter(order_id__in=refs).values("order_id", *COMPARISON_FIELDS)
        backend = {row["order_id"]: {field: row[field] for field in COMPARISON_FIELDS} for row in payments}
        provider_counts = Counter(row["provider_id"] for records in accounting.values() for row in records)
        items = []
        for ref in refs:
            local = backend.get(ref)
            external = accounting.get(ref, [])
            result, differences = compare(local, external, provider_counts)
            items.append({"order_ref": str(ref), "backend": local, "accounting": external,
                          "result": result, "differences": differences})
        self.stdout.write(json.dumps({"mode": "training", "currency": "KGS", "as_of": as_of.isoformat(),
                                      "checked_at": timezone.now().isoformat(),
                                      "counts": Counter(row["result"] for row in items), "items": items}, indent=2))

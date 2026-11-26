import json
from collections import Counter, defaultdict
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from commerce.gopay import PAYMENT_ID, STATUSES
from commerce.models import DemoRefundReceipt, GoPayPayment
from commerce.partner_finance import DOCUMENT_KINDS, DOCUMENT_STATES, latest_document_revisions


MAX_FILE_BYTES = 1024 * 1024
MAX_ORDERS = 500
COMPARISON_FIELDS = ("provider_id", "amount_minor", "status")
ACCOUNTING_STATUSES = {status.lower() for status in STATUSES}
REFUND_FIELDS = ("order_ref", "amount_minor", "status")
DOCUMENT_FIELDS = ("order_ref", "version", "kind", "number", "status")


def load_sample(path):
    try:
        with Path(path).open("rb") as document:
            raw = document.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise CommandError("Учебная выгрузка превышает 1 МиБ.")
        return json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        raise CommandError("Не удалось прочитать учебную выгрузку в формате JSON UTF-8.") from error


def read_uuid(value, field):
    try:
        return UUID(value)
    except (TypeError, ValueError, AttributeError) as error:
        raise CommandError(f"Поле {field} должно содержать UUID.") from error


def scoped_order(data, field, scope):
    if not isinstance(data, dict):
        raise CommandError(f"Ожидалась запись в {field}.")
    ref = read_uuid(data.get("order_ref"), f"{field}.order_ref")
    if ref not in scope:
        raise CommandError(f"Заказ в {field} находится вне списка order_refs.")
    return ref


def positive_integer(data, key, field):
    value = data.get(key)
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise CommandError(f"Поле {field}.{key} должно содержать положительное целое число.")
    return value


def choice(data, key, field, allowed):
    value = data.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise CommandError(f"Неизвестное значение в {field}.{key}.")
    return value


def identifier_text(data, key, field):
    value = data.get(key)
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100:
        raise CommandError(f"Некорректное значение в {field}.{key}.")
    return value.strip()


def accounting_row(data, index, scope):
    field = f"payments[{index}]"
    ref = scoped_order(data, field, scope)
    provider_id = data.get("provider_id")
    if not isinstance(provider_id, str) or not PAYMENT_ID.fullmatch(provider_id):
        raise CommandError(f"Некорректный идентификатор GoPay в {field}.provider_id.")
    return ref, {"provider_id": provider_id, "amount_minor": positive_integer(data, "amount_minor", field),
                 "status": choice(data, "status", field, ACCOUNTING_STATUSES)}


def accounting_refund(data, field, scope):
    ref = scoped_order(data, field, scope)
    return {"order_ref": str(ref), "case_id": str(read_uuid(data.get("case_id"), f"{field}.case_id")),
            "amount_minor": positive_integer(data, "amount_minor", field),
            "status": choice(data, "status", field, ("awaiting_confirmation", "succeeded"))}


def accounting_document(data, field, scope):
    ref = scoped_order(data, field, scope)
    return {"order_ref": str(ref), "site_id": str(read_uuid(data.get("site_id"), f"{field}.site_id")),
            "external_id": identifier_text(data, "external_id", field),
            "version": positive_integer(data, "version", field),
            "kind": choice(data, "kind", field, DOCUMENT_KINDS), "number": identifier_text(data, "number", field),
            "status": choice(data, "status", field, DOCUMENT_STATES)}


def backend_refunds(refs):
    receipts = DemoRefundReceipt.objects.filter(case__payment__order_id__in=refs).values_list(
        "case__payment__order_id", "case_id", "pk", "amount_minor", "case__execution_status",
    )
    return [{"order_ref": str(order), "case_id": str(case), "receipt_id": str(receipt),
             "amount_minor": amount, "status": status} for order, case, receipt, amount, status in receipts]


def backend_documents(refs):
    revisions = latest_document_revisions().filter(document__order_id__in=refs).values_list(
        "document__order_id", "document__site_id", "document__external_id", "version", "kind", "number", "status",
    )
    return [{"order_ref": str(order), "site_id": str(site), "external_id": external,
             "version": version, "kind": kind, "number": number, "status": status}
            for order, site, external, version, kind, number, status in revisions]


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
    refs = [read_uuid(value, "order_refs") for value in raw_refs]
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


def compare(backend, accounting, fields, *, ambiguous=False):
    if len(accounting) > 1 or ambiguous:
        return "ambiguous", []
    if backend is None:
        return ("missing_backend" if accounting else "missing_both"), []
    if not accounting:
        return "missing_accounting", []
    differences = [field for field in fields if backend[field] != accounting[0][field]]
    return ("mismatch" if differences else "matched"), differences


def reconcile_section(data, name, refs, *, parse, load, keys, fields):
    if not isinstance(data, list):
        raise CommandError(f"Поле {name} должно содержать список записей.")
    scope = set(refs)
    accounting = defaultdict(list)
    for index, record in enumerate(data):
        row = parse(record, f"{name}[{index}]", scope)
        accounting[tuple(row[key] for key in keys)].append(row)
    backend = {tuple(row[key] for key in keys): row for row in load(refs)}
    items = []
    for identity in sorted(backend.keys() | accounting.keys()):
        local = backend.get(identity)
        external = accounting.get(identity, [])
        result, differences = compare(local, external, fields)
        items.append(dict(zip(keys, identity)) | {"backend": local, "accounting": external,
                                                "result": result, "differences": differences})
    return items


class Command(BaseCommand):
    help = "Сверяет тестовые платежи GoPay, возвраты и документы с учебной выгрузкой без изменения БД."

    def add_arguments(self, parser):
        parser.add_argument("sample", help="Путь к учебной выгрузке JSON")

    def handle(self, *args, **options):
        sample = load_sample(options["sample"])
        as_of, refs, accounting = read_scope(sample)
        payments = GoPayPayment.objects.filter(order_id__in=refs).values("order_id", *COMPARISON_FIELDS)
        backend = {row["order_id"]: {field: row[field] for field in COMPARISON_FIELDS} for row in payments}
        provider_counts = Counter(row["provider_id"] for records in accounting.values() for row in records)
        items = []
        for ref in refs:
            local = backend.get(ref)
            external = accounting.get(ref, [])
            repeated_provider = any(provider_counts[row["provider_id"]] > 1 for row in external)
            result, differences = compare(local, external, COMPARISON_FIELDS, ambiguous=repeated_provider)
            items.append({"order_ref": str(ref), "backend": local, "accounting": external,
                          "result": result, "differences": differences})
        report = {"mode": "training", "currency": "KGS", "as_of": as_of.isoformat(),
                  "checked_at": timezone.now().isoformat(),
                  "counts": Counter(row["result"] for row in items), "items": items}
        if "refunds" in sample:
            report["refunds"] = reconcile_section(sample["refunds"], "refunds", refs, parse=accounting_refund,
                                                  load=backend_refunds, keys=("case_id",), fields=REFUND_FIELDS)
        if "documents" in sample:
            report["documents"] = reconcile_section(sample["documents"], "documents", refs, parse=accounting_document,
                                                    load=backend_documents, keys=("site_id", "external_id"),
                                                    fields=DOCUMENT_FIELDS)
        self.stdout.write(json.dumps(report, indent=2))

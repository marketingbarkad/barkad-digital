import json
from collections import Counter, defaultdict
from datetime import timezone as datetime_timezone
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db.models import OuterRef, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from commerce.contracts import Problem
from commerce.gopay import PAYMENT_ID, STATUSES
from commerce.models import AccountSnapshot, DemoRefundReceipt, GoPayPayment
from commerce.partner_finance import (
    BALANCE_FIELDS, DOCUMENT_KINDS, DOCUMENT_STATES, balance_amounts, latest_document_revisions,
)


MAX_FILE_BYTES = 1024 * 1024
MAX_SCOPE_SIZE = 500
COMPARISON_FIELDS = ("provider_id", "amount_minor", "status")
ACCOUNTING_STATUSES = {status.lower() for status in STATUSES}
REFUND_FIELDS = ("order_ref", "amount_minor", "status")
DOCUMENT_FIELDS = ("order_ref", "version", "kind", "number", "status")
SNAPSHOT_FIELDS = ("version", "as_of", *BALANCE_FIELDS)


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


def date_with_timezone(value, field, *, utc=False):
    try:
        parsed = parse_datetime(value) if isinstance(value, str) else None
        if parsed is not None and timezone.is_aware(parsed):
            return (parsed.astimezone(datetime_timezone.utc) if utc else parsed).isoformat()
    except (ValueError, OverflowError):
        pass
    raise CommandError(f"Поле {field} должно содержать дату и время с часовым поясом.")


def refs_in_scope(data, field):
    raw_refs = data.get(field)
    if not isinstance(raw_refs, list) or not 1 <= len(raw_refs) <= MAX_SCOPE_SIZE:
        raise CommandError(f"Поле {field} должно содержать от 1 до {MAX_SCOPE_SIZE} UUID.")
    refs = [read_uuid(value, field) for value in raw_refs]
    if len(set(refs)) != len(refs):
        raise CommandError(f"Список {field} содержит повторяющиеся UUID.")
    return refs


def accounting_balance(data, field, scope):
    if not isinstance(data, dict):
        raise CommandError(f"Ожидалась запись в {field}.")
    site = read_uuid(data.get("site_id"), f"{field}.site_id")
    if site not in scope:
        raise CommandError(f"Торговая точка в {field} находится вне списка site_refs.")
    version = positive_integer(data, "version", field)
    as_of = date_with_timezone(data.get("as_of"), f"{field}.as_of", utc=True)
    try:
        amounts = balance_amounts(data)
    except Problem as error:
        key = next(iter(error.details.get("field_errors", {})), "amounts")
        raise CommandError(f"Некорректное значение в {field}.{key}.") from error
    return {"site_id": str(site), "version": version, "as_of": as_of, **amounts}


def backend_balances(refs):
    latest = AccountSnapshot.objects.filter(site_id=OuterRef("site_id")).order_by("-version")
    rows = AccountSnapshot.objects.filter(site_id__in=refs, pk=Subquery(latest.values("pk")[:1]))
    return [{"site_id": str(site), "version": version, "as_of": as_of.astimezone(datetime_timezone.utc).isoformat(),
             **{field: amounts.get(field) for field in BALANCE_FIELDS}}
            for site, version, as_of, amounts in rows.values_list("site_id", "version", "as_of", "amounts")]


def read_payments(data, refs):
    scope = set(refs)
    records = data.get("payments")
    if not isinstance(records, list):
        raise CommandError("Поле payments должно содержать список записей.")
    accounting = defaultdict(list)
    for index, record in enumerate(records):
        ref, row = accounting_row(record, index, scope)
        accounting[ref].append(row)
    return accounting


def compare(backend, accounting, fields, *, ambiguous=False):
    if len(accounting) > 1 or ambiguous:
        return "ambiguous", []
    if backend is None:
        return ("missing_backend" if accounting else "missing_both"), []
    if not accounting:
        return "missing_accounting", []
    differences = [field for field in fields if backend[field] != accounting[0][field]]
    return ("mismatch" if differences else "matched"), differences


def reconcile_section(data, name, refs, *, parse, load, keys, fields, expected=()):
    if not isinstance(data, list):
        raise CommandError(f"Поле {name} должно содержать список записей.")
    scope = set(refs)
    accounting = defaultdict(list)
    for index, record in enumerate(data):
        row = parse(record, f"{name}[{index}]", scope)
        accounting[tuple(row[key] for key in keys)].append(row)
    backend = {tuple(row[key] for key in keys): row for row in load(refs)}
    items = []
    for identity in sorted(backend.keys() | accounting.keys() | set(expected)):
        local = backend.get(identity)
        external = accounting.get(identity, [])
        result, differences = compare(local, external, fields)
        items.append(dict(zip(keys, identity)) | {"backend": local, "accounting": external,
                                                "result": result, "differences": differences})
    return items


class Command(BaseCommand):
    help = "Сверяет платежи, возвраты, документы и взаиморасчёты с учебной выгрузкой без изменения БД."

    def add_arguments(self, parser):
        parser.add_argument("sample", help="Путь к учебной выгрузке JSON")

    def handle(self, *args, **options):
        sample = load_sample(options["sample"])
        if not isinstance(sample, dict) or sample.get("currency") != "KGS":
            raise CommandError("Выгрузка должна содержать currency со значением KGS.")
        as_of = date_with_timezone(sample.get("as_of"), "as_of")
        has_balances = "site_refs" in sample or "balances" in sample
        has_orders = any(key in sample for key in ("order_refs", "payments", "refunds", "documents"))
        if has_orders or not has_balances:
            refs = refs_in_scope(sample, "order_refs")
            accounting = read_payments(sample, refs)
        else:
            refs, accounting = [], {}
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
        report = {"mode": "training", "currency": "KGS", "as_of": as_of,
                  "checked_at": timezone.now().isoformat(),
                  "counts": Counter(row["result"] for row in items), "items": items}
        if "refunds" in sample:
            report["refunds"] = reconcile_section(sample["refunds"], "refunds", refs, parse=accounting_refund,
                                                  load=backend_refunds, keys=("case_id",), fields=REFUND_FIELDS)
        if "documents" in sample:
            report["documents"] = reconcile_section(sample["documents"], "documents", refs, parse=accounting_document,
                                                    load=backend_documents, keys=("site_id", "external_id"),
                                                    fields=DOCUMENT_FIELDS)
        if has_balances:
            sites = refs_in_scope(sample, "site_refs")
            report["balances"] = reconcile_section(sample.get("balances"), "balances", sites,
                                                   parse=accounting_balance, load=backend_balances,
                                                   keys=("site_id",), fields=SNAPSHOT_FIELDS,
                                                   expected=((str(site),) for site in sites))
        self.stdout.write(json.dumps(report, indent=2))

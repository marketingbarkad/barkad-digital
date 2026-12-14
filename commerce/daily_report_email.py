from collections import Counter
from datetime import date, datetime, timedelta
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.validators import URLValidator, validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from . import reporting
from .contracts import Problem, bad_input
from .models import ReportPreset


def report_public_origin():
    origin = settings.BARKAD_REPORT_PUBLIC_ORIGIN
    try:
        URLValidator(schemes=["https"])(origin)
        parts = urlsplit(origin)
    except (ValidationError, ValueError):
        return ""
    if parts.username is not None or parts.path not in {"", "/"} or "?" in origin or "#" in origin:
        return ""
    return f"{parts.scheme}://{parts.netloc}"


@transaction.atomic
def set_recipient(user, preset_id, enabled, send_time=None, file_format=None, language=None, delivery_mode=None):
    row = reporting.scheduled_preset(user, preset_id, lock=True)
    if enabled not in {"0", "1"}:
        raise bad_input("enabled")
    address = user.email if enabled == "1" else ""
    if enabled == "1":
        try:
            validate_email(address)
        except ValidationError:
            raise Problem("missing_report_email", "Укажите действующий email в учётной записи.") from None
        if send_time is not None:
            try:
                row.daily_email_send_time = datetime.strptime(send_time, "%H:%M").time()
            except ValueError:
                raise bad_input("send_time") from None
        if file_format is not None:
            if file_format not in ReportPreset.FileFormat.values:
                raise bad_input("file_format")
            row.daily_email_format = file_format
        if language is not None:
            if language not in ReportPreset.ReportLanguage.values:
                raise bad_input("language")
            row.report_language = language
        if delivery_mode is not None:
            if delivery_mode not in ReportPreset.DeliveryMode.values:
                raise bad_input("delivery_mode")
            row.daily_email_mode = delivery_mode
        if row.daily_email_mode == ReportPreset.DeliveryMode.LINK and not report_public_origin():
            raise Problem("missing_report_origin", "Для отправки ссылки настройте адрес HTTPS для Back Office.")
    row.daily_email_to = address
    row.save(update_fields=("daily_email_to", "daily_email_send_time", "daily_email_format", "report_language",
                            "daily_email_mode"))


@transaction.atomic
def claim_message(preset_id, now):
    today = now.date()
    row = ReportPreset.objects.select_for_update().filter(pk=preset_id, daily_from__lt=today).first()
    period = reporting.closed_report_period(row, today) if row else None
    if period is None or not row.daily_email_to:
        return None
    start, end = period
    send_date = date.fromisoformat(end) + timedelta(days=1)
    if now < datetime.combine(send_date, row.daily_email_send_time, tzinfo=reporting.BISHKEK):
        return None
    if (row.daily_result.get("date") != end or row.daily_result.get("period_start", end) != start
            or row.daily_email_delivery.get("date", "") >= end):
        return None
    user = row.user
    if not reporting.can_run_scheduled_report(row) or user.email != row.daily_email_to:
        return None
    send_link = row.daily_email_mode == ReportPreset.DeliveryMode.LINK
    if send_link:
        origin = report_public_origin()
        if not origin:
            return None
        path = reverse(f"report_daily_{row.daily_email_format}", args=[row.pk])
        download_url = f"{origin}{path}?{urlencode({'date': end})}"
    period_label = end if start == end else f"{start} — {end}"
    assortment = "assortment_rows" in row.daily_result
    delivery = "delivery_totals" in row.daily_result
    marketing = "marketing_totals" in row.daily_result
    company_kpi = "company_kpi" in row.daily_result
    warehouse = "warehouse_summary" in row.daily_result
    if row.report_language == ReportPreset.ReportLanguage.KYRGYZ:
        subject = f"Barkad Digital — буйрутмалар боюнча отчёт ({period_label})"
        body = "Буйрутмалар боюнча отчёт тиркемеде."
        if assortment:
            subject = f"Barkad Digital — товарлар боюнча отчёт ({period_label})"
            body = "Товарлар боюнча отчёт тиркемеде."
        elif delivery:
            subject = f"Barkad Digital — жеткирүүнүн натыйжалуулугу ({period_label})"
            body = "Жеткирүү боюнча отчёт тиркемеде."
        elif warehouse:
            subject = f"Barkad Digital — кампа боюнча отчёт ({period_label})"
            body = "Кампа боюнча отчёт тиркемеде."
        elif marketing:
            subject = f"Barkad Digital — маркетингдин жыйынтыктары ({period_label})"
            body = "Маркетинг боюнча отчёт тиркемеде."
        elif company_kpi:
            subject = f"Barkad Digital — компаниянын операциялык KPI көрсөткүчтөрү ({period_label})"
            body = "Буйрутмалар боюнча KPI отчёту тиркемеде."
    else:
        subject = f"Barkad Digital — сводка заказов за {period_label}"
        body = "Сводка заказов во вложении."
        if assortment:
            subject = f"Barkad Digital — сводка по товарам за {period_label}"
            body = "Сводка по товарам во вложении."
        elif delivery:
            subject = f"Barkad Digital — эффективность доставки за {period_label}"
            body = "Сводка по доставке во вложении."
        elif warehouse:
            subject = f"Barkad Digital — сводка склада за {period_label}"
            body = "Сводка склада во вложении."
        elif marketing:
            subject = f"Barkad Digital — результаты маркетинга за {period_label}"
            body = "Сводка по маркетингу во вложении."
        elif company_kpi:
            subject = f"Barkad Digital — операционные KPI компании за {period_label}"
            body = "Сводка показателей по заказам во вложении."
    if send_link:
        instruction = ("Отчётту жүктөө үчүн Back Office кызматына кириңиз."
                       if row.report_language == ReportPreset.ReportLanguage.KYRGYZ
                       else "Войдите в Back Office, чтобы скачать сводку.")
        body = f"{instruction}\n{download_url}"
    message = EmailMessage(subject=subject, body=body, to=[row.daily_email_to])
    if not send_link:
        message.attach(*reporting.daily_report_file(row, row.daily_email_format))
    row.daily_email_delivery = {"date": end, "status": "attempted"}
    row.save(update_fields=("daily_email_delivery",))
    return message, end


def deliver():
    counts = Counter({"sent": 0, "unconfirmed": 0})
    if not settings.BARKAD_REPORT_EMAIL_ENABLED:
        return counts
    now = timezone.localtime(timezone=reporting.BISHKEK)
    ready = ReportPreset.objects.filter(daily_from__lt=now.date()).exclude(daily_email_to="")
    for preset_id in list(ready.values_list("pk", flat=True)):
        claimed = claim_message(preset_id, now)
        if claimed is None:
            continue
        message, day_text = claimed
        try:
            status = "sent" if message.send() == 1 else "unconfirmed"
        except (OSError, ValueError):
            status = "unconfirmed"
        ReportPreset.objects.filter(pk=preset_id, daily_email_delivery__date=day_text).update(
            daily_email_delivery={"date": day_text, "status": status},
        )
        counts[status] += 1
    return counts

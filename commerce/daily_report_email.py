from collections import Counter
from datetime import date, datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from . import reporting
from .access import staff_role
from .contracts import Problem, bad_input
from .fulfillment import require_role
from .models import ReportPreset


@transaction.atomic
def set_recipient(user, preset_id, enabled, send_time=None, file_format=None, language=None):
    require_role(user, "director")
    row = reporting.report_preset(reporting.saved_reports(user).select_for_update(), preset_id)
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
    row.daily_email_to = address
    row.save(update_fields=("daily_email_to", "daily_email_send_time", "daily_email_format", "report_language"))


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
    if not user.is_active or staff_role(user) != "director" or user.email != row.daily_email_to:
        return None
    filename, content, mime = reporting.daily_report_file(row, row.daily_email_format)
    period_label = end if start == end else f"{start} — {end}"
    if row.report_language == ReportPreset.ReportLanguage.KYRGYZ:
        subject = f"Barkad Digital — буйрутмалар боюнча отчёт ({period_label})"
        body = "Буйрутмалар боюнча отчёт тиркемеде."
    else:
        subject = f"Barkad Digital — сводка заказов за {period_label}"
        body = "Сводка заказов во вложении."
    message = EmailMessage(subject=subject, body=body, to=[row.daily_email_to])
    message.attach(filename, content, mime)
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

import re

from django.core.exceptions import SuspiciousOperation
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from .freedompay import CURRENCY, _amount_matches, _amount_text, configured_test_merchant
from .models import FreedomPayTestPayment
from .provider_http import ProviderUnavailable


def acknowledgement():
    return HttpResponse("<response><pg_status>ok</pg_status></response>", content_type="application/xml")


@csrf_exempt
@never_cache
@require_POST
@sensitive_post_parameters()
@sensitive_variables()
def test_result(request):
    merchant = configured_test_merchant()
    if merchant is None:
        return HttpResponse(status=503)
    if request.content_type != "application/x-www-form-urlencoded":
        return HttpResponse(status=415)
    try:
        parameters = [*request.GET.lists(), *request.POST.lists()]
    except SuspiciousOperation:
        return HttpResponse(status=400)
    fields = {}
    for key, values in parameters:
        if key in fields or len(values) != 1:
            return HttpResponse(status=400)
        fields[key] = values[0]
    if not merchant.verifies_result(request.path.rsplit("/", 1)[-1], fields):
        return HttpResponse(status=403)
    payment_id = fields.get("pg_payment_id", "")
    result = fields.get("pg_result")
    if result not in {"0", "1"} or not re.fullmatch(r"[1-9][0-9]{0,19}", payment_id):
        return HttpResponse(status=400)
    payment = FreedomPayTestPayment.objects.filter(provider_id=payment_id).first()
    if payment is None:
        return HttpResponse(status=404)
    if (fields.get("pg_order_id") != payment.order_ref or fields.get("pg_currency") != CURRENCY or
            not _amount_matches(fields.get("pg_amount", ""), _amount_text(payment.amount_minor))):
        return HttpResponse(status=409)
    expected = "success" if result == "1" else "error"
    if (payment.status, payment.source) == (expected, "callback"):
        return acknowledgement()
    try:
        state = merchant.status(payment_id, payment.amount_minor, require_test_mode=True)
    except (ProviderUnavailable, ValueError):
        return HttpResponse(status=503)
    if state != expected:
        return HttpResponse(status=503)
    updated = FreedomPayTestPayment.objects.filter(pk=payment.pk, updated_at=payment.updated_at).update(
        status=state, source="callback", updated_at=timezone.now(),
    )
    if not updated and not FreedomPayTestPayment.objects.filter(pk=payment.pk, status=state).exists():
        return HttpResponse(status=503)
    return acknowledgement()

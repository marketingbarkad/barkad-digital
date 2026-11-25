from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required, permission_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods

from . import nikita as nikita_service, nikita_config
from .contracts import Problem, bad_input
from .models import NikitaSettingsChange


PERMISSION = "commerce.manage_nikita"


@never_cache
@login_required
@permission_required(PERMISSION, raise_exception=True)
@require_GET
def index(request, sms=False):
    return render(request, "commerce/integration_settings.html", {"sms": sms})


@never_cache
@login_required
@permission_required(PERMISSION, raise_exception=True)
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("login", "password")
@sensitive_variables("data")
def nikita(request):
    error, status = "", 200
    if request.method == "POST":
        try:
            if request.POST.get("action") == "verify":
                phone = request.POST.get("phone") or None
                results = list(nikita_service.verify(nikita_config.saved_config(nikita_config.row()), phone))
            else:
                data = request.POST.dict()
                try:
                    data["version"] = int(data.get("version", ""))
                except ValueError:
                    raise bad_input("version") from None
                nikita_config.save(request.user, data)
                results = ["Реквизиты сохранены."]
        except Problem as problem:
            error, status = str(problem), problem.status
        else:
            for result in results:
                messages.success(request, result)
            return redirect("nikita_settings")
    record = nikita_config.row()
    source = nikita_config.environment()
    history = NikitaSettingsChange.objects.select_related("actor").order_by("-version")[:20]
    return render(request, "commerce/nikita_settings.html", {
        "error": error, "version": record.version if record else 1, "sender": record.sender if record else source.sender,
        "enabled": record.enabled if record else False, "saved": bool(record and record.ciphertext),
        "source": "Back Office" if record else "Окружение сервера",
        "environment_enabled": record is None and source.usable,
        "storage_ready": nikita_config.cipher_ready(), "history": history, "demo": settings.BARKAD_DEMO,
    }, status=status)

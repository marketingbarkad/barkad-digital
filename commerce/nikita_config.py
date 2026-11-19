import json
import re
from base64 import urlsafe_b64encode
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.db import transaction
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from .contracts import Problem, bad_input, check_version
from .models import NikitaSettings, NikitaSettingsChange


@dataclass(frozen=True)
class Config:
    login: str = field(repr=False)
    password: str = field(repr=False)
    sender: str
    enabled: bool

    @property
    def usable(self):
        return bool(self.enabled and self.login and self.password and sender_valid(self.sender))


def sender_valid(sender):
    return bool(re.fullmatch(r"(?:[A-Za-z0-9.-]{1,11}|[0-9]{14})", sender))


def environment():
    return Config(settings.BARKAD_NIKITA_LOGIN, settings.BARKAD_NIKITA_PASSWORD,
                  settings.BARKAD_NIKITA_SENDER, settings.BARKAD_NIKITA_ENABLED)


def cipher_ready():
    return bool(settings.SECRET_KEY and settings.SECRET_KEY != settings.DEMO_SECRET_KEY)


def storage_failure():
    return Problem("sms_settings_unavailable", "Хранилище реквизитов недоступно. Проверьте DJANGO_SECRET_KEY.", 503)


@sensitive_variables()
def cipher():
    if not cipher_ready():
        raise storage_failure()
    keys = [
        Fernet(urlsafe_b64encode(salted_hmac("barkad.sms.nikita.credentials.v1", b"", secret=key,
                                             algorithm="sha256").digest()))
        for key in (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
        if key and key != settings.DEMO_SECRET_KEY
    ]
    return MultiFernet(keys)


def row():
    return NikitaSettings.objects.filter(pk=1).first()


@sensitive_variables()
def stored_credentials(ciphertext):
    if not ciphertext:
        return "", ""
    try:
        login, password = json.loads(cipher().decrypt(bytes(ciphertext)))
        if not isinstance(login, str) or not isinstance(password, str):
            raise ValueError
        return login, password
    except (InvalidToken, ValueError, UnicodeError, TypeError):
        raise storage_failure() from None


@sensitive_variables()
def saved_config(record):
    if record is None:
        raise Problem("sms_settings_missing", "Сначала сохраните реквизиты Nikita в Back Office.", 409)
    login, password = stored_credentials(record.ciphertext)
    return Config(login, password, record.sender, record.enabled)


@sensitive_variables()
def for_delivery():
    if settings.BARKAD_SMS_PROVIDER != "nikita":
        return None
    current = row()
    if current is not None and not current.enabled:
        return None
    try:
        config = environment() if current is None else saved_config(current)
    except Problem:
        return None
    return config if config.usable else None


def credential_field(data, name):
    value = data.get(name, "")
    if len(value) > 256 or any(not (ch.isprintable() or ch == " ") for ch in value):
        raise bad_input(name)
    return value


@transaction.atomic
@sensitive_variables()
def save(actor, data):
    record, _ = NikitaSettings.objects.select_for_update().get_or_create(pk=1)
    check_version(record, data)
    sender = data.get("sender", "").strip()
    enabled = data.get("enabled") == "on"
    if (sender or enabled) and not sender_valid(sender):
        raise bad_input("sender")
    supplied_login = credential_field(data, "login")
    supplied_password = credential_field(data, "password")
    changed = bool(supplied_login or supplied_password)
    if changed:
        old_login, old_password = ("", "") if supplied_login and supplied_password else stored_credentials(record.ciphertext)
        new_login = supplied_login or old_login
        new_password = supplied_password or old_password
        if not new_login or not new_password or new_login != new_login.strip():
            raise bad_input("login/password")
        record.ciphertext = cipher().encrypt(json.dumps([new_login, new_password]).encode("utf-8"))
    elif enabled:
        login, password = stored_credentials(record.ciphertext)
        if not login or not password:
            raise bad_input("login/password")
    record.sender, record.enabled = sender, enabled
    record.version += 1
    record.save(update_fields=("sender", "enabled", "ciphertext", "version"))
    NikitaSettingsChange.objects.create(actor=actor, version=record.version, enabled=enabled,
                                       sender=sender, credentials_changed=changed)

import re
import uuid
from decimal import Decimal


class Problem(Exception):
    def __init__(self, code, message, status=400, **details):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details


def bad_input(field):
    return Problem("invalid_input", "Проверьте значение поля.", field_errors={field: "invalid"})


def missing():
    return Problem("not_found", "Объект не найден.", 404)


def forbidden():
    return Problem("forbidden", "Недостаточно прав.", 403)


def text_field(data, field, limit, *, required=True):
    value = data.get(field, "" if not required else None)
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise bad_input(field)
    return value.strip()


def natural(data, field, minimum=1, maximum=2_147_483_647):
    value = data.get(field)
    if type(value) is not int or not minimum <= value <= maximum:
        raise bad_input(field)
    return value


def temperature_celsius(value):
    if value is None:
        return None
    if type(value) not in (str, int, float):
        raise bad_input("temperature_c")
    value = str(value).strip()
    if not value:
        return None
    if not re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{1,2})?", value):
        raise Problem("invalid_input", "Укажите температуру в °C числом с точностью до двух знаков после запятой.",
                      field_errors={"temperature_c": "invalid"})
    return Decimal(value.replace(",", "."))


def som_minor(data, key, *, allow_zero=False):
    value = text_field(data, key, 12).replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise bad_input(key)
    minor = int(Decimal(value) * 100)
    if minor == 0 and not allow_zero:
        raise bad_input(key)
    return minor


def identity(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise missing() from None


def phone_number(data, field="phone"):
    phone = re.sub(r"[ ()-]", "", text_field(data, field, 32))
    if not re.fullmatch(r"\+996[0-9]{9}", phone):
        raise bad_input(field)
    return phone


def check_version(record, data):
    version = natural(data, "version")
    if version != record.version:
        raise Problem("version_conflict", "Обновите карточку и повторите действие.", 409,
                      current_version=record.version)


def operation_key(value):
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value):
        raise bad_input("Idempotency-Key")
    return value

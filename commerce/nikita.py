import secrets
from xml.etree import ElementTree as xml

from django.views.decorators.debug import sensitive_variables

from . import nikita_config, provider_http
from .contracts import Problem, phone_number


INFO_NS = "http://Giper.mobi/schema/Info"
ACCOUNT_VERIFIED = "Аккаунт Nikita активен."
TEST_REQUEST_VERIFIED = "Nikita подтвердил тестовый запрос (статус 11). SMS не отправлено."

ERRORS = {
    "1": "Nikita отклонил формат запроса.",
    "2": "Неверная авторизация Nikita. Проверьте логин и пароль SMSPRO.",
    "3": "Nikita отклонил IP стенда. Проверьте разрешённые адреса в кабинете.",
    "4": "На счёте Nikita недостаточно средств.",
    "5": "Nikita отклонил имя отправителя. Проверьте его регистрацию.",
    "7": "Nikita отклонил формат номера.",
}


@sensitive_variables()
def credentials(root, config):
    xml.SubElement(root, "login").text = config.login
    xml.SubElement(root, "pwd").text = config.password
    return root


@sensitive_variables()
def message_xml(phone, reference, code, config=None):
    config = config or nikita_config.environment()
    root = credentials(xml.Element("message"), config)
    fields = {"id": reference, "sender": config.sender, "text": f"BARKAD. Код входа: {code}"}
    for field, value in fields.items():
        xml.SubElement(root, field).text = value
    xml.SubElement(xml.SubElement(root, "phones"), "phone").text = phone.removeprefix("+")
    return root


@sensitive_variables()
def request_xml(path, root):
    try:
        raw = provider_http.post("smspro.nikita.kg", path,
                                 xml.tostring(root, encoding="utf-8", xml_declaration=True),
                                 {"Content-Type": "application/xml; charset=utf-8", "Accept": "application/xml"})
        return None if b"<!" in raw else xml.fromstring(raw.decode("utf-8-sig"))
    except (provider_http.ProviderUnavailable, OSError, UnicodeError, xml.ParseError):
        return None


def account_status(config=None):
    reply = request_xml("/api/info", credentials(xml.Element("info", xmlns=INFO_NS),
                                                config or nikita_config.environment()))
    ns = "{" + INFO_NS + "}"
    if reply is None or reply.tag != ns + "response":
        return None, None
    return reply.findtext(ns + "status"), reply.findtext(ns + "state")


def message_response(root):
    reply = request_xml("/api/message", root)
    if reply is None:
        return None, ""
    namespace, separator, name = reply.tag.rpartition("}")
    if name != "response":
        return None, ""
    return reply, namespace + separator


def test_message_status(phone, reference, config=None):
    root = message_xml(phone, reference, "000000", config)
    xml.SubElement(root, "test").text = "1"
    reply, namespace = message_response(root)
    if reply is None:
        return None
    status = reply.findtext(namespace + "status")
    if status == "11" and reply.findtext(namespace + "id") != reference:
        return None
    return status


def send_code(phone, reference, code, config=None):
    reply, namespace = message_response(message_xml(phone, reference, code, config))
    return (reply is not None and reply.findtext(namespace + "status") == "0" and
            reply.findtext(namespace + "id") == reference and reply.findtext(namespace + "phones") == "1")


@sensitive_variables()
def verify(config, phone=None):
    if not config.login or not config.password:
        raise Problem("sms_credentials_missing", "Заполните логин и пароль в выбранном источнике настроек Nikita.")
    if phone is not None:
        if not nikita_config.sender_valid(config.sender):
            raise Problem("sms_sender_missing", "Укажите зарегистрированное имя отправителя в Back Office или BARKAD_NIKITA_SENDER.")
        try:
            phone = phone_number({"phone": phone})
        except Problem:
            raise Problem("sms_phone_invalid", "Укажите тестовый номер в формате +996XXXXXXXXX.") from None

    status, state = account_status(config)
    if status != "0":
        raise Problem("sms_account_unverified", ERRORS.get(status, "Не удалось проверить аккаунт Nikita. Проверьте соединение и ответ API."),
                      503 if status is None else 422)
    if state != "0":
        raise Problem("sms_account_inactive", "Nikita не подтвердил, что аккаунт активен.", 422)
    yield ACCOUNT_VERIFIED

    if phone is not None:
        status = test_message_status(phone, secrets.token_hex(6), config)
        if status != "11":
            raise Problem("sms_test_unverified", ERRORS.get(status, "Nikita не подтвердил тестовый запрос статусом 11."),
                          503 if status is None else 422)
        yield TEST_REQUEST_VERIFIED

import re
from xml.etree import ElementTree as xml

from django.conf import settings

from . import provider_http


def enabled():
    return (settings.BARKAD_SMS_PROVIDER == "nikita" and settings.BARKAD_NIKITA_ENABLED
            and bool(settings.BARKAD_NIKITA_LOGIN and settings.BARKAD_NIKITA_PASSWORD)
            and bool(re.fullmatch(r"(?:[A-Za-z0-9.-]{1,11}|[0-9]{14})", settings.BARKAD_NIKITA_SENDER)))


def send_code(phone, reference, code):
    root = xml.Element("message")
    fields = {
        "login": settings.BARKAD_NIKITA_LOGIN, "pwd": settings.BARKAD_NIKITA_PASSWORD,
        "id": reference, "sender": settings.BARKAD_NIKITA_SENDER, "text": f"BARKAD. Код входа: {code}",
    }
    for field, value in fields.items():
        xml.SubElement(root, field).text = value
    xml.SubElement(xml.SubElement(root, "phones"), "phone").text = phone.removeprefix("+")
    try:
        raw = provider_http.post("smspro.nikita.kg", "/api/message",
                                 xml.tostring(root, encoding="utf-8", xml_declaration=True),
                                 {"Content-Type": "application/xml; charset=utf-8", "Accept": "application/xml"})
        if b"<!" in raw:
            return False
        reply = xml.fromstring(raw.decode("utf-8-sig"))
    except (provider_http.ProviderUnavailable, OSError, UnicodeError, xml.ParseError):
        return False
    return (reply.tag == "response" and reply.findtext("status") == "0" and
            reply.findtext("id") == reference and reply.findtext("phones") == "1")

import re
from xml.etree import ElementTree as xml

from django.conf import settings

from . import provider_http


INFO_NS = "http://Giper.mobi/schema/Info"


def valid_sender():
    return bool(re.fullmatch(r"(?:[A-Za-z0-9.-]{1,11}|[0-9]{14})", settings.BARKAD_NIKITA_SENDER))


def enabled():
    return (settings.BARKAD_SMS_PROVIDER == "nikita" and settings.BARKAD_NIKITA_ENABLED
            and bool(settings.BARKAD_NIKITA_LOGIN and settings.BARKAD_NIKITA_PASSWORD)
            and valid_sender())


def credentials(root):
    xml.SubElement(root, "login").text = settings.BARKAD_NIKITA_LOGIN
    xml.SubElement(root, "pwd").text = settings.BARKAD_NIKITA_PASSWORD
    return root


def message_xml(phone, reference, code):
    root = credentials(xml.Element("message"))
    fields = {"id": reference, "sender": settings.BARKAD_NIKITA_SENDER, "text": f"BARKAD. Код входа: {code}"}
    for field, value in fields.items():
        xml.SubElement(root, field).text = value
    xml.SubElement(xml.SubElement(root, "phones"), "phone").text = phone.removeprefix("+")
    return root


def request_xml(path, root):
    try:
        raw = provider_http.post("smspro.nikita.kg", path,
                                 xml.tostring(root, encoding="utf-8", xml_declaration=True),
                                 {"Content-Type": "application/xml; charset=utf-8", "Accept": "application/xml"})
        return None if b"<!" in raw else xml.fromstring(raw.decode("utf-8-sig"))
    except (provider_http.ProviderUnavailable, OSError, UnicodeError, xml.ParseError):
        return None


def account_status():
    reply = request_xml("/api/info", credentials(xml.Element("info", xmlns=INFO_NS)))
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


def test_message_status(phone, reference):
    root = message_xml(phone, reference, "000000")
    xml.SubElement(root, "test").text = "1"
    reply, namespace = message_response(root)
    if reply is None:
        return None
    status = reply.findtext(namespace + "status")
    if status == "11" and reply.findtext(namespace + "id") != reference:
        return None
    return status


def send_code(phone, reference, code):
    reply, namespace = message_response(message_xml(phone, reference, code))
    return (reply is not None and reply.findtext(namespace + "status") == "0" and
            reply.findtext(namespace + "id") == reference and reply.findtext(namespace + "phones") == "1")

import re
import secrets
from dataclasses import dataclass, field
from hashlib import md5
from hmac import compare_digest
from os import environ
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree as xml

from django.views.decorators.debug import sensitive_variables

from . import provider_http
from .provider_http import ProviderUnavailable


API_HOST = "api.freedompay.kg"
CHECKOUT_HOSTS = frozenset({API_HOST, "customer.freedompay.kg"})
CURRENCY = "KGS"
PAYMENT_STATES = frozenset({"new", "waiting", "process", "success", "error"})


@sensitive_variables()
def _signature(script, values, secret):
    signed = ";".join([script, *values, secret])
    return md5(signed.encode("utf-8"), usedforsecurity=False).hexdigest()


def _signed_values(node):
    for child in sorted(node, key=lambda item: item.tag):
        if len(child):
            yield from _signed_values(child)
        else:
            yield child.text or ""


def _https_url(value, hosts=None):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\x7f\\]", value):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and url.hostname and url.username is None and url.password is None
                and url.port in (None, 443) and not url.fragment and (hosts is None or url.hostname in hosts))
    except ValueError:
        return False


def _amount_text(minor):
    if type(minor) is not int or minor <= 0:
        raise ValueError("A positive amount in tyiyn is required")
    som, tyiyn = divmod(minor, 100)
    return f"{som}.{tyiyn:02d}"


def _amount_matches(value, expected):
    match = re.fullmatch(r"([0-9]{1,18})(?:\.([0-9]{1,2}))?", value)
    if match is None:
        return False
    som, tyiyn = match.groups()
    return f"{int(som)}.{(tyiyn or '').ljust(2, '0')}" == expected


@sensitive_variables()
def configured_test_merchant():
    merchant_id = environ.get("BARKAD_FREEDOMPAY_TEST_MERCHANT_ID", "").strip()
    secret = environ.get("BARKAD_FREEDOMPAY_TEST_SECRET", "")
    return TestMerchant(merchant_id, secret) if merchant_id and secret else None


@dataclass(frozen=True)
class TestMerchant:
    merchant_id: str
    secret: str = field(repr=False)

    @sensitive_variables()
    def _post(self, script, fields):
        if not re.fullmatch(r"[0-9]{1,20}", self.merchant_id) or not self.secret:
            raise ValueError("Freedom Pay merchant credentials are required")
        fields = fields | {"pg_merchant_id": self.merchant_id, "pg_salt": secrets.token_hex(16)}
        fields["pg_sig"] = _signature(script, [fields[key] for key in sorted(fields)], self.secret)
        raw = provider_http.post(API_HOST, "/" + script, urlencode(fields).encode("utf-8"), {
            "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/xml",
        })
        try:
            text = raw.decode("utf-8-sig")
            if "<!" in text:
                raise ProviderUnavailable()
            root = xml.fromstring(text)
        except (UnicodeError, xml.ParseError):
            raise ProviderUnavailable() from None
        signature = root.find("pg_sig")
        if (root.tag != "response" or signature is None or len(signature)
                or not re.fullmatch(r"[0-9a-f]{32}", signature.text or "")
                or len({child.tag for child in root}) != len(root)):
            raise ProviderUnavailable()
        root.remove(signature)
        try:
            expected = _signature(script, _signed_values(root), self.secret)
        except RecursionError:
            raise ProviderUnavailable() from None
        if (not compare_digest(signature.text, expected) or not root.findtext("pg_salt")
                or root.findtext("pg_status") != "ok"):
            raise ProviderUnavailable()
        return root

    @sensitive_variables()
    def verifies_result(self, script, fields):
        provided = fields.get("pg_sig", "")
        if not fields.get("pg_salt") or not re.fullmatch(r"[0-9a-f]{32}", provided):
            return False
        values = [fields[key] for key in sorted(fields) if key != "pg_sig"]
        return compare_digest(provided, _signature(script, values, self.secret))

    def start(self, order_id, amount_minor, *, result_url, return_url):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", order_id):
            raise ValueError("A valid Freedom Pay order ID is required")
        if not (_https_url(result_url) and _https_url(return_url)):
            raise ValueError("Freedom Pay URLs must use HTTPS")
        result = self._post("init_payment.php", {
            "pg_order_id": order_id,
            "pg_amount": _amount_text(amount_minor),
            "pg_currency": CURRENCY,
            "pg_description": "Barkad Digital",
            "pg_testing_mode": "1",
            "pg_request_method": "POST",
            "pg_result_url": result_url,
            "pg_success_url": return_url,
            "pg_failure_url": return_url,
            "pg_success_url_method": "GET",
            "pg_failure_url_method": "GET",
        })
        payment_id = result.findtext("pg_payment_id", "")
        checkout_url = result.findtext("pg_redirect_url", "")
        if not re.fullmatch(r"[1-9][0-9]{0,19}", payment_id) or not _https_url(checkout_url, CHECKOUT_HOSTS):
            raise ProviderUnavailable()
        return payment_id, checkout_url

    def status(self, payment_id, amount_minor, *, require_test_mode=False):
        if not re.fullmatch(r"[1-9][0-9]{0,19}", payment_id):
            raise ValueError("A valid Freedom Pay payment ID is required")
        amount = _amount_text(amount_minor)
        result = self._post("get_status3.php", {"pg_payment_id": payment_id})
        state = result.findtext("pg_payment_status")
        captured = result.findtext("pg_captured")
        if (result.findtext("pg_payment_id") != payment_id or result.findtext("pg_currency") != CURRENCY
                or not _amount_matches(result.findtext("pg_amount", ""), amount) or state not in PAYMENT_STATES
                or (state == "success" and captured not in {"0", "1"})):
            raise ProviderUnavailable()
        if require_test_mode and result.findtext("pg_testing_mode") != "1":
            raise ProviderUnavailable()
        if (state == "success" and captured == "1"
                and not _amount_matches(result.findtext("pg_clearing_amount", ""), amount)):
            raise ProviderUnavailable()
        return "authorized" if state == "success" and captured == "0" else state

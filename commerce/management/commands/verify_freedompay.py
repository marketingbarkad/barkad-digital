from os import environ
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.views.decorators.debug import sensitive_variables

from django.utils import timezone

from commerce.freedompay import CURRENCY, TestMerchant
from commerce.models import FreedomPayTestPayment
from commerce.provider_http import ProviderUnavailable


class Command(BaseCommand):
    help = "Start an isolated Freedom Pay test payment or check its amount and status in KGS."

    def add_arguments(self, parser):
        commands = parser.add_subparsers(dest="action", required=True)
        start = commands.add_parser("start")
        start.add_argument("--amount-minor", type=int, required=True, help="Amount in tyiyn.")
        start.add_argument("--result-url", required=True, help="HTTPS result endpoint on the test stand.")
        start.add_argument("--return-url", required=True, help="HTTPS return page on the test stand.")
        status = commands.add_parser("status")
        status.add_argument("--payment-id", required=True)
        status.add_argument("--amount-minor", type=int, required=True, help="Original amount in tyiyn.")

    @sensitive_variables()
    def handle(self, *args, **options):
        merchant_id = environ.get("BARKAD_FREEDOMPAY_TEST_MERCHANT_ID", "").strip()
        secret = environ.get("BARKAD_FREEDOMPAY_TEST_SECRET", "")
        if not merchant_id or not secret:
            raise CommandError("Укажите BARKAD_FREEDOMPAY_TEST_MERCHANT_ID и BARKAD_FREEDOMPAY_TEST_SECRET.")
        merchant = TestMerchant(merchant_id, secret)
        amount = options["amount_minor"]
        try:
            if options["action"] == "start":
                order_id = f"barkad-test-{uuid4().hex}"
                self.stdout.write(f"Учебная ссылка создаётся для заказа {order_id}.")
                payment_id, checkout_url = merchant.start(order_id, amount, result_url=options["result_url"],
                                                          return_url=options["return_url"])
                payment, created = FreedomPayTestPayment.objects.get_or_create(
                    provider_id=payment_id, defaults={"order_ref": order_id, "amount_minor": amount},
                )
                if not created and (payment.order_ref != order_id or payment.amount_minor != amount):
                    raise CommandError("ID платежа уже зарегистрирован с другими реквизитами.")
                self.stdout.write(f"Платёж {payment_id} · {amount} тыйын · {CURRENCY}")
                self.stdout.write(checkout_url)
            else:
                payment_id = options["payment_id"]
                payment = FreedomPayTestPayment.objects.filter(provider_id=payment_id).first()
                if payment and payment.amount_minor != amount:
                    raise CommandError("Сумма не совпадает с зарегистрированным тестовым платежом.")
                state = merchant.status(payment_id, amount, require_test_mode=payment is not None)
                if payment and (payment.status, payment.source) != (state, "query"):
                    changed = FreedomPayTestPayment.objects.filter(pk=payment.pk, updated_at=payment.updated_at).update(
                        status=state, source="query", updated_at=timezone.now(),
                    )
                    if not changed:
                        raise CommandError("Статус уже обновлён другим запросом. Повторите проверку.")
                self.stdout.write(f"Платёж {payment_id} · {amount} тыйын · {CURRENCY} · {state}")
        except ValueError as error:
            raise CommandError(str(error)) from None
        except ProviderUnavailable:
            raise CommandError("Freedom Pay не подтвердил запрос. Проверьте реквизиты, валюту и платёж в кабинете мерчанта.") from None

from os import environ
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.views.decorators.debug import sensitive_variables

from commerce.freedompay import CURRENCY, TestMerchant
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
                self.stdout.write(f"Платёж {payment_id} · {amount} тыйын · {CURRENCY}")
                self.stdout.write(checkout_url)
            else:
                payment_id = options["payment_id"]
                state = merchant.status(payment_id, amount)
                self.stdout.write(f"Платёж {payment_id} · {amount} тыйын · {CURRENCY} · {state}")
        except ValueError as error:
            raise CommandError(str(error)) from None
        except ProviderUnavailable:
            raise CommandError("Freedom Pay не подтвердил запрос. Проверьте реквизиты, валюту и платёж в кабинете мерчанта.") from None

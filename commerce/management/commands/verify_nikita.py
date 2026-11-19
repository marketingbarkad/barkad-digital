import secrets

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from commerce import nikita
from commerce.contracts import Problem, phone_number


ERRORS = {
    "1": "Nikita отклонил формат запроса.",
    "2": "Неверная авторизация Nikita. Проверьте логин и пароль SMSPRO.",
    "3": "Nikita отклонил IP стенда. Проверьте разрешённые адреса в кабинете.",
    "4": "На счёте Nikita недостаточно средств.",
    "5": "Nikita отклонил имя отправителя. Проверьте его регистрацию.",
    "7": "Nikita отклонил формат номера.",
}


class Command(BaseCommand):
    help = "Verify the Nikita SMSPRO account. With --phone, also validate an SMS request without sending it."

    def add_arguments(self, parser):
        parser.add_argument("--phone", help="Optional test number in +996XXXXXXXXX format.")

    def handle(self, *args, **options):
        if not settings.BARKAD_NIKITA_LOGIN or not settings.BARKAD_NIKITA_PASSWORD:
            raise CommandError("Задайте BARKAD_NIKITA_LOGIN и BARKAD_NIKITA_PASSWORD в окружении стенда.")
        phone = options["phone"]
        if phone is not None:
            if not nikita.valid_sender():
                raise CommandError("Задайте зарегистрированное имя отправителя в BARKAD_NIKITA_SENDER.")
            try:
                phone = phone_number({"phone": phone})
            except Problem:
                raise CommandError("Укажите тестовый номер в формате +996XXXXXXXXX.") from None

        status, state = nikita.account_status()
        if status != "0":
            raise CommandError(ERRORS.get(status, "Не удалось проверить аккаунт Nikita. Проверьте соединение и ответ API."))
        if state != "0":
            raise CommandError("Nikita не подтвердил, что аккаунт активен.")
        self.stdout.write("Аккаунт Nikita активен.")

        if phone is not None:
            status = nikita.test_message_status(phone, secrets.token_hex(6))
            if status != "11":
                raise CommandError(ERRORS.get(status, "Nikita не подтвердил тестовый запрос статусом 11."))
            self.stdout.write("Nikita подтвердил тестовый запрос (статус 11). SMS не отправлено.")

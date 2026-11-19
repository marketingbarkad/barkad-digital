import secrets

from django.core.management.base import BaseCommand, CommandError

from commerce import nikita, nikita_config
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
        parser.add_argument("--saved", action="store_true", help="Use credentials saved in Back Office.")

    def handle(self, *args, **options):
        try:
            config = (nikita_config.saved_config(nikita_config.row()) if options["saved"]
                      else nikita_config.environment())
        except Problem as error:
            raise CommandError(str(error)) from None
        if not config.login or not config.password:
            raise CommandError("Заполните логин и пароль в выбранном источнике настроек Nikita.")
        phone = options["phone"]
        if phone is not None:
            if not nikita_config.sender_valid(config.sender):
                raise CommandError("Укажите зарегистрированное имя отправителя в Back Office или BARKAD_NIKITA_SENDER.")
            try:
                phone = phone_number({"phone": phone})
            except Problem:
                raise CommandError("Укажите тестовый номер в формате +996XXXXXXXXX.") from None

        status, state = nikita.account_status(config)
        if status != "0":
            raise CommandError(ERRORS.get(status, "Не удалось проверить аккаунт Nikita. Проверьте соединение и ответ API."))
        if state != "0":
            raise CommandError("Nikita не подтвердил, что аккаунт активен.")
        self.stdout.write("Аккаунт Nikita активен.")

        if phone is not None:
            status = nikita.test_message_status(phone, secrets.token_hex(6), config)
            if status != "11":
                raise CommandError(ERRORS.get(status, "Nikita не подтвердил тестовый запрос статусом 11."))
            self.stdout.write("Nikita подтвердил тестовый запрос (статус 11). SMS не отправлено.")

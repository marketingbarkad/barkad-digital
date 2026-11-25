from django.core.management.base import BaseCommand, CommandError

from commerce import nikita, nikita_config
from commerce.contracts import Problem


class Command(BaseCommand):
    help = "Verify the Nikita SMSPRO account. With --phone, also validate an SMS request without sending it."

    def add_arguments(self, parser):
        parser.add_argument("--phone", help="Optional test number in +996XXXXXXXXX format.")
        parser.add_argument("--saved", action="store_true", help="Use credentials saved in Back Office.")

    def handle(self, *args, **options):
        try:
            config = (nikita_config.saved_config(nikita_config.row()) if options["saved"]
                      else nikita_config.environment())
            for result in nikita.verify(config, options["phone"]):
                self.stdout.write(result)
        except Problem as error:
            raise CommandError(str(error)) from None

from django.core.management.base import BaseCommand, CommandError

from commerce.cart_reminders import run


class Command(BaseCommand):
    help = "Notify eligible retail customers about an unchanged shared cart."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 500:
            raise CommandError("--limit must be between 1 and 500.")
        sent, queued = run(limit)
        self.stdout.write(f"sent={sent} push_queued={queued}")

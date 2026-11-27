from django.core.management.base import BaseCommand, CommandError

from commerce.reactivation import run


class Command(BaseCommand):
    help = "Send eligible retail customers a reactivation offer after their last delivery."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 500:
            raise CommandError("--limit must be between 1 and 500.")
        sent, queued = run(limit)
        self.stdout.write(f"sent={sent} push_queued={queued}")

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from commerce.push import deliver_pending


class Command(BaseCommand):
    help = "Deliver queued marketing push notifications using Firebase Cloud Messaging."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        if not settings.BARKAD_FIREBASE_PROJECT_ID:
            raise CommandError("Configure BARKAD_FIREBASE_PROJECT_ID and Google Application Default Credentials first.")
        limit = options["limit"]
        if not 1 <= limit <= 1000:
            raise CommandError("--limit must be between 1 and 1000.")
        counts = deliver_pending(limit)
        self.stdout.write(" ".join(f"{name}={count}" for name, count in counts.items()))

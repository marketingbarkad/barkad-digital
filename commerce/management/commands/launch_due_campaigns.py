from django.core.management.base import BaseCommand, CommandError

from commerce.marketing import launch_due


class Command(BaseCommand):
    help = "Launch explicitly scheduled marketing campaigns whose start time has passed."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=25)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 100:
            raise CommandError("--limit must be between 1 and 100.")
        counts = launch_due(limit)
        self.stdout.write(" ".join(f"{name}={count}" for name, count in counts.items()))

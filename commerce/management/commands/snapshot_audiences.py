from django.core.management.base import BaseCommand

from commerce.audience_history import refresh_daily


class Command(BaseCommand):
    help = "Record a daily size snapshot for each retail audience segment."

    def handle(self, *args, **options):
        self.stdout.write(f"created={refresh_daily()}")

from django.core.management.base import BaseCommand

from commerce.daily_report_email import deliver


class Command(BaseCommand):
    help = "Send enabled daily, weekly, or monthly reports to authorized owners after generation."

    def handle(self, *args, **options):
        counts = deliver()
        self.stdout.write(" ".join(f"{name}={count}" for name, count in counts.items()))

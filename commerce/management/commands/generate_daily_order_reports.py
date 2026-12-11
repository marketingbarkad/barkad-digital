from django.core.management.base import BaseCommand, CommandError

from commerce.contracts import Problem
from commerce.reporting import generate_daily_reports


class Command(BaseCommand):
    help = "Generate scheduled director order summaries for the last completed day, week, or month in Bishkek."

    def handle(self, *args, **options):
        try:
            generated = generate_daily_reports()
        except Problem as problem:
            raise CommandError(str(problem)) from problem
        self.stdout.write(f"generated={generated}")

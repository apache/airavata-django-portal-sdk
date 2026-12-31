from django.conf import settings
from django.core.management.base import BaseCommand

from ... import jobs


class Command(BaseCommand):
    help = "Submit waiting runs and follow submitted ones; run it every minute"
    requires_system_checks = []  # they load every page and can wait for the network

    def handle(self, **options):
        settings.ADMINS = []  # a problem repeats every minute: log it, do not mail it
        jobs.process_jobs()

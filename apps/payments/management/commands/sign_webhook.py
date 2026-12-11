from django.conf import settings
from django.core.management.base import BaseCommand

from apps.payments.signature import build_signature_header


class Command(BaseCommand):
    help = "Print an X-Payment-Signature header value for a JSON payload (to test the webhook locally)."

    def add_arguments(self, parser):
        parser.add_argument("payload", help="The exact JSON body you will send.")

    def handle(self, *args, payload, **options):
        self.stdout.write(build_signature_header(settings.PAYMENT_WEBHOOK_SECRET, payload.encode()))

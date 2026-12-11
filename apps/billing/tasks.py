from celery import shared_task
from django.db import OperationalError

from . import dunning, services

# Transient database errors (e.g. the DB restarting) retry the whole task with
# exponential backoff. Re-running is safe because both jobs are idempotent.
RETRY_OPTIONS = {"autoretry_for": (OperationalError,), "retry_backoff": True, "max_retries": 5}


@shared_task(name="billing.generate_renewal_invoices", **RETRY_OPTIONS)
def generate_renewal_invoices() -> int:
    return services.generate_renewal_invoices()


@shared_task(name="billing.process_overdue_invoices", **RETRY_OPTIONS)
def process_overdue_invoices() -> int:
    return dunning.process_overdue_invoices()

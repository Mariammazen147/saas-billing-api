from django.db import models
from django.db.models import Q

from apps.tenants.models import TenantOwnedModel

from .money import Currency, format_money


class Plan(TenantOwnedModel):
    """A price list entry, e.g. "Pro, 500 EGP / month".

    A plan is metered when `usage_unit_amount` is set: usage is then billed in
    arrears at that price per unit, on top of the fixed `amount`.
    """

    class Interval(models.TextChoices):
        MONTH = "month", "Monthly"
        YEAR = "year", "Yearly"

    code = models.SlugField(max_length=50)
    name = models.CharField(max_length=100)
    amount = models.PositiveBigIntegerField(help_text="Fixed price per interval, in minor units.")
    currency = models.CharField(max_length=3, choices=Currency.choices)
    interval = models.CharField(max_length=5, choices=Interval.choices)
    trial_days = models.PositiveSmallIntegerField(default=0)
    usage_unit_amount = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        help_text="Metered price per unit, in minor units (may be fractional). Empty = not metered.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="unique_plan_code_per_tenant")]

    def __str__(self):
        return f"{self.name} ({format_money(self.amount, self.currency)}/{self.interval})"

    @property
    def is_metered(self) -> bool:
        return self.usage_unit_amount is not None


class Customer(TenantOwnedModel):
    """One of the tenant's own customers (the people the tenant bills)."""

    name = models.CharField(max_length=200)
    email = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Subscription(TenantOwnedModel):
    class Status(models.TextChoices):
        TRIALING = "trialing", "Trialing"
        ACTIVE = "active", "Active"
        PAST_DUE = "past_due", "Past due"
        CANCELED = "canceled", "Canceled"

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="subscriptions")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(max_length=10, choices=Status.choices)
    # The current period is [current_period_start, current_period_end): end is exclusive.
    current_period_start = models.DateField()
    current_period_end = models.DateField()
    # Day of month that periods end on, so Jan 31 -> Feb 28 -> Mar 31 doesn't drift.
    billing_anchor = models.DateField()
    trial_end = models.DateField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    canceled_at = models.DateTimeField(null=True, blank=True)
    # Credit from downgrades, in the plan's minor units; used up by the next invoices.
    credit_balance = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["status", "current_period_end"])]

    def __str__(self):
        return f"Subscription {self.pk} ({self.status})"


class Invoice(TenantOwnedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        OPEN = "open", "Open"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    class BillingReason(models.TextChoices):
        SUBSCRIPTION_CREATE = "subscription_create", "First period of a subscription"
        SUBSCRIPTION_CYCLE = "subscription_cycle", "Renewal"
        SUBSCRIPTION_UPDATE = "subscription_update", "Plan change (proration)"
        MANUAL = "manual", "Manual one-off invoice"

    # One invoice per subscription period. This constraint is what makes the
    # renewal job idempotent even if two workers race each other.
    PERIOD_REASONS = [BillingReason.SUBSCRIPTION_CREATE, BillingReason.SUBSCRIPTION_CYCLE]

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="invoices")
    subscription = models.ForeignKey(
        Subscription, null=True, blank=True, on_delete=models.PROTECT, related_name="invoices"
    )
    number = models.CharField(max_length=20, blank=True, help_text="Assigned when the invoice is finalized.")
    status = models.CharField(max_length=5, choices=Status.choices, default=Status.DRAFT)
    billing_reason = models.CharField(max_length=20, choices=BillingReason.choices)
    currency = models.CharField(max_length=3, choices=Currency.choices)
    total = models.BigIntegerField(default=0, help_text="Sum of line amounts, in minor units.")
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    # Dunning (payment retries) state.
    payment_attempts = models.PositiveSmallIntegerField(default=0)
    next_payment_attempt = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "period_start"],
                condition=Q(billing_reason__in=["subscription_create", "subscription_cycle"]),
                name="unique_invoice_per_subscription_period",
            ),
            models.UniqueConstraint(
                fields=["tenant", "number"], condition=~Q(number=""), name="unique_invoice_number_per_tenant"
            ),
        ]
        indexes = [models.Index(fields=["status", "due_date"])]

    def __str__(self):
        return self.number or f"Draft invoice {self.pk}"


class InvoiceLineItem(TenantOwnedModel):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    description = models.CharField(max_length=255)
    quantity = models.PositiveIntegerField(default=1)
    unit_amount = models.DecimalField(max_digits=16, decimal_places=4, help_text="Minor units.")
    amount = models.BigIntegerField(help_text="Line total in minor units. Negative for credits.")

    def __str__(self):
        return self.description


class UsageRecord(TenantOwnedModel):
    """A metered usage event (e.g. 120 API calls). Billed on the next renewal invoice."""

    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="usage_records")
    quantity = models.PositiveIntegerField()
    timestamp = models.DateTimeField()
    # Clients send a unique key so a retried request is not counted twice.
    idempotency_key = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "idempotency_key"], name="unique_usage_idempotency_key")
        ]

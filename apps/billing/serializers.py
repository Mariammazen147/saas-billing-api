from django.utils import timezone
from rest_framework import serializers

from .models import Customer, Invoice, InvoiceLineItem, Plan, Subscription, UsageRecord
from .money import Currency, format_money

# Note on tenant safety: related fields get `queryset=Model.objects` (the tenant-
# scoped manager). DRF evaluates it per request, so a client can only reference
# customers/plans/subscriptions of its own tenant; another tenant's id is
# rejected as "does not exist".


class PlanSerializer(serializers.ModelSerializer):
    IMMUTABLE_FIELDS = ("code", "amount", "currency", "interval", "usage_unit_amount")

    amount_display = serializers.SerializerMethodField()

    class Meta:
        model = Plan
        fields = [
            "id",
            "code",
            "name",
            "amount",
            "amount_display",
            "currency",
            "interval",
            "trial_days",
            "usage_unit_amount",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def get_amount_display(self, plan) -> str:
        return format_money(plan.amount, plan.currency)

    def validate_code(self, code):
        others = Plan.objects.filter(code=code)
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError("A plan with this code already exists.")
        return code

    def validate(self, attrs):
        # Prices are immutable once created (existing subscribers keep the price they signed up for).
        # To change a price, create a new plan and deactivate the old one.
        if self.instance is not None:
            changed = [f for f in self.IMMUTABLE_FIELDS if f in attrs and attrs[f] != getattr(self.instance, f)]
            if changed:
                raise serializers.ValidationError({f: "Cannot be changed after the plan is created." for f in changed})
        return attrs


class CustomerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Customer
        fields = ["id", "name", "email", "created_at"]
        read_only_fields = ["id", "created_at"]


class SubscriptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subscription
        fields = [
            "id",
            "customer",
            "plan",
            "status",
            "current_period_start",
            "current_period_end",
            "trial_end",
            "cancel_at_period_end",
            "canceled_at",
            "credit_balance",
            "created_at",
        ]
        read_only_fields = fields


class SubscriptionCreateSerializer(serializers.Serializer):
    customer = serializers.PrimaryKeyRelatedField(queryset=Customer.objects)
    plan = serializers.PrimaryKeyRelatedField(queryset=Plan.objects)


class ChangePlanSerializer(serializers.Serializer):
    plan = serializers.PrimaryKeyRelatedField(queryset=Plan.objects)


class CancelSubscriptionSerializer(serializers.Serializer):
    at_period_end = serializers.BooleanField(default=True)


class InvoiceLineItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceLineItem
        fields = ["id", "description", "quantity", "unit_amount", "amount"]
        read_only_fields = fields


class InvoiceSerializer(serializers.ModelSerializer):
    lines = InvoiceLineItemSerializer(many=True, read_only=True)
    total_display = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "id",
            "number",
            "customer",
            "subscription",
            "status",
            "billing_reason",
            "currency",
            "total",
            "total_display",
            "period_start",
            "period_end",
            "issued_at",
            "due_date",
            "paid_at",
            "voided_at",
            "payment_attempts",
            "next_payment_attempt",
            "lines",
        ]
        read_only_fields = fields

    def get_total_display(self, invoice) -> str:
        return format_money(invoice.total, invoice.currency)


class ManualLineSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=255)
    quantity = serializers.IntegerField(min_value=1, default=1)
    unit_amount = serializers.IntegerField(min_value=0, help_text="Minor units.")


class ManualInvoiceCreateSerializer(serializers.Serializer):
    customer = serializers.PrimaryKeyRelatedField(queryset=Customer.objects)
    currency = serializers.ChoiceField(choices=Currency.choices)
    lines = ManualLineSerializer(many=True, allow_empty=False)


class UsageRecordSerializer(serializers.ModelSerializer):
    subscription = serializers.PrimaryKeyRelatedField(queryset=Subscription.objects)
    timestamp = serializers.DateTimeField(default=timezone.now)

    class Meta:
        model = UsageRecord
        fields = ["id", "subscription", "quantity", "timestamp", "idempotency_key", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_quantity(self, quantity):
        if quantity < 1:
            raise serializers.ValidationError("Must be at least 1.")
        return quantity

    def validate_subscription(self, subscription):
        if not subscription.plan.is_metered:
            raise serializers.ValidationError("This subscription's plan is not metered.")
        if subscription.status == Subscription.Status.CANCELED:
            raise serializers.ValidationError("This subscription is canceled.")
        return subscription

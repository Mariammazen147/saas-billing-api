from django.db import IntegrityError, transaction
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.services import actor_from_request, record
from apps.tenants.views import TenantScopedViewSetMixin

from . import services
from .models import Customer, Invoice, Plan, Subscription, UsageRecord
from .pdf import render_invoice_pdf
from .serializers import (
    CancelSubscriptionSerializer,
    ChangePlanSerializer,
    CustomerSerializer,
    InvoiceSerializer,
    ManualInvoiceCreateSerializer,
    PlanSerializer,
    SubscriptionCreateSerializer,
    SubscriptionSerializer,
    UsageRecordSerializer,
)


class FilterByQueryParamsMixin:
    """Simple exact-match filters from the query string, e.g. ?status=open."""

    filter_fields: tuple[str, ...] = ()

    def get_queryset(self):
        queryset = super().get_queryset()
        for field in self.filter_fields:
            value = self.request.query_params.get(field)
            if value:
                queryset = queryset.filter(**{field: value})
        return queryset


class PlanViewSet(TenantScopedViewSetMixin, viewsets.ModelViewSet):
    """Plans can be created and renamed/deactivated, never deleted or repriced."""

    model = Plan
    serializer_class = PlanSerializer
    http_method_names = ["get", "post", "patch"]

    def get_queryset(self):
        return super().get_queryset().order_by("id")

    def perform_create(self, serializer):
        plan = serializer.save()
        record("plan.created", plan, actor=actor_from_request(self.request), changes=serializer.data)

    def perform_update(self, serializer):
        plan = serializer.save()
        record("plan.updated", plan, actor=actor_from_request(self.request), changes=dict(self.request.data))


class CustomerViewSet(TenantScopedViewSetMixin, viewsets.ModelViewSet):
    model = Customer
    serializer_class = CustomerSerializer
    http_method_names = ["get", "post", "patch"]

    def get_queryset(self):
        return super().get_queryset().order_by("id")


@extend_schema(parameters=[OpenApiParameter("status"), OpenApiParameter("customer", int)])
class SubscriptionViewSet(
    FilterByQueryParamsMixin,
    TenantScopedViewSetMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    model = Subscription
    serializer_class = SubscriptionSerializer
    filter_fields = ("status", "customer")

    def get_queryset(self):
        return super().get_queryset().order_by("id")

    @extend_schema(request=SubscriptionCreateSerializer, responses={201: SubscriptionSerializer})
    def create(self, request, *args, **kwargs):
        serializer = SubscriptionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        subscription = services.create_subscription(**serializer.validated_data)
        record(
            "subscription.created",
            subscription,
            actor=actor_from_request(request),
            changes={"customer": subscription.customer_id, "plan": subscription.plan_id},
        )
        return Response(SubscriptionSerializer(subscription).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=ChangePlanSerializer, responses={200: SubscriptionSerializer})
    @action(detail=True, methods=["post"], url_path="change-plan")
    def change_plan(self, request, pk=None):
        """Switch plan now. An upgrade creates a proration invoice; a downgrade adds credit."""
        subscription = self.get_object()
        serializer = ChangePlanSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        old_plan_id = subscription.plan_id
        invoice = services.change_plan(subscription, serializer.validated_data["plan"])
        subscription.refresh_from_db()
        record(
            "subscription.plan_changed",
            subscription,
            actor=actor_from_request(request),
            changes={"plan": [old_plan_id, subscription.plan_id], "proration_invoice": invoice.pk if invoice else None},
        )
        data = SubscriptionSerializer(subscription).data
        data["proration_invoice"] = InvoiceSerializer(invoice).data if invoice else None
        return Response(data)

    @extend_schema(request=CancelSubscriptionSerializer, responses={200: SubscriptionSerializer})
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        subscription = self.get_object()
        serializer = CancelSubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.cancel_subscription(subscription, **serializer.validated_data)
        record("subscription.canceled", subscription, actor=actor_from_request(request), changes=serializer.data)
        return Response(SubscriptionSerializer(subscription).data)


@extend_schema(parameters=[OpenApiParameter("status"), OpenApiParameter("customer", int)])
class InvoiceViewSet(
    FilterByQueryParamsMixin,
    TenantScopedViewSetMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """Invoices are created by the system (subscriptions) or manually as drafts."""

    model = Invoice
    serializer_class = InvoiceSerializer
    filter_fields = ("status", "customer")

    def get_queryset(self):
        return super().get_queryset().prefetch_related("lines").order_by("-id")

    @extend_schema(request=ManualInvoiceCreateSerializer, responses={201: InvoiceSerializer})
    def create(self, request, *args, **kwargs):
        serializer = ManualInvoiceCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        invoice = services.create_manual_invoice(**serializer.validated_data)
        record("invoice.created", invoice, actor=actor_from_request(request), changes={"total": invoice.total})
        return Response(InvoiceSerializer(invoice).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=None, responses={200: InvoiceSerializer})
    @action(detail=True, methods=["post"])
    def finalize(self, request, pk=None):
        invoice = services.finalize_invoice(self.get_object())
        record("invoice.finalized", invoice, actor=actor_from_request(request), changes={"number": invoice.number})
        return Response(InvoiceSerializer(invoice).data)

    @extend_schema(request=None, responses={200: InvoiceSerializer})
    @action(detail=True, methods=["post"])
    def void(self, request, pk=None):
        invoice = services.void_invoice(self.get_object())
        record("invoice.voided", invoice, actor=actor_from_request(request))
        return Response(InvoiceSerializer(invoice).data)

    @extend_schema(responses={(200, "application/pdf"): OpenApiTypes.BINARY})
    @action(detail=True, methods=["get"])
    def pdf(self, request, pk=None):
        invoice = self.get_object()
        response = HttpResponse(render_invoice_pdf(invoice), content_type="application/pdf")
        filename = invoice.number or f"draft-{invoice.pk}"
        response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
        return response


class UsageRecordViewSet(
    TenantScopedViewSetMixin, mixins.ListModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet
):
    """Report metered usage. Re-sending the same idempotency_key returns the original record."""

    model = UsageRecord
    serializer_class = UsageRecordSerializer

    def get_queryset(self):
        return super().get_queryset().order_by("-timestamp")

    def create(self, request, *args, **kwargs):
        key = request.data.get("idempotency_key")
        existing = UsageRecord.objects.filter(idempotency_key=key).first()
        if existing is None:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                with transaction.atomic():
                    record = serializer.save()
                return Response(self.get_serializer(record).data, status=status.HTTP_201_CREATED)
            except IntegrityError:  # a concurrent request with the same key won the race
                existing = UsageRecord.objects.get(idempotency_key=key)
        return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)

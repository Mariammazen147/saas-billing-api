import json

from django.conf import settings
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .services import process_event
from .signature import SIGNATURE_HEADER, SignatureError, verify_signature


def parse_event(payload: bytes) -> dict | None:
    """Return the event if it has the expected shape: {"id", "type", "data": {"object": {...}}}."""
    try:
        event = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(event, dict) or not isinstance(event.get("id"), str) or not isinstance(event.get("type"), str):
        return None
    if not isinstance(event.get("data"), dict) or not isinstance(event["data"].get("object"), dict):
        return None
    return event


class PaymentWebhookView(APIView):
    """Receives events from the payment provider. Authenticated by HMAC signature, not by user."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        request={"application/json": {"type": "object"}},
        responses={200: dict, 400: dict},
        parameters=[OpenApiParameter("X-Payment-Signature", location="header", required=True)],
    )
    def post(self, request):
        payload = request.body  # the exact raw bytes: re-serialised JSON would not match the signature
        try:
            verify_signature(
                header=request.META.get(SIGNATURE_HEADER, ""),
                payload=payload,
                secret=settings.PAYMENT_WEBHOOK_SECRET,
                tolerance_seconds=settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS,
            )
        except SignatureError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        event = parse_event(payload)
        if event is None:
            return Response({"detail": "Malformed event."}, status=status.HTTP_400_BAD_REQUEST)

        record, created = process_event(event)
        # 200 for duplicates too, so the provider stops re-sending.
        return Response({"received": True, "duplicate": not created, "result": record.result})

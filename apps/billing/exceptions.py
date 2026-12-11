from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler


class BillingError(Exception):
    """A billing rule was broken; the message is safe to show to API clients."""


def api_exception_handler(exc, context):
    """DRF's default handler, plus BillingError -> 400 {"detail": "..."}."""
    if isinstance(exc, BillingError):
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return exception_handler(exc, context)

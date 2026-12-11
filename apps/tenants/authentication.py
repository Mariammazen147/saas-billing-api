import hmac

from django.contrib.auth.models import AnonymousUser
from django.utils import timezone
from rest_framework import authentication, exceptions

from .models import ApiKey, hash_api_key


class ApiKeyAuthentication(authentication.BaseAuthentication):
    """Authenticates `Authorization: Api-Key sk_<prefix>.<secret>`.

    The prefix finds the row; the full key is then compared by hash in
    constant time. Whether the key may access the requested tenant is decided
    later, in `HasTenantRole`.
    """

    keyword = "Api-Key"

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).decode(errors="ignore")
        if not header.startswith(self.keyword + " "):
            return None
        raw_key = header[len(self.keyword) + 1 :].strip()

        prefix = ApiKey.parse_prefix(raw_key)
        api_key = (
            ApiKey.unscoped.select_related("tenant").filter(prefix=prefix, revoked_at__isnull=True).first()
            if prefix
            else None
        )
        if api_key is None or not hmac.compare_digest(api_key.hashed_key, hash_api_key(raw_key)):
            raise exceptions.AuthenticationFailed("Invalid API key.")

        ApiKey.unscoped.filter(pk=api_key.pk).update(last_used_at=timezone.now())
        return AnonymousUser(), api_key

    def authenticate_header(self, request):
        return self.keyword

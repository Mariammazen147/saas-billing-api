from django.apps import AppConfig


class TenantsConfig(AppConfig):
    name = "apps.tenants"
    label = "tenants"

    def ready(self):
        from . import schema  # noqa: F401  (registers the Swagger auth extension)

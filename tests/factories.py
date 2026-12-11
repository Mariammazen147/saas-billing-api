import factory
from django.contrib.auth import get_user_model

from apps.tenants.context import tenant_context
from apps.tenants.models import Membership, Role, Tenant

PASSWORD = "S3cure-pass-123"


class TenantFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Tenant

    name = factory.Sequence(lambda n: f"Company {n}")
    slug = factory.Sequence(lambda n: f"company-{n}")


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()
        skip_postgeneration_save = True

    username = factory.Sequence(lambda n: f"user{n}")
    email = factory.LazyAttribute(lambda u: f"{u.username}@example.com")
    password = factory.django.Password(PASSWORD)


class TenantOwnedFactory(factory.django.DjangoModelFactory):
    """Creates tenant-owned rows inside the right tenant context."""

    class Meta:
        abstract = True

    tenant = factory.SubFactory(TenantFactory)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        with tenant_context(kwargs["tenant"]):
            return super()._create(model_class, *args, **kwargs)


class MembershipFactory(TenantOwnedFactory):
    class Meta:
        model = Membership

    user = factory.SubFactory(UserFactory)
    role = Role.OWNER


class PlanFactory(TenantOwnedFactory):
    class Meta:
        model = "billing.Plan"

    code = factory.Sequence(lambda n: f"plan-{n}")
    name = factory.Sequence(lambda n: f"Plan {n}")
    amount = 30000  # 300.00
    currency = "EGP"
    interval = "month"
    trial_days = 0


class CustomerFactory(TenantOwnedFactory):
    class Meta:
        model = "billing.Customer"

    name = factory.Faker("company")
    email = factory.Faker("email")

from rest_framework.routers import DefaultRouter

from .views import CustomerViewSet, InvoiceViewSet, PlanViewSet, SubscriptionViewSet, UsageRecordViewSet

router = DefaultRouter()
router.register("plans", PlanViewSet, basename="plan")
router.register("customers", CustomerViewSet, basename="customer")
router.register("subscriptions", SubscriptionViewSet, basename="subscription")
router.register("invoices", InvoiceViewSet, basename="invoice")
router.register("usage-records", UsageRecordViewSet, basename="usage-record")

urlpatterns = router.urls

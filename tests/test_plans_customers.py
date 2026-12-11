import pytest

from .factories import PlanFactory

pytestmark = pytest.mark.django_db


def test_create_and_list_plans(client):
    response = client.post(
        "/api/plans/",
        {"code": "pro", "name": "Pro", "amount": 50000, "currency": "EGP", "interval": "month", "trial_days": 14},
    )
    assert response.status_code == 201
    assert response.json()["amount_display"] == "EGP 500.00"

    response = client.get("/api/plans/")
    assert [p["code"] for p in response.json()["results"]] == ["pro"]


def test_plan_code_unique_per_tenant(client, tenant, other_tenant):
    PlanFactory(tenant=other_tenant, code="pro")  # same code in another tenant is fine
    payload = {"code": "pro", "name": "Pro", "amount": 100, "currency": "USD", "interval": "year"}
    assert client.post("/api/plans/", payload).status_code == 201
    assert client.post("/api/plans/", payload).status_code == 400


def test_plan_price_is_immutable_but_name_is_not(client, plan):
    assert client.patch(f"/api/plans/{plan.pk}/", {"amount": 1}).status_code == 400
    response = client.patch(f"/api/plans/{plan.pk}/", {"name": "Basic v2", "is_active": False, "code": "basic"})
    assert response.status_code == 200
    assert response.json()["name"] == "Basic v2"


def test_plans_cannot_be_deleted(client, plan):
    assert client.delete(f"/api/plans/{plan.pk}/").status_code == 405


def test_invalid_currency_rejected(client):
    payload = {"code": "x", "name": "X", "amount": 100, "currency": "EUR", "interval": "month"}
    assert client.post("/api/plans/", payload).status_code == 400


def test_viewer_can_list_but_not_create(make_client, viewer, tenant, plan):
    client = make_client(viewer, tenant)
    assert client.get("/api/plans/").status_code == 200
    payload = {"code": "x", "name": "X", "amount": 100, "currency": "USD", "interval": "month"}
    assert client.post("/api/plans/", payload).status_code == 403


def test_customer_crud(client):
    response = client.post("/api/customers/", {"name": "Cairo Bakery", "email": "hi@bakery.eg"})
    assert response.status_code == 201
    customer_id = response.json()["id"]
    response = client.patch(f"/api/customers/{customer_id}/", {"name": "Cairo Bakery LLC"})
    assert response.json()["name"] == "Cairo Bakery LLC"
    assert client.get("/api/customers/").json()["count"] == 1

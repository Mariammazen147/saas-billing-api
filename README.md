# SaaS Billing API

A multi-tenant subscription billing backend built with Django REST Framework. Many companies (tenants) share one deployment and one database, and each one can only ever see its own data. Each tenant defines plans, subscribes its customers and gets invoices generated automatically every billing period. Plan changes are prorated, unpaid invoices are retried by a dunning job, and payments are confirmed through a signed, idempotent webhook, in the style of Stripe. Celery and Redis run the background jobs, and a test suite of 148 tests (98% coverage) backs up the key guarantees: no data leaks between tenants and no invoice is ever created twice.

## Features

- **Multi-tenancy (shared database, shared schema).** Every tenant-owned table has a `tenant` foreign key. A middleware resolves the tenant from the `X-Tenant` header or the subdomain (`acme.billing.localhost`). A `TenantScopedManager` filters every query by the current tenant and raises an error if no tenant is active, so a missing tenant can never mean "all tenants". `save()` refuses to write a row into another tenant.
- **Auth and roles.** JWT login (simplejwt), per-tenant memberships with `owner` / `admin` / `viewer` roles, and per-tenant API keys for machine access. Only a SHA-256 hash of each key is stored, and only its prefix is shown after creation.
- **Plans:** monthly or yearly, priced in minor units (piastres or cents) in EGP or USD, with an optional free trial and an optional metered price per unit. Prices can't be changed after creation.
- **Subscriptions:** `trialing → active → past_due → canceled`, with immediate or end-of-period cancellation and month-end-safe billing periods (Jan 31 → Feb 28 → Mar 31).
- **Proration:** a day-based formula ([`apps/billing/proration.py`](apps/billing/proration.py)). An upgrade invoices the difference immediately, and a downgrade becomes credit that the next invoices use up.
- **Invoices:** `draft → open → paid` or `void`, with line items, sequential numbers per tenant (`INV-000001`, assigned under a row lock), due dates and `Decimal` maths with half-up rounding.
- **Celery beat jobs:**
  - `generate_renewal_invoices` runs every hour. It is idempotent: the subscription row is locked, the period is re-checked and a unique constraint on `(subscription, period_start)` backs it up. It catches up any missed periods.
  - `process_overdue_invoices` runs daily. It marks subscriptions `past_due`, asks the payment provider to retry on days 1, 3 and 5 after the due date and cancels the subscription on day 7.
  - Both tasks retry automatically with backoff on transient database errors.
- **Payment webhook:** HMAC-SHA256 signature over `timestamp.body`, 5-minute timestamp tolerance (replay protection), constant-time comparison and support for secret rotation. Processed event ids are stored in the same transaction as their effect, so a re-delivered event is acknowledged but applied only once.
- **Usage metering:** usage events are recorded with an idempotency key and billed in arrears on the next renewal invoice. Fractional unit prices are supported (for example 0.25 piastres per API call).
- **PDF invoices** generated with ReportLab.
- **Audit log** recording who changed plans, subscriptions, invoices, members and API keys (a user, an API key, the system or the payment webhook).
- **OpenAPI docs** (drf-spectacular) with Swagger UI at `/api/docs/`.
- **12-factor settings** read from environment variables: PostgreSQL through `DATABASE_URL`, with SQLite as the fallback.

## Architecture

```mermaid
flowchart LR
    client["Tenant's backend / dashboard<br/>(JWT or API key + X-Tenant)"] --> web
    provider["Payment provider"] -- "signed webhook" --> web
    subgraph web["Django + DRF (gunicorn)"]
        mw["TenantMiddleware<br/>resolves tenant"] --> perm["HasTenantRole<br/>membership / API key + role"]
        perm --> views["ViewSets"] --> services["Billing services<br/>(proration, invoicing)"]
        wh["Webhook view<br/>HMAC verify + dedupe"] --> services
    end
    services --> db[("PostgreSQL<br/>shared schema,<br/>tenant_id on every row")]
    beat["Celery beat"] -- "hourly / daily" --> redis[("Redis broker")]
    redis --> worker["Celery worker<br/>renewals + dunning"]
    worker --> db
    worker -. "retry payment" .-> provider
```

Request flow: `TenantMiddleware` sets the current tenant (a `ContextVar`). The permission class then checks that the JWT user is a member of that tenant, or that the API key belongs to it, and that their role is high enough. After that, every `Model.objects` query is filtered by the tenant automatically. Background jobs read across tenants with `Model.unscoped` and then work on each row inside `tenant_context(row.tenant)`.

## Tech stack

Python 3.13, Django 5.2, Django REST Framework, djangorestframework-simplejwt, drf-spectacular, Celery 5 + Redis, PostgreSQL 16 (SQLite for quick local runs), ReportLab, django-environ, gunicorn, Docker / docker compose, pytest + pytest-django + factory_boy + freezegun + pytest-cov, GitHub Actions.

## Quick start

### With Docker Compose

```bash
docker compose up --build
# API:     http://localhost:8000/api/
# Swagger: http://localhost:8000/api/docs/
```

This starts `web` (it runs migrations, then gunicorn), `db` (PostgreSQL), `redis`, `worker` (Celery) and `beat` (Celery beat).

### Locally (no Docker)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # optional; without DATABASE_URL it uses SQLite
python manage.py migrate
python manage.py runserver

# background jobs (needs a Redis server on localhost:6379)
celery -A config worker -l info
celery -A config beat -l info
```

## API examples

```bash
API=http://localhost:8000/api

# 1. Register, log in, create a tenant (you become its owner)
curl -X POST $API/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"mariam","email":"m@example.com","password":"S3cure-pass-123"}'
TOKEN=$(curl -s -X POST $API/auth/token/ -H 'Content-Type: application/json' \
  -d '{"username":"mariam","password":"S3cure-pass-123"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access"])')
curl -X POST $API/tenants/ -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"Acme Inc","slug":"acme"}'

# Every tenant-scoped call sends the tenant
H=(-H "Authorization: Bearer $TOKEN" -H "X-Tenant: acme" -H "Content-Type: application/json")

# 2. Plans (300.00 and 600.00 EGP per month) and a customer
curl -X POST $API/plans/ "${H[@]}" -d '{"code":"basic","name":"Basic","amount":30000,"currency":"EGP","interval":"month"}'
curl -X POST $API/plans/ "${H[@]}" -d '{"code":"pro","name":"Pro","amount":60000,"currency":"EGP","interval":"month"}'
curl -X POST $API/customers/ "${H[@]}" -d '{"name":"Cairo Bakery","email":"hi@bakery.eg"}'

# 3. Subscribe (the first period is invoiced immediately), then upgrade (prorated)
curl -X POST $API/subscriptions/ "${H[@]}" -d '{"customer":1,"plan":1}'
curl -X POST $API/subscriptions/1/change-plan/ "${H[@]}" -d '{"plan":2}'

# 4. Invoices and the PDF
curl "$API/invoices/?status=open" "${H[@]}"
curl "$API/invoices/1/pdf/" "${H[@]}" -o INV-000001.pdf

# 5. API key for machine access (the full key is shown only once)
curl -X POST $API/api-keys/ "${H[@]}" -d '{"name":"backend"}'
curl "$API/invoices/" -H "Authorization: Api-Key sk_xxxxxxxx.yyyy" -H "X-Tenant: acme"

# 6. Simulate the payment provider: sign the body and send the webhook
BODY='{"id":"evt_1","type":"invoice.paid","data":{"object":{"invoice_id":1,"tenant":"acme","amount_paid":30000,"currency":"EGP"}}}'
SIG=$(python manage.py sign_webhook "$BODY")
curl -X POST $API/webhooks/payments/ -H 'Content-Type: application/json' -H "X-Payment-Signature: $SIG" -d "$BODY"
# -> {"received":true,"duplicate":false,"result":"invoice marked paid"}
# Sending it again -> "duplicate": true, nothing is applied twice

# 7. Metered usage (idempotent) and the audit trail
curl -X POST $API/usage-records/ "${H[@]}" -d '{"subscription":1,"quantity":120,"idempotency_key":"req-42"}'
curl "$API/audit-logs/" "${H[@]}"
```

Note: step 7's usage call only succeeds on a subscription whose plan has a `usage_unit_amount`.

### Endpoints

| Method and path | Who |
|---|---|
| `POST /api/auth/register/`, `POST /api/auth/token/`, `POST /api/auth/token/refresh/` | anyone |
| `GET/POST /api/tenants/` | logged-in user |
| `GET/POST/PATCH /api/plans/`, `/api/customers/` | read: viewer, write: admin |
| `GET/POST /api/subscriptions/`, `POST …/{id}/change-plan/`, `POST …/{id}/cancel/` | read: viewer, write: admin |
| `GET/POST /api/invoices/`, `POST …/{id}/finalize/`, `POST …/{id}/void/`, `GET …/{id}/pdf/` | read: viewer, write: admin |
| `GET/POST /api/usage-records/` | read: viewer, write: admin |
| `GET/POST/PATCH/DELETE /api/members/`, `GET/POST/DELETE /api/api-keys/` | owner |
| `GET /api/audit-logs/` | admin |
| `POST /api/webhooks/payments/` | payment provider (HMAC signature) |
| `GET /api/docs/`, `GET /api/schema/`, `GET /health/` | anyone |

API keys act with the `admin` role.

## Running tests

```bash
pytest                                   # SQLite, about 15 s
pytest --cov --cov-report=term-missing   # with coverage
DATABASE_URL=postgres://user:pass@localhost:5432/billing pytest   # against PostgreSQL, as CI does
```

148 tests, 98% line coverage, all passing on both SQLite and PostgreSQL 16. The most important files:

- `tests/test_isolation.py`: tenant A can't list, read, update, act on or reference tenant B's data through any endpoint.
- `tests/test_renewals.py`: running the renewal job twice doesn't double-invoice, missed periods are caught up, and the database constraint rejects a duplicate.
- `tests/test_webhooks.py`: bad signature, tampered body, replayed or old timestamp, duplicate event, amount mismatch.
- `tests/test_dunning.py`: the full retry timeline, using freezegun.

## Project structure

```
config/                 settings (env-driven), urls, celery app
apps/
  tenants/              Tenant, Membership (roles), ApiKey
    context.py          current-tenant ContextVar + tenant_context()
    managers.py         TenantScopedManager (fails closed)
    models.py           TenantOwnedModel base class
    middleware.py       X-Tenant / subdomain resolution
    authentication.py   Api-Key authentication
    permissions.py      HasTenantRole (membership + role check)
  billing/
    models.py           Plan, Customer, Subscription, Invoice, InvoiceLineItem, UsageRecord
    money.py            minor units, Decimal rounding, formatting
    proration.py        proration formula (pure function)
    services.py         subscription lifecycle, invoicing, renewals
    dunning.py          overdue invoices and payment retries
    tasks.py            Celery tasks
    pdf.py              ReportLab invoice PDF
  payments/
    signature.py        HMAC-SHA256 sign/verify
    services.py         idempotent event processing
    views.py            webhook endpoint
    provider.py         simulated payment provider client
  audit/                AuditLog model, record() helper, read-only API
tests/                  pytest suite (factories, freezegun)
docs/INTERVIEW_NOTES.md how it all works, in plain English
```

## License

MIT © Mariam Mazen

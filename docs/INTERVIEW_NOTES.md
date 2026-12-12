# Interview notes: saas-billing-api

These are my notes for explaining this project. They are written in plain English, and each part points to the file where the code lives.

---

## 1. What the system does, end to end

Imagine Acme Inc sells a monthly product to its own customers. Acme is a **tenant** of this platform.

1. **Sign-up.** A person registers, logs in (gets a JWT) and creates the tenant "acme". The `Membership` table makes them its **owner**.
2. **Every request** carries `X-Tenant: acme` (or uses the subdomain `acme.billing.localhost`). `TenantMiddleware` looks up the tenant and stores it in a `ContextVar`. `HasTenantRole` checks that the caller is a member of that tenant (or that their API key belongs to it) and that their role is high enough.
3. **Setup.** Acme creates **plans** (for example Basic at 300 EGP per month) and **customers**.
4. **Subscribe.** `create_subscription()` either starts a trial (nothing is billed yet) or starts an active period and immediately creates the first **invoice**. The invoice gets line items and a number such as `INV-000001`, is finalized to `open` and has a due date 7 days later.
5. **Plan change.** `change_plan()` uses the proration formula. An upgrade gives a small invoice for the difference. A downgrade adds credit to the subscription, and the next invoice uses it up.
6. **Every hour, Celery beat** runs `generate_renewal_invoices`. Each subscription whose period has ended moves on to the next period and gets a new invoice. A trial becomes active here, and metered usage from the period that just ended is added.
7. **Payment.** The payment provider (simulated, in the style of Stripe) charges the customer and calls our **webhook** with a signed event. We verify the signature, make sure we haven't processed this event before, and mark the invoice `paid`.
8. **Unpaid?** Every day, `process_overdue_invoices` marks the subscription `past_due` and asks the provider to retry on days 1, 3 and 5 after the due date. On day 7 it gives up and cancels the subscription. A later successful payment makes the subscription active again.
9. Every important change is written to the **audit log** with the actor: a user, an API key, the system or the webhook.

---

## 2. Key ideas, explained simply

### Multi-tenancy
One application and one database serve many companies, and each company must feel like it has the system to itself. There are three common designs:
- a separate database per tenant (strongest isolation, hardest to run),
- a separate schema per tenant (PostgreSQL schemas, for example with django-tenants),
- a **shared schema** (what I used): every table has a `tenant_id` column, and every query must filter on it.

Shared schema is the simplest to run and scales to many small tenants. The risk is forgetting a filter once and leaking data. So I didn't rely on remembering it:
- `TenantScopedManager` (`apps/tenants/managers.py`) adds `.filter(tenant=current_tenant)` to every query automatically.
- If no tenant is active, it **raises an error** instead of returning everything (it "fails closed").
- `TenantOwnedModel.save()` (`apps/tenants/models.py`) fills in the tenant and refuses to save a row into a different tenant.
- DRF related fields use `queryset=Customer.objects`, which is the scoped manager, so you can't even *reference* another tenant's customer by id. You get "object does not exist".
- `tests/test_isolation.py` proves all of this through the API.

### Idempotency
An operation is idempotent if doing it twice has the same effect as doing it once. This matters because in real systems things get retried: Celery retries a task, a provider re-sends a webhook, or a client re-sends a request after a timeout. Where I used it:
- **Renewal invoices:** a unique constraint on `(subscription, period_start)` means the database itself refuses a second invoice for the same period. The code also locks the subscription row and re-checks the dates.
- **Webhooks:** the event id is stored in `WebhookEvent` (unique), so a duplicate is answered with "200, duplicate" and not applied again.
- **Usage records:** the client sends an `idempotency_key`, and re-sending it returns the original record.

### Webhooks
A webhook is the provider calling *our* API when something happens ("invoice paid"), instead of us asking it again and again. Because it is a public URL, anyone could call it, so we must check that the call really comes from the provider.

### HMAC signatures
HMAC-SHA256 is a "keyed hash". The provider and we share a secret. The provider computes `HMAC(secret, timestamp + "." + body)` and sends the result in a header. We compute the same thing over the exact bytes we received:
- If the values match, the sender knew the secret and the body was not changed.
- The **timestamp** is part of what is signed, and we reject anything older than 5 minutes. This stops **replay attacks**: someone who captures a valid request can't re-send it later.
- `hmac.compare_digest` compares in constant time, so an attacker can't learn the signature character by character from how long the comparison takes.
- Code: `apps/payments/signature.py`.

### Money
Never use floats for money (`0.1 + 0.2 != 0.3`). I store integers in **minor units** (piastres or cents: 300.00 EGP is stored as `30000`). When maths produces fractions, as in proration or metered prices, I use `Decimal` and round once, **half-up** (`apps/billing/money.py`).

---

## 3. Why each technology

| Choice | Why |
|---|---|
| Django + DRF | Mature, with a strong ORM, migrations, auth and admin. DRF gives serializers, viewsets, permissions and pagination. I already know it well. |
| simplejwt | Stateless tokens for API clients; the standard choice for DRF. |
| API keys (my own, hashed) | Servers can't log in with a password. Keys are long and random, so a fast SHA-256 hash is enough (bcrypt is for short, guessable passwords). |
| PostgreSQL | Real row locks (`SELECT … FOR UPDATE`), partial unique constraints and reliable transactions, which billing needs. SQLite is only for quick local runs. |
| Celery + Redis | Recurring jobs (beat) and background work with retries. Redis is a simple, fast broker. |
| ReportLab | Pure-Python PDF generation with no system dependencies. |
| drf-spectacular | Generates the OpenAPI 3 schema and Swagger UI from the code. |
| pytest, factory_boy, freezegun | Short tests, readable test data, and the ability to "travel in time" to test renewals and dunning. |
| Docker Compose | One command runs the whole system (web, db, redis, worker, beat). |

---

## 4. The hardest parts

### a) Making tenant isolation automatic, not a habit
**Files:** `apps/tenants/managers.py`, `context.py`, `models.py`, `middleware.py`, `permissions.py`

The hard part was covering every path, not just list endpoints: retrieve by id, actions such as `/void/`, foreign keys in request bodies, and background jobs that have no request. The answer was a scoped default manager that **raises when no tenant is set**, an explicit `unscoped` manager for system jobs, and `tenant_context()` so a Celery job processes each row "as" its tenant. I chose a `ContextVar` rather than a thread-local because it also works with async code and can be nested safely.

### b) Renewal job that can't double-bill
**Files:** `apps/billing/services.py` (`renew_subscription`, `create_period_invoice`), `apps/billing/models.py`

There are three layers:
1. `select_for_update()` locks the subscription row, so a second worker waits.
2. After the lock, it re-checks `current_period_end <= today`. If the first worker already moved the period on, there is nothing to do.
3. The database has a `UniqueConstraint(subscription, period_start)` for period invoices. If everything else fails, the insert raises `IntegrityError`, and I return the existing invoice.

It also catches up: if beat was down for 2 months, it creates the 2 missing invoices.

### c) Proration and credit
**Files:** `apps/billing/proration.py`, `services.change_plan`

```
credit = old_price × remaining_days / period_days
charge = new_price × remaining_days / period_days
net    = charge − credit
```
Example: 300 → 600 EGP with 20 of 30 days left gives credit 200 and charge 400, so the customer is invoiced 200. If `net` is negative (a downgrade), it becomes credit on the subscription, and `_apply_credit` uses it on the next invoice, never pushing an invoice below zero. Plan changes must keep the same currency and interval; otherwise the maths doesn't make sense.

### d) Webhook: secure and processed exactly once
**Files:** `apps/payments/signature.py`, `services.py`, `views.py`

- Verify the signature against the **raw body** (`request.body`), not the parsed JSON: re-serialising JSON can change spacing or key order and break the signature.
- Store the event id **in the same database transaction** as its effect. If processing crashes, the id isn't saved either, so the provider's retry still works. If two copies arrive at the same time, the unique `event_id` makes the second one wait and then see "duplicate".
- Before marking an invoice paid, check that the amount and currency match. Look the invoice up inside the tenant named in the event, so an event for one tenant can't touch another tenant's invoice.

**A bug that running on PostgreSQL caught:** my tests passed on SQLite, but on PostgreSQL the dunning job failed with "FOR UPDATE cannot be applied to the nullable side of an outer join". `select_related("subscription")` uses a LEFT JOIN because the foreign key is nullable. The fix was `select_for_update(of=("self",))`, which locks only the invoice row. That's why CI runs the tests on PostgreSQL.

---

## 5. Likely interview questions

**1. How do you guarantee one tenant can't see another's data?**
Every tenant-owned model inherits `TenantOwnedModel`, and its default manager filters by the current tenant taken from a `ContextVar` set by the middleware. With no tenant, it raises instead of returning everything. `save()` blocks cross-tenant writes. Related fields in serializers use the scoped manager, so foreign ids are rejected. A full test file checks every endpoint.

**2. Why shared schema and not a database per tenant?**
It's the simplest to run (one database and one set of migrations) and fits many small tenants. The trade-off is weaker isolation, which I made up for with automatic scoping and tests. For a huge or regulated tenant, I would consider a separate database or PostgreSQL Row-Level Security.

**3. What happens if the renewal task runs twice at the same time?**
The first worker locks the subscription row. The second waits, then sees that the period has already moved on and does nothing. If it somehow got through, the unique constraint on `(subscription, period_start)` would reject a second invoice.

**4. Explain HMAC webhook verification and replay protection.**
We compute HMAC-SHA256 with the shared secret over `timestamp.body` and compare it with the header in constant time. Because the timestamp is signed and must be within 5 minutes, an old captured request can't be replayed. Duplicate deliveries inside the window are caught by the stored event ids.

**5. Why store money as integers?**
Floats can't represent 0.1 exactly, so totals drift. Integers in minor units are exact. I use `Decimal` only where fractions appear (proration, metered prices) and round once, half-up.

**6. How does proration work?**
It's day-based: credit for the unused days of the old plan, charge for the remaining days of the new plan, and the difference is invoiced or kept as credit. Each part is rounded half-up. The formula is a pure function, so it's easy to unit test.

**7. How are API keys stored?**
A key looks like `sk_<8-char prefix>.<random secret>`. I store the prefix (to find the row) and a SHA-256 hash of the full key, and compare with `compare_digest`. The full key is shown only once. Revoking a key sets `revoked_at`.

**8. JWT tokens aren't tied to a tenant; isn't that a problem?**
No. The JWT only says *who* you are. *Which* tenant you act in comes from the header, and on every request we check that you have a membership there with a high enough role. One user can belong to several tenants.

**9. Why is the provider called after commit in dunning?**
`transaction.on_commit` makes sure we only ask the provider to charge if our own state change (attempt count, next retry date) was saved. Otherwise a rollback could leave a charge request with no record of it.

**10. What if processing a webhook fails halfway?**
Everything is in one transaction, so the event id isn't saved either. We return an error, the provider retries later, and the retry is processed normally.

**11. How did you test time-based logic?**
With freezegun I "freeze" the date, for example on 2026-04-01, create a subscription, then run the renewal or dunning functions with a later `today`. The dunning test walks through days 8, 9, 10, 11, 13, 15 and 20 and checks the state each day.

**12. What happens if one subscription's renewal throws an error?**
The job logs it and continues with the others, so one bad row can't stop everyone's billing. The task as a whole also retries with backoff on database connection errors, which is safe because it's idempotent.

---

## 6. What I'd improve next

- **PostgreSQL Row-Level Security** as a second safety net under the ORM scoping.
- **A real payment provider** (Stripe test mode) instead of the simulated client, and **per-tenant webhook secrets** (each tenant connects its own provider account).
- **Outbound webhooks / emails** to tenants (invoice created, payment failed).
- **Bill final usage on cancellation.** Today, usage of the last period of a canceled metered subscription is not invoiced.
- **Plan changes across intervals or currencies** (for example monthly to yearly) and **refunds / credit notes** instead of credit only.
- **Taxes** (VAT) and multi-currency reporting.
- **Rate limiting** per API key and **key scopes** (read-only keys).
- **Process the renewal batch in chunks** spread across workers (fan-out tasks) for very large numbers of subscriptions.
- An "uncollectible" invoice status once dunning gives up.

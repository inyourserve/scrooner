# Deploying the Reviewer Desk (apps/admin)

Host-agnostic: any container host that terminates HTTPS and sets `X-Forwarded-Proto`. Nothing here is applied.

## Build

1. gunicorn is a dependency (`gunicorn>=23.0` in `pyproject.toml`, locked in `uv.lock`); WhiteNoise serves static files.
2. From the repo root: `docker build -f apps/admin/deploy/Dockerfile -t scrooner-admin .`
   (the context is the repo root because static files include `packages/design-system/src`).

The image runs gunicorn as the non-root user `app` on `$PORT` (8000), serves static files through WhiteNoise, and
checks `/health/`. On every start it runs `python manage.py createcachetable` (idempotent; creates the shared
failed-login counter table `review_login_throttle`) before gunicorn. The container needs a Postgres database for the desk (`ADMIN_DATABASE_URL`, back it up daily) and
the read-only warehouse role below.

## Environment variables

| Variable | Meaning |
|---|---|
| `DJANGO_DEBUG` | `false` in production (secure cookies, HTTPS redirect, HSTS); the image sets it |
| `DJANGO_SECRET_KEY` | Required. Signs sessions, CSRF and invitation links; the app refuses the dev default |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated host names served; the first one is used as `Host` by the health check |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated `https://` origins allowed to post forms |
| `DJANGO_HSTS_SECONDS` | HSTS max-age (default 3600; raise to 31536000 once the domain is final) |
| `DJANGO_LOG_LEVEL` | Root log level (default INFO; logs go to stdout) |
| `ADMIN_DATABASE_URL` | Desk's own Postgres (`default`): accounts, sessions, verdicts, sign-offs, audit. Migrations run here |
| `WAREHOUSE_DATABASE_URL` | Pipeline data via `review_desk_reader` on the Supabase session pooler (port 5432, `sslmode=require`) |
| `REVIEW_HANDOFF_DATABASE_URL` | Reviewer changes to the pipeline (`handoff` alias) via role `review_desk_writer`: INSERT on `review.change`, SELECT on `review.change`, `review.change_status`, `review.change_current`, nothing else. Defaults to `WAREHOUSE_DATABASE_URL` (whose read-only role then cannot send: changes stay "Not yet sent"). Django never migrates this alias |
| `REVIEW_HANDOFF_TIMEOUT_MS` | statement_timeout of each send / status read, clamped 1000..30000 (default 5000) |
| `REVIEW_HANDOFF_CONN_MAX_AGE` | Seconds a worker keeps its handoff connection (default: `WAREHOUSE_CONN_MAX_AGE`) |
| `REVIEW_PUBLISH_ENABLED` | `true` (default): reviewer changes are sent to `review.change` right after the save and by `publish_review_changes`. `false`: they stay in the desk outbox, shown as "Not yet sent" |
| `REVIEW_LEAD_GATE` | `false` (default, founder 2026-12-25): a change goes straight to the pipeline's proof check. `true`: the old flow, sent only after a lead's Wrong adjudication or Confirmed decision |
| `REVIEW_WAREHOUSE_TIMEOUT_MS` | Per-query warehouse timeout, clamped 1000..30000 (default 25000) |
| `REVIEW_DESK_BASE_URL` | Public base URL used in invitation emails, no trailing slash |
| `REVIEW_INVITE_TIMEOUT_DAYS` | Invitation link lifetime in days (default 7) |
| `DJANGO_SESSION_COOKIE_AGE` | Session lifetime in seconds (default 28800 = 8 hours); reviewers sign in again after it |
| `WAREHOUSE_CONN_MAX_AGE` | Seconds a worker keeps its warehouse connection open (default 60; `0` = new connection per request). **Set 600 in production**: a warm connection saves the connect + TLS handshake on every page. Health checks are on, so a connection the pooler closed is replaced, not reused |
| `REVIEW_LOGIN_MAX_FAILURES` | Failed sign-ins allowed per client IP and per username inside the window before `/review/login/` and `/admin/login/` (shared counters) answer 429 (default 10) |
| `REVIEW_LOGIN_WINDOW_SECONDS` | Throttle window in seconds, counted from the first failure (default 900) |
| `REVIEW_LOGIN_TRUSTED_PROXIES` | Number of proxies in front of gunicorn that append to `X-Forwarded-For` (default 0 = use the socket address). Set it to 1 behind one load balancer; otherwise every client shares the proxy's address and one bucket |
| `EMAIL_BACKEND` | `django.core.mail.backends.smtp.EmailBackend` (default prints mail to the console) |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS` | SMTP server (defaults: localhost, 587, true) |
| `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | SMTP credentials |
| `DEFAULT_FROM_EMAIL` | Sender address of invitations |
| `OPS_COMMAND_EXECUTION_ENABLED` | Cockpit command kill switch; keep `false` |
| `OPS_WORKER_TOKEN` | Cockpit worker API token; leave unset (the worker API then refuses every call) |
| `OPS_WORKER_LEASE_SECONDS` | Cockpit worker lease; not used by the desk |
| `PORT` | Port gunicorn binds (default 8000) |
| `WEB_CONCURRENCY` | gunicorn workers (default 2). Keep at 2 or less: each holds one warehouse connection and the role allows 3 |

## Warehouse role (NOT APPLIED; production change, needs the founder's typed words)

```bash
export READER_PW="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-40)"
psql "$OWNER_DATABASE_URL" -v ON_ERROR_STOP=1 -v reader_password="$READER_PW" -f apps/admin/deploy/warehouse_readonly_role.sql
psql "$WAREHOUSE_DATABASE_URL" -v ON_ERROR_STOP=1 -f apps/admin/deploy/check_readonly_role.sql   # must end ALL CHECKS PASSED
```

The staff cockpit pages (`/`, `/coverage/`, `/ops/`) read other tables and will get "permission denied" with this
role; the hosted instance is the desk only.

## Reviewer changes to the pipeline (feedback loop)

A Wrong verdict, a Wrong mapping review, a mapping proposal or a reviewer addition is written to the desk outbox
(`review_handoffitem`) with the desk row, then sent as one `insert ... on conflict (desk_item_id) do nothing` into
`review.change`. The pipeline writes `review.change_status`; reviewers read it on **My changes** (`/review/changes/`)
and as badges on statement lines and cells. A send that fails (pooler down, role missing) never breaks the save; run
the retry on a schedule next to the desk:

```bash
python manage.py publish_review_changes   # idempotent; every 5 minutes is enough; exit 1 when the pipeline refused
```

The `review` schema and the `review_desk_writer` role come from the pipeline's migration (0151); creating the role's
password and setting `REVIEW_HANDOFF_DATABASE_URL` is a production change (founder's typed words).

## First run (in the container shell, `/app/apps/admin`)

```bash
python manage.py migrate --noinput
python manage.py shell -c "
from django.contrib.auth.models import Group, User
u = User.objects.create_user(username='you@scrooner.com', email='you@scrooner.com')
u.is_staff = False; u.is_superuser = False; u.save()
u.groups.add(Group.objects.get(name='Admin'))"
python manage.py changepassword you@scrooner.com
```

This makes a desk Admin (not a Django superuser, so `/admin/` and the cockpit stay closed). Log in at
`/review/login/`, then invite reviewers from **People** (`/review/people/`).

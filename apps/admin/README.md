# Scrooner Operations Cockpit

Separate staff-only Django application. Financial truth is read through the `warehouse` database alias; Django authentication and sessions use `default`.

## Local setup

```bash
cd apps/admin
uv sync
cp .env.example .env
set -a; source .env; set +a
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver 127.0.0.1:8100
```

For live operational dashboards, set `WAREHOUSE_DATABASE_URL` to a read-only Postgres role. The local SQLite default is sufficient for authentication, workflow development, and health checks only.

The repository-local launcher reuses the existing pipeline database configuration without copying credentials into another file:

```bash
./scripts/run_local.sh
```

This mapping is for local development. Production must use a dedicated read-only warehouse credential.

## Security boundary

- Never use the Supabase service role as `WAREHOUSE_DATABASE_URL`.
- The warehouse role must have `SELECT` only on explicitly allowed tables/views.
- Warehouse queries are parameterized and bounded; coverage uses persisted daily snapshots.
- Django owns investigations, command requests, attempts, and append-only audit events in the `default` database.
- Command execution defaults to disabled. Set `OPS_COMMAND_EXECUTION_ENABLED=true` only for a deployment with an authenticated worker, narrow database permissions, and operational approval.
- Requesters cannot approve their own commands. Approval requires the `operations.approve_commandrequest` permission.

## Cockpit modules

- `/ops/pipeline/` — collector runs and unresolved collector/normalizer/mapper errors
- `/ops/quality/` — company findings and external sanity checks
- `/ops/companies/` — bounded company search and evidence inspection
- `/ops/mappings/` — canonical concept mapping and candidate coverage
- `/coverage/` — cell scoreboard from `analytics.cell_display_state`: companies, cells needed for 100%, verified, hidden with a reason, open, and the open cells grouped by cause, data point, period type and company. It reads the newest stored snapshot; `python manage.py refresh_cell_scoreboard` takes one (a 1 to 4 minute scan, so never inside a request; schedule it after pipeline runs). The old metric-coverage scores sit in a collapsed section.
- `/ops/commands/` — idempotent, independently approved command requests
- `/ops/activity/` — date-filterable audit log and investigation count
- `/ops/work/` — canonical worker inbox, leases, attempts, evidence, and outcomes
- `/admin/` — staff, permissions, investigations, reviews, and detailed records

## Worker contract

Workers do not scan warehouse tables or run ad-hoc scripts to find work. The cockpit is the source of truth:

1. Schedule `python manage.py sync_work_queue` after validation jobs to ingest unresolved findings idempotently.
2. Claim one item with `POST /ops/worker/v1/claim/` and a dedicated bearer token.
3. Heartbeat before the 15-minute lease expires.
4. Append observations, root cause, patch, test, impact, and verification evidence.
5. Move through the allowed state machine; resolve only after verification.

The worker API never accepts arbitrary SQL, shell commands, or code. Production workers use a rotated secret from the deployment secret manager, not the local `.env` value.

## Reviewer Desk (`/review/`)

A separate layer where outside reviewers (CFA charterholders and others) check what Scrooner serves against the SEC
filing. It is its own Django app (`review/`) inside this cockpit. **The pipeline does not know it exists**: the desk
reads pipeline data read-only through the `warehouse` alias and keeps everything it owns (accounts, assignments,
verdicts, adjudications, additions, mapping proposals, sign-offs, audit) in the `default` database through Django
migrations (`review/migrations/`). Findings leave only as CSV exports; nothing is written back.

What a reviewer does:

- **Search any company** (ticker, name or CIK, with autocomplete) and open it. The default view is the latest 10-K (a
  picker lists every 10-K / 10-Q / 20-F in the FSN store).
- **Statements as filed**: every presented line of each statement (IS, CI, BS, EQ, CF) from the FSN store in
  presentation order, with tag, calc parent and indentation. Each period cell has three layers: the filing's own
  value (FSN), the SEC company-API value we hold (`core.fact`, ✓ / differs / missing), and our served value when the
  line maps to a served cell (`ours …`, or `in total_debt …` for a component line). The last column shows our mapping
  (`analytics.company_tag_map`: mapped / excluded / unmapped). FSN dates are month ends; they are matched to real
  period ends on the nearest month end.
- **Check a mapping** (Correct / Wrong with the right target / Unsure) or, for lines we do not map, **propose** a
  mapping to an existing data point, a desk custom field, or a new field ("What more can be mapped" lists them with
  counts total / mapped / excluded / unmapped / proposed).
- **Served cells**: a lines × periods grid of every cell the website shows (`cell_display_state` = `SHOWN_VALUE`)
  and a walk-through ("Start / continue") that goes cell by cell. The cell screen shows our value (full units and the
  filer's scale), its FSN position with neighbouring lines, the printed face sample, the pipeline's checks and
  verdict (hidden from reviewers by default, to avoid anchoring), and EDGAR / R-page / viewer links built from CIK +
  accession (the desk never fetches sec.gov). Verdict: Correct / Wrong (reason, right value as Decimal, location) /
  Unsure / Can't verify; shortcuts C W U X, Enter, N.
- **Reviewer additions** for values absent from FSN (a missing line or a missing period on a line we show), with
  accession, location, scale and unit; marked "reviewer-added, not in pipeline".
- **Bulk verify** on the statements view: "✓ Column matches" (every served value of one filing column) and "✓ All years"
  (every served year of one line) open a confirm dialog with the count and the cells left out (in an open sample batch,
  already Wrong, no FSN position, FSN ≠ SEC, ours ≠ filing). Each covered cell gets its own Correct verdict tagged with a
  `BulkAction` row; Wrong stays per cell. On a blind double-review company only its assigned reviewers may bulk.
- **Disagreements first**: where filing, SEC and ours agree a cell shows one number with ✓; a summary bar counts lines that
  differ, unmapped lines and unreviewed served cells, and the line filter defaults to "differs" when any line differs.
- **Path to done**: a data points × years grid of every served cell, coloured by state (`outcomes.bucket_of`, the same
  counts as the lead sign-off). The home page starts with "Continue where you left off" and your open items.
- Every desk record is append-only (an edit is a new row that supersedes the old one; only its author can revise
  it). Wrong verdicts, double-review disagreements, additions, proposals and Wrong mappings go to the **lead queue**.
  A lead **signs off** a company once every served cell is final; the sign-off records a sha256 of the exact served
  population, so a later pipeline change shows the sign-off as stale.
- Secondary: **sample batches** (stratified random sample of served cells by company / statement / grain / pipeline
  verdict, proportional allocation, stored seed + population sha, a share double-reviewed blind), **dashboard**
  (error rate with 95% Wilson and exact Clopper-Pearson upper bounds in Decimal, by company / statement / reason,
  throughput, agreement and Cohen's κ, pipeline-vs-human confusion table), **exports** `wrong_values.csv`,
  `additions.csv`, `mapping_proposals.csv`, and the **audit log**.

Roles are Django groups created by migration `review/0002`: **Reviewer** (`review.review_cells`), **Lead reviewer**
(+ `lead_review`, `export_findings`), **Admin** (+ `admin_desk`). Desk users are never `is_staff`; the
`review.middleware.DeskUserBoundaryMiddleware` sends them to `/review/` from any cockpit or `/admin/` URL, and every
cockpit view stays `staff_member_required`.

### Run locally

```bash
cd apps/admin
uv sync
DJANGO_DEBUG=true uv run python manage.py migrate
DJANGO_DEBUG=true uv run python manage.py createsuperuser   # then add yourself to the "Admin" group in /admin/, or:
DJANGO_DEBUG=true uv run python manage.py shell -c "from django.contrib.auth.models import Group, User; User.objects.get(username='you').groups.add(Group.objects.get(name='Admin'))"
./scripts/run_local.sh            # reads ../../pipeline/.env for the read-only warehouse URL
# from a git worktree, point at the main checkout's env file without copying it:
PIPELINE_ENV_FILE=/path/to/main/checkout/pipeline/.env ./scripts/run_local.sh
```

Open http://localhost:8100/review/login/. Locally, invitation emails print to the server console (console backend).

Django keeps a database connection per thread, and `runserver` starts a new thread for every request, so each page
pays a fresh warehouse connect. `python manage.py runserver --nothreading 127.0.0.1:8100` serves on one thread and
keeps one warm warehouse connection (with `WAREHOUSE_CONN_MAX_AGE`, default 60 s; health checks are on).

### Onboarding a reviewer

1. An Admin opens **People** (`/review/people/`), enters the email, name and role, and sends the invitation.
2. The person receives a one-time set-password link (`/review/invite/<uid>/<token>/`, valid
   `REVIEW_INVITE_TIMEOUT_DAYS`, default 7; setting the password invalidates it) and lands on the desk.
3. They read the **Guide** (`/review/guide/`), search a company, or work the companies a lead assigned to them. Two
   or more reviewers assigned to one company = blind double review.

### Tests

```bash
cd apps/admin
env -u VIRTUAL_ENV -u ADMIN_DATABASE_URL -u WAREHOUSE_DATABASE_URL DJANGO_DEBUG=true uv run --frozen pytest -q
```

`tests/test_review_warehouse_pg.py` runs every warehouse query as real SQL against a throwaway database created next
to `SCROONER_TEST_DATABASE_URL` (the variable the repo CI sets for its Postgres 16 service); it is skipped when that
variable is unset. The apps/admin tests are not wired into `.github/workflows` yet.

### What production needs (not done; needs the founder)

- **A host** for this Django app (any WSGI host; `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`,
  `DJANGO_CSRF_TRUSTED_ORIGINS`, HTTPS) and `REVIEW_DESK_BASE_URL` set to its public URL (used in invitation links).
- **A hosted `default` database** for desk data (`ADMIN_DATABASE_URL`, Postgres; SQLite is local only). It holds the
  reviewers' work, so it needs backups. It should not be the pipeline database's `public`/`analytics` schemas.
- **SMTP** for invitations: `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST`, `EMAIL_PORT`,
  `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL`.
- **A read-only warehouse role** for `WAREHOUSE_DATABASE_URL` (never the service role) with `USAGE` on schemas
  `core`, `analytics`, `fsn` and `SELECT` on exactly these tables (all the desk reads; see `review/warehouse.py`):
  - `analytics.cell_display_state`, `analytics.cell_proof`, `analytics.canonical_concept`, `analytics.statement_line`,
    `analytics.display_cell_certificate`, `analytics.company_tag_map`
  - `core.company`, `core.fact`, `core.concept`, `core.unit`, `core.period`, `core.filing`
  - `fsn.filing`, `fsn.report`, `fsn.line`, `fsn.tag`, `fsn.value`, `fsn.dim`, `fsn.calc_arc`

  (The existing cockpit pages read further tables; give the desk deployment its own role if it is hosted apart from
  the cockpit.) Every desk query runs in a `READ ONLY` transaction with a local `statement_timeout` between 1 and 30
  seconds (`REVIEW_WAREHOUSE_TIMEOUT_MS`, default 25 s) and a `LIMIT`.

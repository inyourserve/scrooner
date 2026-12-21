# Scrooner Operations Cockpit + Reviewer Desk (apps/admin) production image.
#
# Build from the REPOSITORY ROOT (settings.STATICFILES_DIRS reads packages/design-system/src):
#   docker build -f apps/admin/deploy/Dockerfile -t scrooner-admin .
# apps/admin/deploy/Dockerfile.dockerignore keeps the build context to apps/admin + the design-system CSS
# (BuildKit reads <Dockerfile>.dockerignore next to the Dockerfile).
#
# Requires gunicorn in apps/admin/pyproject.toml + uv.lock (see deploy/README.md).
# Nothing secret is baked in: every secret arrives as an environment variable at run time.

ARG PYTHON_IMAGE=python:3.12.12-slim-bookworm

FROM ghcr.io/astral-sh/uv:0.12.3 AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app/apps/admin
# Dependencies first (cached layer), exactly as locked; no dev group (pytest) in the image.
COPY apps/admin/pyproject.toml apps/admin/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY apps/admin/ ./
COPY packages/design-system/src /app/packages/design-system/src
RUN uv sync --frozen --no-dev
# collectstatic needs settings to import; the throwaway key and SQLite defaults exist only in this build step.
RUN DJANGO_SECRET_KEY=build-only-collectstatic-key DJANGO_DEBUG=false \
    /app/.venv/bin/python manage.py collectstatic --noinput

FROM ${PYTHON_IMAGE} AS runtime
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_DEBUG=false \
    PORT=8000 \
    WEB_CONCURRENCY=2
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app
COPY --from=build --chown=app:app /app /app
WORKDIR /app/apps/admin
USER app
EXPOSE 8000

# /health/ is public (tests/test_foundation.py::test_health_is_public_and_identifies_the_service). The probe sends the
# first DJANGO_ALLOWED_HOSTS entry as Host and X-Forwarded-Proto: https, because SECURE_SSL_REDIRECT is on in production.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request as u; h=os.environ.get('DJANGO_ALLOWED_HOSTS','localhost').split(',')[0].strip().lstrip('.') or 'localhost'; r=u.urlopen(u.Request('http://127.0.0.1:%s/health/' % os.environ.get('PORT','8000'), headers={'Host': h, 'X-Forwarded-Proto': 'https'}), timeout=4); sys.exit(0 if r.status == 200 else 1)"]

# Small on purpose: each worker holds at most one connection per database alias (conn_max_age), and the read-only
# warehouse role allows 3 connections. WEB_CONCURRENCY (gunicorn reads it) must stay <= 2.
# --timeout 60 covers the 30 s warehouse statement ceiling. --forwarded-allow-ips='*' is safe only behind the host's proxy.
# createcachetable is idempotent: it makes the failed-login counter table (review_login_throttle) before traffic arrives.
CMD ["sh", "-c", "python manage.py createcachetable && exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT} --threads 1 --timeout 60 --graceful-timeout 30 --max-requests 1000 --max-requests-jitter 100 --forwarded-allow-ips='*' --access-logfile - --error-logfile -"]

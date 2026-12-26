import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parents[1]

DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() == "true"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "dev-only-change-before-deploy")
ALLOWED_HOSTS = [host.strip() for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if host.strip()]
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()]

if not DEBUG and SECRET_KEY == "dev-only-change-before-deploy":
    raise RuntimeError("DJANGO_SECRET_KEY must be configured outside development")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "cockpit",
    "coverage",
    "operations",
    "review",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "cockpit.middleware.RequestIdMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "review.middleware.DeskUserBoundaryMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {
        "context_processors": [
            "django.template.context_processors.request",
            "django.contrib.auth.context_processors.auth",
            "django.contrib.messages.context_processors.messages",
        ],
    },
}]

local_database = f"sqlite:///{BASE_DIR / 'admin.sqlite3'}"
DATABASES = {
    "default": dj_database_url.parse(os.getenv("ADMIN_DATABASE_URL", local_database), conn_max_age=60),
    # Health checks drop a pooler-closed connection before reuse instead of failing the request.
    "warehouse": dj_database_url.parse(os.getenv("WAREHOUSE_DATABASE_URL", local_database),
                                       conn_max_age=int(os.getenv("WAREHOUSE_CONN_MAX_AGE", "60")), conn_health_checks=True),
    # Reviewer changes -> pipeline (`review` schema, role review_desk_writer: INSERT on review.change, SELECT on the
    # three review objects). Defaults to the warehouse URL; never migrated by Django (cockpit.db_router).
    "handoff": dj_database_url.parse(os.getenv("REVIEW_HANDOFF_DATABASE_URL") or os.getenv("WAREHOUSE_DATABASE_URL", local_database),
                                     conn_max_age=int(os.getenv("REVIEW_HANDOFF_CONN_MAX_AGE", os.getenv("WAREHOUSE_CONN_MAX_AGE", "60"))),
                                     conn_health_checks=True),
}
DATABASE_ROUTERS = ["cockpit.db_router.WarehouseRouter"]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [REPO_ROOT / "packages" / "design-system" / "src"]
# Production serves hashed, compressed files (collectstatic writes staticfiles.json), so a reviewer's browser never keeps
# a stale review.js; DEBUG keeps the plain storage so tests and runserver need no collectstatic.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    }
}

LOGIN_URL = "/admin/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/admin/login/"
SESSION_COOKIE_AGE = int(os.getenv("DJANGO_SESSION_COOKIE_AGE", str(8 * 3600)))
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Strict"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else int(os.getenv("DJANGO_HSTS_SECONDS", "3600"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
X_FRAME_OPTIONS = "DENY"

# Commands are recorded and reviewed in the cockpit. A separate worker may execute
# approved commands only when this explicit production kill switch is enabled.
OPS_COMMAND_EXECUTION_ENABLED = os.getenv("OPS_COMMAND_EXECUTION_ENABLED", "false").lower() == "true"
OPS_WORKER_TOKEN = os.getenv("OPS_WORKER_TOKEN", "")
OPS_WORKER_LEASE_SECONDS = int(os.getenv("OPS_WORKER_LEASE_SECONDS", "900"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"jsonish": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "jsonish"}},
    "root": {"handlers": ["console"], "level": os.getenv("DJANGO_LOG_LEVEL", "INFO")},
}

# ---- Reviewer Desk (review app) ----------------------------------------------------------------------------------
# Outside reviewers log in at /review/login/ and are never is_staff, so the staff-only cockpit refuses them.
REVIEW_WAREHOUSE_TIMEOUT_MS = max(1000, min(int(os.getenv("REVIEW_WAREHOUSE_TIMEOUT_MS", "25000")), 30000))
# Feedback loop (founder 2026-12-25): a reviewer's change goes straight to the pipeline's proof check (review.change);
# the pipeline writes its status back (review.change_status) and the desk shows it on "My changes".
REVIEW_PUBLISH_ENABLED = os.getenv("REVIEW_PUBLISH_ENABLED", "true").lower() == "true"
# true = the old behaviour: a change is sent only after a lead adjudicates / confirms it.
REVIEW_LEAD_GATE = os.getenv("REVIEW_LEAD_GATE", "false").lower() == "true"
REVIEW_HANDOFF_TIMEOUT_MS = max(1000, min(int(os.getenv("REVIEW_HANDOFF_TIMEOUT_MS", "5000")), 30000))
REVIEW_DESK_BASE_URL = os.getenv("REVIEW_DESK_BASE_URL", "http://localhost:8100")
REVIEW_INVITE_TIMEOUT_DAYS = int(os.getenv("REVIEW_INVITE_TIMEOUT_DAYS", "7"))
PASSWORD_RESET_TIMEOUT = REVIEW_INVITE_TIMEOUT_DAYS * 24 * 3600

# Local default prints invitation emails to the console; set EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
# plus the EMAIL_* variables for a real deployment.
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "true").lower() == "true"
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Scrooner Reviewer Desk <review@localhost>")

CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "scrooner-admin"},
    # Failed-login counters live in the desk database so every gunicorn worker shares them
    # (`python manage.py createcachetable` creates the table; the test runner does it automatically).
    "login_throttle": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "review_login_throttle"},
}

# /review/login/ refuses further attempts after this many failures per client IP or per username inside the window.
REVIEW_LOGIN_MAX_FAILURES = int(os.getenv("REVIEW_LOGIN_MAX_FAILURES", "10"))
REVIEW_LOGIN_WINDOW_SECONDS = int(os.getenv("REVIEW_LOGIN_WINDOW_SECONDS", str(15 * 60)))
# Number of trusted proxies in front of gunicorn that append to X-Forwarded-For (0 = use REMOTE_ADDR). gunicorn does
# not rewrite REMOTE_ADDR, so behind a proxy every client would otherwise share the proxy's address.
REVIEW_LOGIN_TRUSTED_PROXIES = int(os.getenv("REVIEW_LOGIN_TRUSTED_PROXIES", "0"))

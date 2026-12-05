import os
import re
from pathlib import Path


def read_secret(filename: str) -> str:
    value = (Path("/run/secrets") / filename).read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError(f"Empty secret file: {filename}")
    return value


SECRET_KEY = read_secret("django_secret_key")
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
HTTP_COMPONENT = os.environ.get("VIDHARBOR_HTTP_COMPONENT", "")
ROOT_URLCONF = {
    "": "vidharbor.urls",
    "api": "vidharbor.urls_api",
    "upload": "vidharbor.urls_upload",
}[HTTP_COMPONENT]
WSGI_APPLICATION = "vidharbor.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "ru"
USE_TZ = True

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "vidharbor",
]
MIDDLEWARE = [
    "vidharbor.telemetry.RequestTelemetry",
    "django.middleware.security.SecurityMiddleware",
    "vidharbor.safety.SafetyMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
# The ingress removes the mount point before proxying. Internal routes stay at /.
PUBLIC_PATH = os.environ.get("PUBLIC_PATH", "/").rstrip("/")
if PUBLIC_PATH and not re.fullmatch(r"(/[A-Za-z0-9_-]+)+", PUBLIC_PATH):
    raise ValueError("PUBLIC_PATH must be a site-local path prefix")
if PUBLIC_PATH:
    SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = PUBLIC_PATH + "/"
    SESSION_COOKIE_NAME = "vidharbor_sessionid"
    CSRF_COOKIE_NAME = "vidharbor_csrftoken"

CSRF_FAILURE_VIEW = "vidharbor.accounts.csrf_failure"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.environ.get("SECURE_COOKIES") == "1"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{validator}"}
    for validator in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "UNAUTHENTICATED_USER": None,
}

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["DB_NAME"],
        "USER": os.environ["DB_USER"],
        "PASSWORD": read_secret("postgres_password"),
        "HOST": "db",
        "PORT": 5432,
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"connect_timeout": 2},
    }
}

if test_database := os.getenv("VIDHARBOR_TEST_DB_NAME"):
    if not test_database.startswith("vidharbor_sec002_"):
        raise ValueError("The pre-provisioned test database must be isolated")
    DATABASES["default"]["TEST"] = {"NAME": test_database}


RABBITMQ_HOST = "rabbitmq"
RABBITMQ_USER = os.environ["RABBITMQ_USER"]
RABBITMQ_PASSWORD = read_secret("rabbitmq_password")

MEDIA_ROOT = Path("/var/lib/vidharbor")
JOURNAL_ROOT = Path(os.getenv("JOURNAL_ROOT", "/var/lib/vidharbor-journal"))
DEMO_STUDIO = os.getenv("DEMO_STUDIO") == "1"
RESTORE_MODE = os.getenv("RESTORE_MODE", "0") == "1"
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8085").rstrip("/")
FFMPEG_TIMEOUT = int(os.getenv("FFMPEG_TIMEOUT", "10800"))
if not 1 <= FFMPEG_TIMEOUT <= 10800:
    raise ValueError("FFMPEG_TIMEOUT must be between 1 second and 3 hours")
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", "5368709120"))
if not 1 <= MAX_UPLOAD_BYTES <= 5 * 1024**3:
    raise ValueError("MAX_UPLOAD_BYTES must be between 1 and 5368709120")

from .telemetry import logging_config
LOGGING = logging_config()

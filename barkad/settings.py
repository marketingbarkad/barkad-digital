import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
BARKAD_DEMO = os.environ.get("BARKAD_DEMO") == "1"
DEBUG = os.environ.get("DJANGO_DEBUG") == "1"
DEMO_SECRET_KEY = "barkad-local-demo-key-not-for-production"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not BARKAD_DEMO:
        raise ImproperlyConfigured("Set DJANGO_SECRET_KEY.")
    SECRET_KEY = DEMO_SECRET_KEY
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
ROOT_URLCONF = "barkad.urls"
WSGI_APPLICATION = "barkad.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "commerce",
]
MIDDLEWARE = [
    "commerce.seo.protected_robots",
    "django.middleware.security.SecurityMiddleware", "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True,
    "DIRS": [BASE_DIR / "barkad/templates"],
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request", "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "commerce.site_options.public_context", "commerce.navigation.public_context",
    ]},
}]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3",
    "OPTIONS": {"transaction_mode": "IMMEDIATE"},
}}
if os.environ.get("BARKAD_POSTGRES_DB"):
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["BARKAD_POSTGRES_DB"],
        "USER": os.environ["BARKAD_POSTGRES_USER"],
        "PASSWORD": os.environ["BARKAD_POSTGRES_PASSWORD"],
        "HOST": os.environ.get("BARKAD_POSTGRES_HOST", "localhost"),
        "PORT": os.environ.get("BARKAD_POSTGRES_PORT", "5432"),
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "ru"
TIME_ZONE = "Asia/Bishkek"
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
LOGIN_URL = "office_login"
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024
SESSION_COOKIE_SECURE = not BARKAD_DEMO
CSRF_COOKIE_SECURE = not BARKAD_DEMO
SECURE_SSL_REDIRECT = not BARKAD_DEMO
BARKAD_1C_TOKEN = os.environ.get("BARKAD_1C_TOKEN", "")
BARKAD_ENABLE_CHECKOUT = os.environ.get("BARKAD_ENABLE_CHECKOUT") == "1"
BARKAD_REQUIRE_DELIVERY_ZONE = os.environ.get("BARKAD_REQUIRE_DELIVERY_ZONE") == "1"
BARKAD_REPORT_EMAIL_ENABLED = os.environ.get("BARKAD_REPORT_EMAIL_ENABLED") == "1"
BARKAD_REPORT_PUBLIC_ORIGIN = os.environ.get("BARKAD_REPORT_PUBLIC_ORIGIN", "").strip()
EMAIL_HOST = os.environ.get("EMAIL_HOST", "localhost")
EMAIL_PORT = os.environ.get("EMAIL_PORT", "587")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "webmaster@localhost")
BARKAD_FIREBASE_PROJECT_ID = os.environ.get("BARKAD_FIREBASE_PROJECT_ID", "")
BARKAD_SMS_PROVIDER = os.environ.get("BARKAD_SMS_PROVIDER", "nikita")
BARKAD_NIKITA_ENABLED = os.environ.get("BARKAD_NIKITA_ENABLED") == "1"
BARKAD_NIKITA_LOGIN = os.environ.get("BARKAD_NIKITA_LOGIN", "")
BARKAD_NIKITA_PASSWORD = os.environ.get("BARKAD_NIKITA_PASSWORD", "")
BARKAD_NIKITA_SENDER = os.environ.get("BARKAD_NIKITA_SENDER", "")
BARKAD_GOPAY_TEST_ENABLED = os.environ.get("BARKAD_GOPAY_TEST_ENABLED") == "1"
BARKAD_GOPAY_TEST_API_KEY = os.environ.get("BARKAD_GOPAY_TEST_API_KEY", "")
BARKAD_GOPAY_TEST_SECRET = os.environ.get("BARKAD_GOPAY_TEST_SECRET", "")
BARKAD_GOPAY_WEBHOOK_SECRET = os.environ.get("BARKAD_GOPAY_WEBHOOK_SECRET", "")

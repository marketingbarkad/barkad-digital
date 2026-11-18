SECRET_KEY = "test-only"
ROOT_URLCONF = "barkad.urls"
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
INSTALLED_APPS = ["django.contrib.auth", "django.contrib.contenttypes", "commerce"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True

import os

os.environ.setdefault("BARKAD_DEMO", "1")
from .settings import *  # noqa: F403

SECRET_KEY = "test-only-key"
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:",
    "OPTIONS": {"transaction_mode": "IMMEDIATE"},
}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

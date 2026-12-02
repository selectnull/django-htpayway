"""Run the bundled test project against the release workflow's PostgreSQL service."""

from test_project.settings import *  # noqa: F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "postgres",
        "USER": "postgres",
        # libpq reads PGHOST, PGPORT and PGPASSWORD from the environment.
    },
}

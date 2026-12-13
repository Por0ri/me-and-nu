"""Optional historical visibility clock, bounded to a local test database."""

from datetime import datetime, timezone
import os

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def local_test_database(database_url: str) -> str | None:
    """Recognize a bounded loopback test target, never a URL override/tunnel host."""
    try:
        url = make_url(database_url)
    except (ArgumentError, TypeError, ValueError):
        return None
    name = url.database or ""
    if (url.get_backend_name() != "postgresql"
            or url.host not in {"localhost", "127.0.0.1", "::1"} or url.query
            or not (name.startswith("test_") or name.endswith(("_test", "_e2e")))):
        return None
    return name


def local_content_as_of(config=None) -> datetime | None:
    """Return a UTC content-only snapshot, or None to retain the database clock.

    Archive imports use this same value as their validation/import moment.
    Authentication, sessions and other runtime deadlines must use real time.
    Recheck the boundary on use, including mutated Settings or libpq environment.
    """
    if config is None:
        from app.core.config import settings

        config = settings
    moment = getattr(config, "local_content_as_of", None)
    if moment is None:
        return None
    if any(name in os.environ for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")):
        raise ValueError(
            "LOCAL_CONTENT_AS_OF requires PGHOSTADDR, PGSERVICE and PGSERVICEFILE to be unset; "
            "ambient libpq routing is refused"
        )
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("LOCAL_CONTENT_AS_OF requires a timezone-aware ISO 8601 datetime")
    if (getattr(config, "menu_deployment_env", "") != "local"
            or getattr(config, "event_data_source", "production") not in {"local_demo", "automated_test", "imported"}
            or local_test_database(getattr(config, "database_url", "")) is None):
        raise ValueError(
            "LOCAL_CONTENT_AS_OF requires MENU_DEPLOYMENT_ENV=local, nonproduction EVENT_DATA_SOURCE "
            "and a loopback PostgreSQL database named test_*, *_test or *_e2e without URL query options"
        )
    return moment.astimezone(timezone.utc)

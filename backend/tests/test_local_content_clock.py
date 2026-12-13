"""Historical content visibility is opt-in and cannot alter runtime deadlines."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, update
from sqlalchemy.dialects import postgresql

from app.core.config import Settings, settings
from app.core.local_content_clock import local_content_as_of
from app.models import Content, ContentSlide, ContentSource
from app.repositories import (
    auth_session_repository, bookmark_repository, carousel_repository,
    content_repository, oauth_attempt_repository,
)
from app.services import feed_service
from test_carousel_api import carousel_db  # noqa: F401
from test_fe_integration_seed import memory_db  # noqa: F401


SNAPSHOT = datetime(2000, 11, 17, tzinfo=timezone.utc)
ROUTING_KEYS = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
LOCAL_CONFIG = {
    "database_url": "postgresql+psycopg://test:synthetic-clock-password@127.0.0.1/test_archive",
    "menu_deployment_env": "local",
    "event_data_source": "local_demo",
    "local_content_as_of": SNAPSHOT,
}


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.delenv(name, raising=False)
    for name in ROUTING_KEYS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "local_content_as_of", None)


def enable_snapshot(monkeypatch):
    for name, value in LOCAL_CONFIG.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(settings, "checking_carousel_test_preview_enabled", False)


@pytest.mark.parametrize("deployment", ["", "local", "checking", "main", "production"])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_blank_clock_preserves_default_and_production_behavior(deployment, value):
    config = Settings(
        _env_file=None, database_url="postgresql://production.invalid/me_nu",
        menu_deployment_env=deployment, event_data_source="production", local_content_as_of=value,
    )
    assert config.local_content_as_of is None
    assert local_content_as_of(config) is None


def test_clock_is_opt_in_and_reads_environment(monkeypatch):
    config = Settings(_env_file=None, database_url="postgresql://unused")
    assert local_content_as_of(config) is None
    monkeypatch.setenv("LOCAL_CONTENT_AS_OF", "2000-11-17T09:00:00+09:00")
    config = Settings(_env_file=None, **{k: v for k, v in LOCAL_CONFIG.items() if k != "local_content_as_of"})
    assert config.local_content_as_of == SNAPSHOT
    assert config.local_content_as_of.tzinfo is timezone.utc


@pytest.mark.parametrize("name", ROUTING_KEYS)
@pytest.mark.parametrize("value", ["", "synthetic-private-route"])
def test_snapshot_startup_rejects_ambient_routing_without_exposing_values(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **LOCAL_CONFIG)
    message = str(error.value)
    assert "LOCAL_CONTENT_AS_OF" in message and name in message
    assert "synthetic-private-route" not in message
    assert "synthetic-clock-password" not in message


@pytest.mark.parametrize("name", ROUTING_KEYS)
@pytest.mark.parametrize("value", ["", "synthetic-private-route"])
def test_snapshot_helper_rechecks_new_ambient_routing(monkeypatch, name, value):
    config = Settings(_env_file=None, **LOCAL_CONFIG)
    assert local_content_as_of(config) == SNAPSHOT
    enable_snapshot(monkeypatch)
    monkeypatch.setenv(name, value)
    for read_snapshot in (lambda: local_content_as_of(config), carousel_repository.public_content_condition):
        with pytest.raises(ValueError) as error:
            read_snapshot()
        message = str(error.value)
        assert "LOCAL_CONTENT_AS_OF" in message and name in message
        assert "synthetic-private-route" not in message
        assert "synthetic-clock-password" not in message


@pytest.mark.parametrize("name", ROUTING_KEYS)
@pytest.mark.parametrize("value", [None, "", "   "])
def test_blank_snapshot_ignores_ambient_routing(monkeypatch, name, value):
    monkeypatch.setenv(name, "synthetic-private-route")
    config = Settings(_env_file=None, **(LOCAL_CONFIG | {"local_content_as_of": value}))
    assert config.local_content_as_of is None
    assert local_content_as_of(config) is None
    assert local_content_as_of() is None
    default_config = Settings(_env_file=None, **{
        key: item for key, item in LOCAL_CONFIG.items() if key != "local_content_as_of"
    })
    assert local_content_as_of(default_config) is None


@pytest.mark.parametrize("value", [
    "2000-11-17T00:00:00Z", "2000-11-17T09:00:00+09:00", SNAPSHOT,
])
def test_explicit_timezone_is_normalized_to_utc(value):
    config = Settings(_env_file=None, **(LOCAL_CONFIG | {"local_content_as_of": value}))
    assert local_content_as_of(config) == SNAPSHOT
    assert config.local_content_as_of.tzinfo is timezone.utc


@pytest.mark.parametrize("value", [
    "2000-11-17", "2000-11-17T00:00:00", datetime(2000, 11, 17),
    "invalid", "974419200", 974419200, True,
])
def test_ambiguous_and_non_datetime_values_are_rejected(value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **(LOCAL_CONFIG | {"local_content_as_of": value}))


@pytest.mark.parametrize("override", [
    {"menu_deployment_env": ""}, {"menu_deployment_env": "main"},
    {"menu_deployment_env": "checking"}, {"menu_deployment_env": "production"},
    {"event_data_source": "production"},
    {"database_url": "postgresql://test:synthetic-clock-password@db.example.com/test_archive"},
    {"database_url": "postgresql://test:synthetic-clock-password@postgres/test_archive"},
    {"database_url": "postgresql://test:synthetic-clock-password@127.0.0.1/me_nu"},
    {"database_url": "postgresql://test:synthetic-clock-password@127.0.0.1/test_archive?hostaddr=10.0.0.1"},
    {"database_url": "postgresql://test:synthetic-clock-password@localhost/test_archive?sslmode=disable"},
    {"database_url": "postgresql:///test_archive"},
    {"database_url": "mysql://test@127.0.0.1/test_archive"},
    {"database_url": "sqlite:///:memory:"}, {"database_url": "not-a-url"},
])
def test_unsafe_snapshot_configurations_fail_without_exposing_credentials(override):
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **(LOCAL_CONFIG | override))
    assert "LOCAL_CONTENT_AS_OF" in str(error.value)
    assert "synthetic-clock-password" not in str(error.value)


@pytest.mark.parametrize("database_url", [
    "postgresql://test@localhost/test_archive", "postgresql+psycopg://test@127.0.0.1/archive_test",
    "postgresql://test@[::1]/archive_e2e",
])
@pytest.mark.parametrize("source", ["local_demo", "automated_test", "imported"])
def test_supported_local_targets_and_nonproduction_sources(database_url, source):
    config = Settings(_env_file=None, **(LOCAL_CONFIG | {"database_url": database_url, "event_data_source": source}))
    assert local_content_as_of(config) == SNAPSHOT


def test_helper_rechecks_mutated_configuration(monkeypatch):
    enable_snapshot(monkeypatch)
    assert local_content_as_of() == SNAPSHOT
    monkeypatch.setattr(settings, "event_data_source", "production")
    with pytest.raises(ValueError, match="LOCAL_CONTENT_AS_OF"):
        carousel_repository.public_content_condition()
    config = SimpleNamespace(**(LOCAL_CONFIG | {"local_content_as_of": datetime(2000, 11, 17)}))
    with pytest.raises(ValueError, match="timezone-aware"):
        local_content_as_of(config)


def test_default_query_retains_database_current_time():
    query = str(carousel_repository.public_content_condition().compile(dialect=postgresql.dialect()))
    assert query.count("now()") == 2


@pytest.mark.asyncio
async def test_snapshot_restores_original_expiry_across_public_reads(carousel_db, monkeypatch):
    expiry = SNAPSHOT + timedelta(days=1)
    carousel_db.session.execute(update(Content).where(Content.content_id == 101).values(
        feed_valid_until=expiry, published_at=SNAPSHOT,
    ))
    # With no snapshot an old, approved card is expired.
    assert await content_repository.get_public_content(carousel_db.db, 101, 1) is None
    enable_snapshot(monkeypatch)
    assert await content_repository.get_public_content(carousel_db.db, 101, 1) is not None
    assert await content_repository.get_visible_content(carousel_db.db, 101) is not None
    feed = await feed_service.get_feed(carousel_db.db, 1, 1, subtopic_id=None, cursor=None, limit=20)
    assert [card.id for section in feed.sections for card in section.contents] == [101]
    detail = await feed_service.get_content_detail(carousel_db.db, 1, 1, 101)
    assert detail.body == "독립 상세 본문" and len(detail.slides) == 3
    assert await carousel_repository.get_slide_image(carousel_db.db, 101, 1) == carousel_db.png
    saved = await bookmark_repository.list_saved_bookmarks(carousel_db.db, 1, topic_id=1, q=None, after=None, limit=20)
    assert [content.content_id for _, content in saved] == [101]
    row = carousel_db.session.get(Content, 101)
    assert row.feed_valid_until.replace(tzinfo=timezone.utc) == expiry
    assert row.judgment_status == "confirmed"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "expiry_boundary", "future_publication", "unreviewed", "pending", "hidden", "deleted",
    "missing_slide", "missing_source", "unmarked_no_deadline",
])
async def test_snapshot_keeps_visibility_and_approval_gates(carousel_db, monkeypatch, case):
    enable_snapshot(monkeypatch)
    changes = {"feed_valid_until": SNAPSHOT + timedelta(days=1), "published_at": SNAPSHOT}
    if case == "expiry_boundary": changes["feed_valid_until"] = SNAPSHOT
    elif case == "future_publication": changes["published_at"] = SNAPSHOT + timedelta(seconds=1)
    elif case == "unreviewed": changes["judgment_status"] = "needs_review"
    elif case == "pending": changes.update(status="pending_review", judgment_status="needs_review")
    elif case == "hidden": changes["status"] = "hidden"
    elif case == "deleted": changes["deleted_at"] = SNAPSHOT
    elif case == "missing_slide":
        carousel_db.session.execute(delete(ContentSlide).where(ContentSlide.content_id == 101, ContentSlide.page == 2))
    elif case == "missing_source":
        carousel_db.session.execute(delete(ContentSource).where(ContentSource.content_id == 101))
    elif case == "unmarked_no_deadline": changes["feed_valid_until"] = None
    carousel_db.session.execute(update(Content).where(Content.content_id == 101).values(**changes))
    assert await content_repository.get_public_content(carousel_db.db, 101, 1) is None
    assert await carousel_repository.get_slide_image(carousel_db.db, 101, 1) is None


@pytest.mark.asyncio
async def test_snapshot_does_not_change_session_or_oauth_time(monkeypatch):
    enable_snapshot(monkeypatch)
    before = datetime.now(timezone.utc)
    db = SimpleNamespace(add=lambda row: None, flush=AsyncMock())
    row, _ = await auth_session_repository.create_auth_session(db, user_id=None, session_state="anonymous")
    oauth_now = oauth_attempt_repository._utcnow()
    after = datetime.now(timezone.utc)
    ttl = timedelta(minutes=settings.session_expire_minutes)
    assert before <= row.created_at <= after
    assert before + ttl <= row.expires_at <= after + ttl
    assert before <= oauth_now <= after

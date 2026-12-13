"""The local bootstrap must add data without adopting destructive catalog syncs."""

from datetime import datetime, timezone

from pwdlib import PasswordHash
import pytest
from sqlalchemy import BigInteger, Integer, JSON, MetaData, create_engine, event, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.models import Entity, EntityExternalId, EntityTag, Policy, PreferenceTag, Subtopic, Topic, UserAccount
from app.seeds import menu_works, team_local as seed


MODELS = (Topic, Subtopic, Policy, UserAccount, Entity, EntityExternalId, PreferenceTag, EntityTag)
PASSWORD = "test-only-password-123"


class AsyncAdapter:
    def __init__(self, session):
        self.session = session

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)

    def add(self, row):
        self.session.add(row)

    async def flush(self):
        self.session.flush()


@pytest.fixture
def engine():
    metadata = MetaData()
    for model in MODELS:
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if isinstance(column.type, BigInteger):
                column.type = Integer()
            elif isinstance(column.type, JSONB):
                column.type, column.server_default = JSON(), None
    db_engine = create_engine("sqlite:///:memory:")

    @event.listens_for(db_engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    metadata.create_all(db_engine)
    yield db_engine
    db_engine.dispose()


@pytest.fixture
def catalog():
    return {
        "works": [menu_works.MenuWork(1, "테스트 작품", ("Test",), 2026, "SERIES", True),
                  menu_works.MenuWork(2, "Other", (), None, None, False)],
        "chips": [menu_works.Chip("genre", "action", "액션", 0, "main"),
                  menu_works.Chip("theme", "adventure", "모험", 1, "more")],
        "work_chips": {"1": {("genre", "action"), ("theme", "adventure")},
                       "2": {("genre", "action")}},
    }


@pytest.fixture(autouse=True)
def no_ambient_libpq_routing(monkeypatch):
    for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(name, raising=False)


def counts(session):
    return {model.__tablename__: session.scalar(select(func.count()).select_from(model)) for model in MODELS}


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_target_allows_explicit_loopback_test_database(host):
    seed.validate_target(f"postgresql+psycopg://user:password@{host}:55433/me_nu_team_test", "me_nu_team_test")


@pytest.mark.parametrize("url,expected", [
    ("", "me_nu_team_test"),
    ("postgresql+psycopg://u:p@localhost:55433/me_nu", "me_nu"),
    ("postgresql+psycopg://u:p@localhost:55433/main_test", "main_test"),
    ("postgresql+psycopg://u:p@localhost:55433/production_test", "production_test"),
    ("postgresql+psycopg://u:p@localhost:55433/menu_prod_test", "menu_prod_test"),
    ("postgresql+psycopg://u:p@db.example.com:55433/me_nu_team_test", "me_nu_team_test"),
    ("postgresql+psycopg://u:p@localhost:55433/me_nu_team_test?host=db.example.com", "me_nu_team_test"),
    ("postgresql+psycopg://u:p@localhost:55433/me_nu_team_test", "different_test"),
    ("postgresql://u:p@localhost:55433/me_nu_team_test", "me_nu_team_test"),
    ("sqlite:///me_nu_team_test", "me_nu_team_test"),
])
def test_target_rejects_unsafe_or_implicit_configuration(url, expected):
    with pytest.raises(seed.TeamLocalError):
        seed.validate_target(url, expected)


@pytest.mark.parametrize("authority", ["user:password@localhost", "localhost:55433",
                                       "user:password@localhost:0", "user:password@localhost:65536"])
def test_target_requires_valid_explicit_port_and_username(authority):
    with pytest.raises(seed.TeamLocalError):
        seed.validate_target(f"postgresql+psycopg://{authority}/me_nu_team_test", "me_nu_team_test")


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
def test_target_rejects_even_empty_ambient_libpq_routing(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(seed.TeamLocalError, match="routing"):
        seed.validate_target("postgresql+psycopg://user:password@localhost:55433/me_nu_team_test", "me_nu_team_test")


@pytest.mark.asyncio
async def test_dry_run_does_not_create_any_rows(engine, catalog):
    with Session(engine) as session, session.begin():
        report = await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD)
        assert report["mode"] == "dry_run"
        assert report["works"]["created"] == 2
        assert report["chips"]["links_added"] == 3
        assert all(value == 0 for value in counts(session).values())


@pytest.mark.asyncio
async def test_apply_is_idempotent_and_never_resets_password_or_nickname(engine, catalog):
    with Session(engine) as session, session.begin():
        report = await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD, apply=True)
        assert report["accounts_created"] == 1
        assert report["works"]["created"] == 2
        user = session.scalar(select(UserAccount))
        original_hash = user.hashed_password
        assert PasswordHash.recommended().verify(PASSWORD, original_hash)
        assert user.onboarding_completed_at is None
        assert user.provider_user_id is None
        user.nickname = "사용자가 변경한 이름"
        original_counts = counts(session)
    with Session(engine) as session, session.begin():
        report = await seed.seed_team_local(AsyncAdapter(session), **catalog,
                                           password="a-different-password", apply=True)
        assert report["accounts_created"] == 0
        assert report["policies_created"] == 0
        assert report["topics_created"] == report["subtopics_created"] == 0
        assert report["works"]["created"] == report["works"]["updated"] == 0
        assert report["chips"]["chips_created"] == report["chips"]["links_added"] == 0
        user = session.scalar(select(UserAccount))
        assert user.hashed_password == original_hash
        assert user.nickname == "사용자가 변경한 이름"
        assert counts(session) == original_counts
    with Session(engine) as session, session.begin():
        # Once created, reruns do not need the original secret.
        await seed.seed_team_local(AsyncAdapter(session), **catalog, password=None, apply=True)


@pytest.mark.asyncio
async def test_requires_password_before_any_writes(engine, catalog):
    with Session(engine) as session, session.begin():
        with pytest.raises(seed.TeamLocalError, match="TEAM_LOCAL_PASSWORD"):
            await seed.seed_team_local(AsyncAdapter(session), **catalog, password=None, apply=True)
        assert all(value == 0 for value in counts(session).values())


@pytest.mark.asyncio
async def test_catalog_only_needs_no_password_and_does_not_create_accounts(engine, catalog):
    with Session(engine) as session, session.begin():
        report = await seed.seed_team_local(AsyncAdapter(session), **catalog, password=None,
                                           apply=True, catalog_only=True)
        assert report["accounts_created"] == 0
        assert report["account"] == "not_touched"
        assert report["works"]["created"] == 2
        assert counts(session)["user_account"] == 0


@pytest.mark.asyncio
async def test_catalog_only_preserves_existing_accounts_even_when_not_demo_compatible(engine, catalog):
    with Session(engine) as session, session.begin():
        await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD, apply=True)
        user = session.scalar(select(UserAccount))
        user.account_status = "suspended"
        original_hash = user.hashed_password
    with Session(engine) as session, session.begin():
        report = await seed.seed_team_local(AsyncAdapter(session), **catalog, password=None,
                                           apply=True, catalog_only=True)
        user = session.scalar(select(UserAccount))
        assert user.account_status == "suspended" and user.hashed_password == original_hash
        assert report["accounts_created"] == 0
        assert counts(session)["user_account"] == 1


@pytest.mark.asyncio
async def test_preserves_existing_effective_policy(engine, catalog):
    with Session(engine) as session, session.begin():
        session.add(Policy(policy_type="terms", policy_version="custom-v2", title="팀 약관", content="사용자 작성 내용",
                           is_required=True, is_active=True, effective_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
        session.flush()
        report = await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD, apply=True)
        assert report["policies_created"] == 3
        policy = session.scalar(select(Policy).where(Policy.policy_type == "terms"))
        assert policy.content == "사용자 작성 내용"
        assert policy.policy_version == "custom-v2"


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["work", "chip", "deactivate", "link", "policy", "account"])
async def test_conflicts_stop_before_new_rows_or_overwrites(engine, catalog, conflict):
    with Session(engine) as session, session.begin():
        await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD, apply=True)
        if conflict == "work":
            session.scalar(select(Entity).where(Entity.is_active.is_(True))).name = "수정된 작품명"
        elif conflict == "chip":
            session.scalar(select(PreferenceTag).where(PreferenceTag.kind == "genre")).display_name = "수정된 태그명"
        elif conflict == "deactivate":
            topic = session.scalar(select(Topic))
            session.add(PreferenceTag(topic_id=topic.topic_id, kind="theme", code="custom", display_name="추가 태그",
                                      sort_order=99, is_active=True))
        elif conflict == "link":
            entity = session.scalar(select(Entity).where(Entity.is_active.is_(False)))
            tag = session.scalar(select(PreferenceTag).where(PreferenceTag.kind == "theme"))
            session.add(EntityTag(entity_id=entity.entity_id, tag_id=tag.tag_id, topic_id=entity.topic_id))
        elif conflict == "policy":
            session.scalar(select(Policy).where(Policy.policy_type == "terms")).content = "수정된 약관"
        else:
            session.scalar(select(UserAccount)).account_status = "suspended"
        baseline = counts(session)
    with Session(engine) as session, session.begin():
        with pytest.raises(seed.TeamLocalError):
            await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD, apply=True)
        assert counts(session) == baseline
        assert not session.dirty
        assert not session.new


@pytest.mark.asyncio
async def test_transaction_rolls_back_base_rows_if_catalog_apply_fails(engine, catalog, monkeypatch):
    original = menu_works.seed_chips

    async def fail_apply(db, chips, work_chips, *, apply=False):
        if apply:
            raise seed.TeamLocalError("Simulated catalog failure")
        return await original(db, chips, work_chips, apply=apply)

    monkeypatch.setattr(menu_works, "seed_chips", fail_apply)
    with Session(engine) as session:
        with pytest.raises(seed.TeamLocalError), session.begin():
            await seed.seed_team_local(AsyncAdapter(session), **catalog, password=PASSWORD, apply=True)
        assert all(value == 0 for value in counts(session).values())

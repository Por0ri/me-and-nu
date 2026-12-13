"""Optional debate examples preserve existing data; only in-memory SQLite is used."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import BigInteger, Column, Integer, JSON, MetaData, Table, create_engine, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import (
    Debate, DebateMember, DebateMessage, DebateNotification, DebateSide, DebateVote, DebateVoteTicket,
    DebateWork, Entity, Notification, Topic, UserAccount,
)
from app.seeds import debate_demo as seed
from app.services import debate_service


NOW = datetime(2026, 12, 13, 9, tzinfo=timezone.utc)
MODELS = (Topic, Entity, UserAccount, Notification, Debate, DebateWork, DebateVote, DebateVoteTicket,
          DebateSide, DebateMember, DebateMessage, DebateNotification)


class AsyncAdapter:
    def __init__(self, session, *, fail_after_flush=None):
        self.session = session
        self.flushes = 0
        self.fail_after_flush = fail_after_flush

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
        self.flushes += 1
        if self.flushes == self.fail_after_flush:
            raise RuntimeError("injected persistence failure")


@pytest.fixture
def database():
    metadata = MetaData()
    for model in MODELS:
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if isinstance(column.type, BigInteger):
                column.type = Integer()
            elif isinstance(column.type, JSONB):
                column.type, column.server_default = JSON(), None
    for reference in {fk.target_fullname for table in list(metadata.tables.values()) for fk in table.foreign_keys}:
        name, column = reference.split(".")
        if name not in metadata.tables:
            Table(name, metadata, Column(column, Integer, primary_key=True))
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add_all([
            Topic(topic_id=7, topic_code="anime", topic_name="애니메이션", is_active=True),
            UserAccount(user_id=41, nickname="기존회원", auth_provider="kakao", provider_user_id="synthetic-user",
                        account_status="active", onboarding_completed_at=NOW),
        ])
        session.flush()
        session.add_all([
            Entity(entity_id=517, topic_id=7, entity_type="anime", name="나루토", aliases=[], is_active=True),
            Entity(entity_id=518, topic_id=7, entity_type="anime", name="다른 작품", aliases=[], is_active=True),
            DebateVoteTicket(user_id=41, balance=1, refilled_at=NOW),
            Notification(user_id=41, notification_type="system_notice", title="기존 알림", body="보존"),
        ])
    yield engine, metadata
    engine.dispose()


@pytest.fixture(autouse=True)
def no_ambient_libpq_routing(monkeypatch):
    for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(name, raising=False)


def snapshot(session, metadata):
    return {name: session.execute(select(table).order_by(*table.primary_key.columns)).all()
            for name, table in metadata.tables.items()}


def add_example(session, example, *, changes=None, work_id=517):
    row = Debate(**(seed.new_values(example, topic_id=7, now=NOW) | (changes or {})))
    session.add(row)
    session.flush()
    if work_id is not None:
        session.add(DebateWork(debate_id=row.debate_id, entity_id=work_id, topic_id=7, position=0))
        session.flush()
    return row


@pytest.mark.asyncio
async def test_dry_run_leaves_all_existing_tables_unchanged(database):
    engine, metadata = database
    with Session(engine) as session, session.begin():
        before = snapshot(session, metadata)
        report = await seed.seed_debate_demo(AsyncAdapter(session), now=NOW)
        assert report["mode"] == "dry_run" and report["created"] == report["work_links_created"] == 3
        assert report["unchanged"] == 0
        assert all(item["debate_id"] is None for item in report["items"])
        assert snapshot(session, metadata) == before


@pytest.mark.asyncio
async def test_apply_adds_only_three_debates_and_their_work_links(database):
    engine, metadata = database
    with Session(engine) as session, session.begin():
        before = snapshot(session, metadata)
        report = await seed.seed_debate_demo(AsyncAdapter(session), apply=True, now=NOW)
        after = snapshot(session, metadata)
        assert report["created"] == 3 and report["unchanged"] == 0
        assert len(after["debate"]) == len(after["debate_work"]) == 3
        assert all(before[name] == after[name] for name in before if name not in {"debate", "debate_work"})
        rows = session.scalars(select(Debate)).all()
        assert all(row.author_user_id is None and row.vote_count == 0 and row.message_count == 0 for row in rows)
        assert all(row.side_c_label is None and row.side_d_label is None for row in rows)
        assert all(link.entity_id == 517 for link in session.scalars(select(DebateWork)))


@pytest.mark.asyncio
async def test_existing_dates_status_votes_participation_and_messages_are_never_reset(database):
    engine, metadata = database
    with Session(engine) as session, session.begin():
        await seed.seed_debate_demo(AsyncAdapter(session), apply=True, now=NOW)
        opened, voting, closed = [session.scalar(select(Debate).where(Debate.title == example.title))
                                  for example in seed.EXAMPLES]
        opened.status, opened.closes_at = "closed", NOW + timedelta(hours=1)
        opened.side_a_count, opened.message_count = 1, 1
        voting.vote_count = 1
        closed.side_a_count, closed.side_b_count = 9, 3
        session.add_all([
            DebateMember(debate_id=opened.debate_id, user_id=41, history_after_message_id=0, joined_at=NOW),
            DebateSide(debate_id=opened.debate_id, user_id=41, side="a", chosen_at=NOW, updated_at=NOW),
            DebateMessage(debate_id=opened.debate_id, user_id=41, side="a", body="보존할 실제 테스트 메시지", created_at=NOW),
            DebateVote(debate_id=voting.debate_id, user_id=41, created_at=NOW),
        ])
    with Session(engine) as session, session.begin():
        before = snapshot(session, metadata)
        for apply in (False, True):
            report = await seed.seed_debate_demo(AsyncAdapter(session), apply=apply, now=NOW + timedelta(days=30))
            assert report["created"] == report["work_links_created"] == 0 and report["unchanged"] == 3
            assert report["items"][0]["status"] == "closed"
            assert snapshot(session, metadata) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["description", "author", "side", "missing_work", "wrong_work", "duplicate"])
async def test_last_example_conflict_stops_the_complete_plan_before_any_insert(database, conflict):
    engine, metadata = database
    with Session(engine) as session, session.begin():
        changes = {"description": "기존 사용자 글"} if conflict == "description" else (
            {"author_user_id": 41} if conflict == "author" else {"side_a_label": "기존 선택지"} if conflict == "side" else {})
        add_example(session, seed.EXAMPLES[-1], changes=changes,
                    work_id=None if conflict == "missing_work" else 518 if conflict == "wrong_work" else 517)
        if conflict == "duplicate":
            add_example(session, seed.EXAMPLES[-1])
    with Session(engine) as session, session.begin():
        before = snapshot(session, metadata)
        with pytest.raises(seed.DebateDemoError) as error:
            await seed.seed_debate_demo(AsyncAdapter(session), apply=True, now=NOW)
        assert "기존 사용자 글" not in str(error.value)
        assert snapshot(session, metadata) == before


@pytest.mark.asyncio
async def test_write_failure_rolls_back_the_entire_transaction(database):
    engine, metadata = database
    with Session(engine) as session:
        before = snapshot(session, metadata)
    with pytest.raises(RuntimeError, match="injected persistence failure"):
        with Session(engine) as session, session.begin():
            await seed.seed_debate_demo(AsyncAdapter(session, fail_after_flush=2), apply=True, now=NOW)
    with Session(engine) as session:
        assert snapshot(session, metadata) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog_problem", ["inactive_topic", "inactive_work", "ambiguous_work"])
async def test_catalog_must_be_unambiguous_without_creating_or_rewriting_it(database, catalog_problem):
    engine, metadata = database
    with Session(engine) as session, session.begin():
        if catalog_problem == "inactive_topic":
            session.get(Topic, 7).is_active = False
        elif catalog_problem == "inactive_work":
            session.get(Entity, 517).is_active = False
        else:
            session.get(Entity, 518).name = "나루토"
    with Session(engine) as session, session.begin():
        before = snapshot(session, metadata)
        with pytest.raises(seed.DebateDemoError):
            await seed.seed_debate_demo(AsyncAdapter(session), apply=True, now=NOW)
        assert snapshot(session, metadata) == before


@pytest.mark.asyncio
async def test_three_examples_are_visible_in_correct_tabs_with_honest_counts(database, monkeypatch):
    engine, _ = database
    monkeypatch.setattr(debate_service, "utcnow", lambda: NOW)
    monkeypatch.setattr(settings, "debate_vote_threshold", 10)
    monkeypatch.setattr(settings, "debate_result_retention_days", 9)
    with Session(engine) as session, session.begin():
        db = AsyncAdapter(session)
        await seed.seed_debate_demo(db, apply=True, now=NOW)
        views = {}
        for status in ("open", "voting", "ended"):
            page = await debate_service.list_debates(db, 41, status=status, sort="recent", topic_id=7,
                                                     entity_id=None, q=None, cursor=None, limit=20)
            assert len(page.items) == 1
            views[status] = page.items[0]
        assert views["voting"].vote_count == 0 and views["voting"].vote_threshold == 10
        assert views["open"].member_count == views["open"].participant_count == 0
        closed = views["ended"]
        assert closed.result == "a" and closed.side_a.percent == 60 and closed.side_b.percent == 40
        assert closed.participant_count == 10 and closed.member_count == closed.message_count == 0
        assert "실제 이용 기록이 아닙니다" in closed.description
        assert all(item.author_nickname == "알 수 없음" and not item.my_vote and not item.joined for item in views.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("url,expected", [
    ("", "me_nu_team_test"),
    ("postgresql+psycopg://u:synthetic-secret@127.0.0.1:55433/me_nu", "me_nu"),
    ("postgresql+psycopg://u:synthetic-secret@remote.invalid:55433/me_nu_team_test", "me_nu_team_test"),
    ("postgresql+psycopg://u:synthetic-secret@127.0.0.1:55433/main_test", "main_test"),
    ("postgresql+psycopg://u:synthetic-secret@127.0.0.1:55433/me_nu_team_test?hostaddr=192.0.2.7", "me_nu_team_test"),
    ("postgresql+psycopg://u:synthetic-secret@127.0.0.1:55433/me_nu_team_test", "different_test"),
])
async def test_run_refuses_source_or_unsafe_targets_before_engine_creation(monkeypatch, url, expected):
    engine = Mock()
    monkeypatch.setattr(seed, "create_async_engine", engine)
    with pytest.raises(seed.TeamLocalError) as error:
        await seed.run(expected_database=expected, apply=True, database_url=url)
    assert "synthetic-secret" not in str(error.value)
    engine.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
async def test_run_refuses_ambient_routing_before_engine_creation(monkeypatch, name):
    engine = Mock()
    monkeypatch.setattr(seed, "create_async_engine", engine)
    monkeypatch.setenv(name, "")
    with pytest.raises(seed.TeamLocalError):
        await seed.run(expected_database="me_nu_team_test", database_url="postgresql+psycopg://u:p@localhost:55433/me_nu_team_test")
    engine.assert_not_called()

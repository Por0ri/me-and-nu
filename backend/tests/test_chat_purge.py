"""챗봇 대화 내역 정리 작업: 끝난 대화는 내용을 비우고, 언제 몇 번 물었는지와 토큰 수만 1년 남긴다.

일회용 SQLite(외래 키 켬)에 회원·분야·글·대화 표를 만들고 대화를 직접 넣는다. 정리 작업은 서비스 함수를 직접
부르고 커밋한다. 기준 시각은 서버 타이머가 자정 뒤 처음 도는 12/8 0시 7분 45초(한국 시각)다.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import JSON, Integer, MetaData, create_engine, event, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.jobs.purge_chat_history import run as run_job
from app.models import ChatMessage, ChatSession, ChatUnansweredQuestion, Content, Tap, Topic, UserAccount
from app.seeds.menu_works import MenuWorksError
from app.services.chat_purge_service import purge_ended_chats
from test_debate_api import MODELS, DebateSqliteSession
from test_debate_finalize import TARGET, FakeEngine, FakeSession

KST = timezone(timedelta(hours=9))


def kst(day, hour=0, minute=0, *, month=12, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=KST).astimezone(timezone.utc)


NOW = kst(8, 0, 7) + timedelta(seconds=45)
# 대화 번호: 어제 대화, 오늘 대화, 끝나는 시각이 없는 옛 대화(어제 전에 만듦 / 오늘 만듦),
# 마지막 질문이 1년 지난 대화, 한 번도 묻지 않고 1년 지난 대화, 1년이 안 된 기록
YESTERDAY, TODAY, LEGACY, LEGACY_TODAY, YEAR_OLD, NEVER_ASKED, KEPT_RECORD = 1, 2, 3, 4, 5, 6, 7


@pytest.fixture
def engine():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def use_explicit_transactions(connection, _):
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(engine, "begin")
    def begin_transaction(connection):
        connection.exec_driver_sql("BEGIN")

    # 토론 시험과 같은 표 묶음(회원·분야·글과 그 부모 표)에 대화 표를 더한다.
    metadata = MetaData()
    for model in (*MODELS, ChatSession, ChatMessage, ChatUnansweredQuestion):
        table = model.__table__.to_metadata(metadata)
        for column in table.primary_key.columns:
            if len(table.primary_key.columns) == 1 and isinstance(column.type, Integer):
                column.type = Integer()
    metadata.tables["creator_channel"].c.style_card.type = JSON()
    metadata.tables["entity"].c.aliases.type = JSON()
    metadata.tables["entity"].c.aliases.server_default = None  # '[]'::jsonb 는 PostgreSQL 문법이라 뺀다
    metadata.tables["debate_search_log"].c.matched_entity_ids.type = JSON()
    metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Topic(topic_id=1, topic_code="anime", topic_name="애니메이션", is_active=True),
            UserAccount(user_id=1, nickname="대화회원", auth_provider="kakao", provider_user_id="chat-purge-1"),
        ])
        db.flush()
        db.add_all([
            Tap(tap_id=1, user_id=1, topic_id=1),
            Content(content_id=1, topic_id=1, title="보던 글", status="active", production_type="human"),
        ])
        db.flush()
        chat(db, YESTERDAY, created=kst(7, 21), expires=kst(8))
        chat(db, TODAY, created=kst(8, 0, 3), expires=kst(9))
        chat(db, LEGACY, created=kst(30, 10, month=11), expires=None, last=kst(7, 23))
        chat(db, LEGACY_TODAY, created=kst(8, 0, 1), expires=None)
        chat(db, YEAR_OLD, created=kst(6, 10, year=2025), expires=kst(7, year=2025), cleared=True)
        chat(db, NEVER_ASKED, created=kst(6, 10, year=2025), expires=kst(7, year=2025), asked=False)
        chat(db, KEPT_RECORD, created=kst(9, 10, year=2025), expires=kst(10, year=2025), cleared=True)
        db.commit()
    yield engine
    engine.dispose()


def chat(db, session_id, *, created, expires, last=None, cleared=False, asked=True):
    """질문 하나와 답 하나가 있는 대화. 질문은 못 답한 질문으로도 남긴다. cleared=True면 이미 비운 대화."""
    last = last or created
    db.add(ChatSession(
        chat_session_id=session_id, user_id=1, tap_id=1, anchor_content_id=None if cleared or not asked else 1,
        session_title=None if cleared or not asked else f"대화 {session_id} 첫 질문", status="active",
        created_at=created, expires_at=expires, last_message_at=last if asked else None,
    ))
    db.flush()
    if not asked:
        return
    db.add_all([
        ChatMessage(
            chat_message_id=session_id * 10 + 1, chat_session_id=session_id, sender_role="user",
            message_body="" if cleared else f"대화 {session_id} 질문", selected_text=None if cleared else "고른 문장",
            token_count=12, written_at=last,
        ),
        ChatMessage(
            chat_message_id=session_id * 10 + 2, chat_session_id=session_id, sender_role="assistant",
            message_body="" if cleared else f"대화 {session_id} 답", result_type="answer",
            notices=[{"code": "TEST_NOTICE"}], token_count=345, written_at=last,
            **({} if cleared else {"answer_sources": [{"contentId": 1}]}),
        ),
    ])
    db.flush()
    db.add(ChatUnansweredQuestion(chat_message_id=session_id * 10 + 1, topic_id=1, reason="no_evidence", created_at=last))


def purge(engine, *, apply=True, now=NOW):
    async def scenario():
        with Session(engine, expire_on_commit=False) as session:
            db = DebateSqliteSession(session, SimpleNamespace(enabled=False, answers_insert=False))
            report = await purge_ended_chats(db, apply=apply, now=now)
            await (db.commit() if apply else db.rollback())
            return report

    return asyncio.run(scenario())


def snapshot(engine):
    with Session(engine) as db:
        return SimpleNamespace(
            sessions={row.chat_session_id: row for row in db.scalars(select(ChatSession))},
            messages={row.chat_message_id: row for row in db.scalars(select(ChatMessage))},
            unanswered=sorted(db.scalars(select(ChatUnansweredQuestion.chat_message_id))),
            # JSON null 과 SQL NULL 은 읽으면 둘 다 None 이라서 SQL 로 센다.
            sql_null_sources=set(db.scalars(select(ChatMessage.chat_message_id).where(ChatMessage.answer_sources.is_(None)))),
        )


def contents(state, session_id):
    session = state.sessions[session_id]
    messages = [state.messages[session_id * 10 + 1], state.messages[session_id * 10 + 2]]
    return (session.session_title, session.anchor_content_id,
            [(row.message_body, row.selected_text, row.answer_sources) for row in messages])


def records(state, session_id):
    session = state.sessions[session_id]
    messages = [state.messages[session_id * 10 + 1], state.messages[session_id * 10 + 2]]
    return (session.status, session.created_at, session.expires_at, session.last_message_at,
            [(row.sender_role, row.written_at, row.token_count, row.result_type, row.notices) for row in messages])


def test_preview_counts_ended_chats_and_changes_nothing(engine):
    before = snapshot(engine)
    report = purge(engine, apply=False)
    assert report == {"mode": "dry_run", "record_retention_days": 365,
                      "cleared_messages": 4, "cleared_sessions": 2, "deleted_sessions": 2}
    after = snapshot(engine)
    for session_id in (YESTERDAY, TODAY, LEGACY, LEGACY_TODAY):
        assert contents(after, session_id) == contents(before, session_id)
    assert set(after.sessions) == set(before.sessions) and after.unanswered == before.unanswered


def test_ended_chats_lose_their_words_but_keep_when_and_how_much(engine):
    before = snapshot(engine)
    assert purge(engine) == {"mode": "apply", "record_retention_days": 365,
                             "cleared_messages": 4, "cleared_sessions": 2, "deleted_sessions": 2}
    after = snapshot(engine)
    for session_id in (YESTERDAY, LEGACY):  # 자정에 끝난 대화와, 어제 전에 만든 옛 대화
        assert contents(after, session_id) == (None, None, [("", None, None), ("", None, None)])
        assert {session_id * 10 + 1, session_id * 10 + 2} <= after.sql_null_sources  # JSON null 이 아니라 SQL NULL
        assert records(after, session_id) == records(before, session_id)  # 하루 질문 수·토큰 수 계산은 그대로
    for session_id in (TODAY, LEGACY_TODAY):  # 오늘 대화는 다시 열면 그대로 보여야 한다
        assert contents(after, session_id) == contents(before, session_id)
        assert contents(after, session_id)[0] is not None
    # 못 답한 질문은 분야·이유만 남는다 (원문은 메시지와 함께 비워졌다).
    assert after.unanswered == [11, 21, 31, 41, 71]


def test_chats_whose_last_question_is_over_a_year_old_are_deleted_with_their_messages(engine):
    purge(engine)
    after = snapshot(engine)
    assert YEAR_OLD not in after.sessions and NEVER_ASKED not in after.sessions  # 묻지 않은 대화는 만든 날로 센다
    assert not {51, 52} & set(after.messages)  # 메시지와 못 답한 질문 기록은 외래 키로 함께 지워진다
    assert 51 not in after.unanswered
    assert KEPT_RECORD in after.sessions and {71, 72} <= set(after.messages)  # 1년이 안 된 기록은 남는다


def test_repeat_runs_change_nothing_and_a_late_answer_is_cleared_next_hour(engine):
    purge(engine)
    assert purge(engine) == {"mode": "apply", "record_retention_days": 365,
                             "cleared_messages": 0, "cleared_sessions": 0, "deleted_sessions": 0}
    # 자정 직전에 물은 질문의 답이 자정을 넘겨 저장됐다.
    with Session(engine) as db, db.begin():
        db.execute(update(ChatMessage).where(ChatMessage.chat_message_id == YESTERDAY * 10 + 2)
                   .values(message_body="늦게 저장된 답", answer_sources=[{"contentId": 1}]))
    report = purge(engine, now=NOW + timedelta(hours=1))
    assert (report["cleared_messages"], report["cleared_sessions"], report["deleted_sessions"]) == (1, 0, 0)
    assert contents(snapshot(engine), YESTERDAY)[2][1] == ("", None, None)


def test_todays_chats_are_cleared_after_the_next_midnight(engine):
    purge(engine)
    report = purge(engine, now=kst(9, 0, 7) + timedelta(seconds=45))
    assert (report["cleared_messages"], report["cleared_sessions"]) == (4, 2)  # 오늘 대화와 오늘 만든 옛 대화
    after = snapshot(engine)
    for session_id in (TODAY, LEGACY_TODAY):
        assert contents(after, session_id) == (None, None, [("", None, None), ("", None, None)])


# ---------- 서버 타이머가 부르는 명령 ----------

@pytest.mark.parametrize("database_url", ["sqlite://", "postgresql+psycopg://user:secret@localhost/other_database"])
def test_job_refuses_a_database_that_is_not_the_one_named(database_url):
    with pytest.raises(MenuWorksError):
        asyncio.run(run_job(expected_database="me_nu_checking", apply=False, database_url=database_url))


def fake_database(monkeypatch, work):
    """정리 명령(run)이 쓰는 DB 연결을 가짜로 바꾼다. 실제 DB 없이 시간 제한 장치만 본다."""
    import app.jobs.purge_chat_history as job

    engine, executed, created = FakeEngine(), [], {}

    def create_engine_(url, **options):
        created.update(url=url, **options)
        return engine

    monkeypatch.setattr(job, "create_async_engine", create_engine_)
    monkeypatch.setattr(job, "async_sessionmaker", lambda *_args, **_kwargs: (lambda: FakeSession(executed)))
    monkeypatch.setattr(job, "purge_ended_chats", work)
    return job, engine, executed, created


@pytest.mark.parametrize("apply", [False, True])
def test_job_bounds_connect_lock_and_statement_waits(monkeypatch, apply):
    async def work(db, *, apply=False):
        return {"mode": "apply" if apply else "dry_run"}

    job, engine, executed, created = fake_database(monkeypatch, work)
    report = asyncio.run(job.run(expected_database="me_nu_checking", apply=apply, database_url=TARGET))
    assert report == {"mode": "apply" if apply else "dry_run"}
    assert created["connect_args"] == {"connect_timeout": 5} and created["hide_parameters"] is True
    expected = ["SET LOCAL lock_timeout = '5s'", "SET LOCAL statement_timeout = '60s'"]
    assert executed == (expected if apply else ["SET TRANSACTION READ ONLY", *expected])  # 미리보기는 읽기 전용이 먼저
    assert engine.disposed


def test_job_gives_up_before_the_server_timer_and_still_disposes_the_engine(monkeypatch):
    import app.jobs.purge_chat_history as job

    assert job.JOB_TIMEOUT_SECONDS < 240  # deploy/main/main_chat_purge.py 가 docker 명령을 240초에 끊는다

    async def stuck(db, *, apply=False):
        await asyncio.sleep(5)

    _, engine, _, _ = fake_database(monkeypatch, stuck)
    monkeypatch.setattr(job, "JOB_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(TimeoutError):
        asyncio.run(job.run(expected_database="me_nu_checking", apply=True, database_url=TARGET))
    assert engine.disposed


def test_job_command_reports_a_timeout_without_details(monkeypatch, capsys):
    import app.jobs.purge_chat_history as job

    async def timed_out(**_kwargs):
        raise TimeoutError("secret detail")

    monkeypatch.setattr(job, "run", timed_out)
    monkeypatch.setattr(job.sys, "argv", ["purge_chat_history", "--expected-database", "me_nu_checking", "--apply"])
    with pytest.raises(SystemExit) as exit_info:
        job.main()
    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert "timed out" in captured.err and "secret" not in captured.err + captured.out

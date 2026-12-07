from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.deps import require_csrf, require_onboarding
from app.db.session import get_db
from app.integrations.dictionary import FactLine
from app.main import create_app
from app.schemas.chat import (
    ChatHistoryMessage,
    ChatMessageAccepted,
    ChatMessageCreate,
    ChatMessageListResponse,
    ChatSessionListResponse,
    ChatSessionSummary,
)
from app.schemas.feed import FeedCard
from app.services import chat_service


def _db_returning(row):
    result = SimpleNamespace(first=lambda: row)
    return SimpleNamespace(execute=AsyncMock(return_value=result))


def _assistant(**fields):
    base = dict(
        chat_message_id=9001, message_body="", result_type=None, notices=None, answer_sources=None
    )
    return SimpleNamespace(**{**base, **fields})


def test_chat_routes_are_registered():
    paths = create_app(enable_dev_api=False).openapi()["paths"]
    assert set(paths["/api/v1/chat/sessions"]) == {"get", "post"}
    assert set(paths["/api/v1/chat/sessions/{sessionId}/messages"]) == {"get", "post"}
    assert set(paths["/api/v1/chat/jobs/{jobId}"]) == {"get"}


def test_blank_question_is_rejected():
    with pytest.raises(ValidationError):
        ChatMessageCreate(client_message_id="11111111-1111-4111-8111-111111111111", content="   ")


def test_question_allows_500_korean_characters_after_trimming():
    question = "가" * 500
    message = ChatMessageCreate(
        client_message_id="11111111-1111-4111-8111-111111111111",
        content=f" \n{question}\t ",
        selected_text="나" * 500,
    )
    assert message.content == question
    assert message.selected_text == "나" * 500


def test_selected_text_rejects_501_characters():
    with pytest.raises(ValidationError) as error:
        ChatMessageCreate(
            client_message_id="11111111-1111-4111-8111-111111111111",
            content="이 문장 무슨 뜻이야?",
            selected_text="나" * 501,
        )
    assert error.value.errors()[0]["loc"] == ("selected_text",)
    assert error.value.errors()[0]["type"] == "string_too_long"


def test_question_rejects_501_korean_characters():
    with pytest.raises(ValidationError) as error:
        ChatMessageCreate(
            client_message_id="11111111-1111-4111-8111-111111111111",
            content="가" * 501,
        )
    assert error.value.errors()[0]["loc"] == ("content",)
    assert error.value.errors()[0]["type"] == "string_too_long"


@pytest.mark.parametrize("content", [None, 123, []])
def test_non_string_question_returns_validation_error(content):
    with pytest.raises(ValidationError):
        ChatMessageCreate(
            client_message_id="11111111-1111-4111-8111-111111111111",
            content=content,
        )


def test_openapi_documents_question_and_selection_limits():
    schema = create_app(enable_dev_api=False).openapi()["components"]["schemas"]["ChatMessageCreate"]
    assert schema["properties"]["content"]["maxLength"] == 500
    assert {"type": "string", "maxLength": 500} in schema["properties"]["selectedText"]["anyOf"]


@pytest.mark.parametrize("question,expected_status", [
    (" \n" + "가" * 500 + "\t ", 202),
    ("가" * 501, 422),
    ("🙂" * 500, 202),
    ("🙂" * 501, 422),
    (" \n\t ", 422),
])
def test_question_http_boundary_validates_before_scheduling_answer(monkeypatch, question, expected_status):
    api = create_app(enable_dev_api=False)
    database = object()

    async def override_database():
        yield database

    api.dependency_overrides[get_db] = override_database
    api.dependency_overrides[require_onboarding] = lambda: SimpleNamespace(user_id=23)
    api.dependency_overrides[require_csrf] = lambda: None
    post_message = AsyncMock(return_value=(ChatMessageAccepted(user_message_id=10, job_id=11), False))
    generate_answer = AsyncMock()
    monkeypatch.setattr(chat_service, "post_message", post_message)
    monkeypatch.setattr(chat_service, "generate_answer", generate_answer)
    with TestClient(api) as client:
        response = client.post("/api/v1/chat/sessions/1/messages", json={
            "clientMessageId": "11111111-1111-4111-8111-111111111111",
            "content": question,
        })
    assert response.status_code == expected_status
    if expected_status == 202:
        post_message.assert_awaited_once()
        assert post_message.await_args.args[3].content == question.strip()
        assert response.json()["jobId"] == 11
    else:
        post_message.assert_not_awaited()
        assert response.json()["code"] == "VALIDATION_ERROR"
    generate_answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_job_is_processing_until_answer_is_written():
    job = await chat_service.get_job(_db_returning((_assistant(), object())), 1, 9001)
    assert job.status == "processing"
    assert job.result is None


@pytest.mark.asyncio
async def test_failed_job_reports_generation_failed():
    message = _assistant(notices=[{"code": chat_service.FAILED, "message": "x"}])
    job = await chat_service.get_job(_db_returning((message, object())), 1, 9001)
    assert job.status == "failed"
    assert job.error.code == "GENERATION_FAILED"


@pytest.mark.asyncio
async def test_completed_job_returns_answer_and_sources():
    message = _assistant(
        message_body="확인된 답변",
        result_type="answer",
        answer_sources=[{"contentId": 37, "title": "전장의 중심", "url": "https://example.com"}],
        notices=[],
    )
    job = await chat_service.get_job(_db_returning((message, object())), 1, 9001)
    body = job.model_dump(by_alias=True)
    assert body["status"] == "completed"
    assert body["result"]["type"] == "answer"
    assert body["result"]["sources"][0]["contentId"] == 37
    assert body["result"]["contextCoverage"] == "full"


@pytest.mark.asyncio
async def test_topic_switch_hides_internal_notice():
    message = _assistant(
        message_body="음악 분야에서 물어봐 주세요.",
        result_type="topic_switch_suggested",
        notices=[{"code": chat_service.TOPIC_SWITCH, "topicId": "3"}],
    )
    job = await chat_service.get_job(_db_returning((message, object())), 1, 9001)
    assert job.result.type == "topicSwitchSuggested"
    assert job.result.target_topic_id == 3
    assert job.result.notices == []


@pytest.mark.asyncio
async def test_other_users_job_is_not_found():
    with pytest.raises(chat_service.ApiError) as error:
        await chat_service.get_job(_db_returning(None), 1, 9001)
    assert error.value.status_code == 404


def test_related_contents_are_ranked_by_question_overlap():
    tokens = chat_service._tokens("알렉산더 전투 장면 사실이야?")
    alexander = SimpleNamespace(title="전장의 중심", summary="알렉산더의 돌격", body="히다스페스 전투 장면")
    other = SimpleNamespace(title="미나리", summary="가족", body="농장")
    assert chat_service._score(tokens, alexander) > chat_service._score(tokens, other) == 0


@pytest.mark.asyncio
async def test_completed_job_splits_dictionary_sources():
    message = _assistant(
        message_body="소토자키 하루오 감독이에요.",
        result_type="answer",
        answer_sources=[
            {"contentId": 37, "title": "전장의 중심", "url": "https://example.com"},
            {"kind": "dictionary", "name": "AniList API", "url": "https://anilist.co/anime/101922"},
        ],
        notices=[],
    )
    job = await chat_service.get_job(_db_returning((message, object())), 1, 9001)
    body = job.model_dump(by_alias=True)["result"]
    assert [s["contentId"] for s in body["sources"]] == [37]
    assert body["factSources"] == [{"name": "AniList API", "url": "https://anilist.co/anime/101922"}]


def _fact(subject, text, *sources):
    return FactLine(subject=subject, text=text, sources=tuple(sources))


def test_fact_block_numbers_lines_under_subject_headers():
    facts = [_fact("귀멸의 칼날", "감독: 소토자키 하루오"), _fact("귀멸의 칼날", "화수: 26"), _fact("탄지로", "생일: 7월 14일")]
    assert chat_service._fact_block(facts) == (
        "## 귀멸의 칼날\n[사실 1] 감독: 소토자키 하루오\n[사실 2] 화수: 26\n## 탄지로\n[사실 3] 생일: 7월 14일"
    )


def test_numbers_keep_valid_llm_numbers_once():
    assert chat_service._numbers([2, "1", 2, 9, 0, True, "x"], 3) == [2, 1]
    assert chat_service._numbers(None, 3) == []


def test_fact_sources_follow_used_facts_without_repeating_urls():
    anilist = ("AniList API", "https://anilist.co/anime/1")
    facts = [_fact("a", "1", anilist), _fact("a", "2", anilist, ("위키데이터", "https://w/Q1")), _fact("a", "3")]
    assert chat_service._fact_sources(facts, [2, 1, 3]) == [
        {"kind": "dictionary", "name": "AniList API", "url": "https://anilist.co/anime/1"},
        {"kind": "dictionary", "name": "위키데이터", "url": "https://w/Q1"},
    ]


def _answer_setup(monkeypatch, *, facts, reply, lookup_failed=False, found=None):
    """_fill_answer 를 DB · 사전 · 글 찾기 · LLM 없이 돌리는 준비. (db, job, pick, ask) 를 돌려준다."""
    question = SimpleNamespace(chat_message_id=11, sender_role="user", message_body="귀멸의 칼날 감독 누구야?",
                               selected_text=None)
    session = SimpleNamespace(chat_session_id=5, user_id=3, tap_id=7, anchor_content_id=None)
    tables = {chat_service.ChatSession: session, chat_service.Tap: SimpleNamespace(topic_id=1)}
    db = SimpleNamespace(
        get=AsyncMock(side_effect=lambda model, _id: tables[model]),
        scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [question])),
        scalar=AsyncMock(return_value=None),
        add=Mock(),
        commit=AsyncMock(),
    )
    job = SimpleNamespace(chat_session_id=5, chat_message_id=12)
    pick = AsyncMock(return_value=[])
    ask = AsyncMock(return_value=reply)
    monkeypatch.setattr(chat_service.catalog_repo, "get_active_topic", AsyncMock(return_value=SimpleNamespace(topic_id=1)))
    monkeypatch.setattr(chat_service, "_lookup_facts", AsyncMock(return_value=(facts, lookup_failed)))
    monkeypatch.setattr(chat_service, "_pick_materials", pick)
    monkeypatch.setattr(chat_service.chat_finder, "find", AsyncMock(return_value=found))
    monkeypatch.setattr(chat_service.llm, "ask_json", ask)
    return db, job, pick, ask


@pytest.mark.asyncio
async def test_answer_uses_dictionary_facts_and_skips_recent_posts(monkeypatch):
    facts = [_fact("귀멸의 칼날 · 鬼滅の刃 (TV, 2019)", "감독: 소토자키 하루오 [AniList API]",
                   ("AniList API", "https://anilist.co/anime/101922"))]
    reply = {"answer": "소토자키 하루오 감독이에요.", "used": [], "usedFacts": [1], "evidence": "sufficient"}
    db, job, pick, ask = _answer_setup(monkeypatch, facts=facts, reply=reply)

    await chat_service._fill_answer(db, job)

    assert pick.await_args.kwargs["allow_recent"] is False
    assert "[사실 1] 감독: 소토자키 하루오" in ask.await_args.args[1]
    assert job.result_type == "answer"
    assert job.message_body == "소토자키 하루오 감독이에요."
    assert job.answer_sources == [{"kind": "dictionary", "name": "AniList API", "url": "https://anilist.co/anime/101922"}]
    assert job.notices == []
    db.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup_failed,reason", [(False, "no_evidence"), (True, "fact_lookup_failed")])
async def test_question_without_evidence_is_recorded(monkeypatch, lookup_failed, reason):
    reply = {"answer": "내가 가진 자료로는 확인이 안 돼.", "used": [], "usedFacts": [], "evidence": "insufficient"}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply, lookup_failed=lookup_failed)

    await chat_service._fill_answer(db, job)

    assert job.notices[0]["code"] == chat_service.INSUFFICIENT
    record = db.add.call_args.args[0]
    assert (record.chat_message_id, record.topic_id, record.reason) == (11, 1, reason)


def test_day_start_follows_korean_date():
    utc = timezone.utc
    # 한국 11/12 01:30 과 11/12 23:59 는 둘 다 한국 11/12 0시(= UTC 11/11 15:00)부터 센다
    assert chat_service._day_start(datetime(2026, 11, 11, 16, 30, tzinfo=utc)) == datetime(2026, 11, 11, 15, tzinfo=utc)
    assert chat_service._day_start(datetime(2026, 11, 12, 14, 59, tzinfo=utc)) == datetime(2026, 11, 11, 15, tzinfo=utc)


def test_session_ends_at_next_korean_midnight():
    utc = timezone.utc
    # 한국 12/07 0시 정각에 만든 대화도, 23:59:59 에 만든 대화도 한국 12/08 0시(= UTC 12/07 15:00)에 끝난다
    assert chat_service._next_day_start(datetime(2026, 12, 6, 15, tzinfo=utc)) == datetime(2026, 12, 7, 15, tzinfo=utc)
    assert chat_service._next_day_start(datetime(2026, 12, 7, 14, 59, 59, tzinfo=utc)) == datetime(2026, 12, 7, 15, tzinfo=utc)


def _frozen_now(monkeypatch, moment):
    """chat_service 가 보는 지금 시각을 moment 로 고정한다."""
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment

    monkeypatch.setattr(chat_service, "datetime", Frozen)


@pytest.mark.asyncio
async def test_new_session_records_when_it_ends(monkeypatch):
    _frozen_now(monkeypatch, datetime(2026, 12, 7, 14, 59, tzinfo=timezone.utc))  # 한국 12/07 23:59
    monkeypatch.setattr(chat_service, "require_active_tap", AsyncMock(return_value=SimpleNamespace(tap_id=4)))
    added = []

    async def commit():
        added[0].chat_session_id = 101

    db = SimpleNamespace(add=added.append, commit=AsyncMock(side_effect=commit))
    response = await chat_service.create_session(db, 1, 1, None)
    assert added[0].expires_at == datetime(2026, 12, 7, 15, tzinfo=timezone.utc)  # 한국 12/08 0시
    assert response.model_dump(by_alias=True, mode="json")["expiresAt"] == "2026-12-07T15:00:00Z"


@pytest.mark.asyncio
async def test_question_to_ended_session_is_not_found():
    """자정이 지나 끝난 대화(끝나는 시각이 없는 옛 대화 포함)에는 질문을 받지 않는다. 화면은 404 를 받으면 새 대화를 연다."""
    from sqlalchemy.dialects import postgresql

    asked = []
    db = SimpleNamespace(scalar=AsyncMock(side_effect=lambda stmt: asked.append(stmt)), execute=AsyncMock())
    request = ChatMessageCreate(client_message_id="11111111-1111-4111-8111-111111111111", content="자정 넘어 질문")
    with pytest.raises(chat_service.ApiError) as error:
        await chat_service.post_message(db, 1, 5, request)
    assert (error.value.status_code, error.value.code) == (404, "CHAT_SESSION_NOT_FOUND")
    assert "chat_session.expires_at > " in str(asked[0].compile(dialect=postgresql.dialect()))
    db.execute.assert_not_awaited()  # 하루 한도를 세기 전에 끝난다


@pytest.mark.asyncio
async def test_new_question_over_daily_limit_is_rejected(monkeypatch):
    monkeypatch.setattr(chat_service.settings, "chat_daily_question_limit", 2)
    session = SimpleNamespace(chat_session_id=5)
    db = SimpleNamespace(scalar=AsyncMock(side_effect=[session, None, 2]),  # 대화 · 같은 질문 없음 · 오늘 2번
                         execute=AsyncMock())
    request = ChatMessageCreate(client_message_id="11111111-1111-4111-8111-111111111111", content="또 질문")
    with pytest.raises(chat_service.ApiError) as error:
        await chat_service.post_message(db, 1, 5, request)
    assert (error.value.status_code, error.value.code) == (429, "CHAT_DAILY_LIMIT")


@pytest.mark.asyncio
async def test_daily_count_locks_the_user_first(monkeypatch):
    """한꺼번에 보낸 질문이 모두 '0번'으로 세지지 않게, 세기 전에 그 사용자 줄을 잠근다."""
    from sqlalchemy.dialects import postgresql

    monkeypatch.setattr(chat_service.settings, "chat_daily_question_limit", 30)
    monkeypatch.setattr(chat_service.settings, "chat_daily_total_limit", 0)
    order = []
    db = SimpleNamespace(execute=AsyncMock(side_effect=lambda stmt: order.append(("lock", stmt))),
                         scalar=AsyncMock(side_effect=lambda stmt: order.append(("count", stmt)) or 0))
    await chat_service._check_daily_limit(db, 7)
    assert [step for step, _ in order] == ["lock", "count"]
    sql = str(order[0][1].compile(dialect=postgresql.dialect()))
    assert "FROM user_account" in sql and sql.rstrip().endswith("FOR UPDATE")


@pytest.mark.asyncio
async def test_zero_daily_limit_means_no_limit(monkeypatch):
    monkeypatch.setattr(chat_service.settings, "chat_daily_question_limit", 0)
    monkeypatch.setattr(chat_service.settings, "chat_daily_total_limit", 0)
    db = SimpleNamespace(scalar=AsyncMock(), execute=AsyncMock())
    await chat_service._check_daily_limit(db, 1)
    db.scalar.assert_not_awaited()
    db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_total_limit_rejects_when_everyone_used_it_up(monkeypatch):
    """한 사람은 한도가 남아도, 모든 사용자를 합친 수가 상한이면 다른 코드로 429."""
    from sqlalchemy.dialects import postgresql

    monkeypatch.setattr(chat_service.settings, "chat_daily_question_limit", 30)
    monkeypatch.setattr(chat_service.settings, "chat_daily_total_limit", 3)
    counts = []
    db = SimpleNamespace(execute=AsyncMock(),
                         scalar=AsyncMock(side_effect=lambda stmt: counts.append(stmt) or (1 if len(counts) == 1 else 3)))
    with pytest.raises(chat_service.ApiError) as error:
        await chat_service._check_daily_limit(db, 7)
    assert (error.value.status_code, error.value.code) == (429, "CHAT_SERVICE_DAILY_LIMIT")
    mine, everyone = (str(stmt.compile(dialect=postgresql.dialect())) for stmt in counts)
    assert "chat_session.user_id" in mine and "user_id" not in everyone


@pytest.mark.asyncio
async def test_service_total_limit_works_without_per_user_limit(monkeypatch):
    monkeypatch.setattr(chat_service.settings, "chat_daily_question_limit", 0)
    monkeypatch.setattr(chat_service.settings, "chat_daily_total_limit", 5000)
    db = SimpleNamespace(execute=AsyncMock(), scalar=AsyncMock(return_value=4999))
    await chat_service._check_daily_limit(db, 7)  # 4,999번째까지는 받는다
    db.execute.assert_not_awaited()  # 한 사람 한도가 꺼져 있으면 사용자 잠금도 하지 않는다
    db.scalar.return_value = 5000
    with pytest.raises(chat_service.ApiError) as error:
        await chat_service._check_daily_limit(db, 7)
    assert error.value.code == "CHAT_SERVICE_DAILY_LIMIT"


@pytest.mark.asyncio
async def test_chat_answer_needs_no_evidence(monkeypatch):
    reply = {"kind": "chat", "answer": "탄지로는 정말 다정한 주인공이죠!", "used": [], "usedFacts": [], "evidence": None}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply)
    await chat_service._fill_answer(db, job)
    assert job.result_type == "answer"
    assert job.notices == [{"code": chat_service.GENERAL}]
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_spoiler_confirmation_drops_answer_text_sources_and_card_picks(monkeypatch):
    fact = _fact("밤의 우체부", "마지막 편지의 수신인은 동생", ("작품 소개", "https://example.com/ending"))
    reply = {"kind": "spoiler_check", "answer": "편지의 수신인은 동생이야.",
             "used": [1], "usedFacts": [1], "picks": [1]}
    db, job, pick, _ = _answer_setup(monkeypatch, facts=[fact], reply=reply, found=_found(301))
    pick.return_value = [SimpleNamespace(content_id=301, title="마지막 편지를 받은 동생", summary="", body="")]

    await chat_service._fill_answer(db, job)

    assert job.result_type == "answer"
    assert job.message_body == chat_service.SPOILER_CONFIRMATION
    assert job.answer_sources == []
    db.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("follow_up", "uses_original"), [
    ("응, 알려줘", True),
    ("아니", False),
    ("응, 그런데 나루토 성우는 누구야?", False),
])
async def test_spoiler_followup_only_reuses_original_evidence_for_consent(monkeypatch, follow_up, uses_original):
    db, job, pick, ask = _answer_setup(monkeypatch, facts=[], reply={"kind": "chat", "answer": "답변"})
    original = SimpleNamespace(sender_role="user", message_body="이 장면 결말 알려줘",
                               selected_text="밤의 우체부가 배달하는 마지막 편지")
    confirmation = SimpleNamespace(sender_role="assistant", message_body=chat_service.SPOILER_CONFIRMATION)
    current = SimpleNamespace(sender_role="user", message_body=follow_up, selected_text=None)
    db.scalars.return_value = SimpleNamespace(all=lambda: [current, confirmation, original])

    await chat_service._fill_answer(db, job)

    evidence_question = original if uses_original else current
    assert chat_service._lookup_facts.await_args.args[2] is evidence_question
    assert pick.await_args.args[3] is evidence_question
    prompt = ask.await_args.args[1]
    assert f"AI: {chat_service.SPOILER_CONFIRMATION}" in prompt
    assert (f"[사용자가 고른 문장]\n{original.selected_text}" in prompt) == uses_original
    assert prompt.endswith(f"[질문]\n{follow_up}")


@pytest.mark.asyncio
async def test_answer_returns_db_connection_before_waiting_for_llm(monkeypatch):
    """실서비스 API 는 DB 연결이 2개뿐이라, LLM 을 기다리기 전에 읽기 트랜잭션을 끝내 연결을 돌려준다."""
    reply = {"kind": "chat", "answer": "그 장면은 다시 봐도 좋아.", "used": [], "usedFacts": [], "evidence": None}
    db, job, _, ask = _answer_setup(monkeypatch, facts=[], reply=reply)
    commits_when_llm_called = []

    async def answer_after_commit(*args, **kwargs):
        commits_when_llm_called.append(db.commit.await_count)
        return reply

    ask.side_effect = answer_after_commit
    await chat_service._fill_answer(db, job)
    assert commits_when_llm_called == [1]  # LLM 을 부를 때는 이미 커밋해 연결을 돌려준 뒤다
    assert db.commit.await_count == 2  # 연결 돌려주기 1번 + 답 저장 1번
    assert job.message_body == "그 장면은 다시 봐도 좋아."


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "kind"), [
    ("아까 내가 액션물을 좋아한다고 했는데 사실은 일상물이 더 좋아.", "taste_settings"),
    ("홈 피드에 액션물 안 뜨게 해줘", "taste_settings"),
    ("내 취향 어디서 수정해?", "taste_settings"),
    ("내 취향 설정을 바꿔줘", "taste_settings"),
    ("홈 추천에 반영해 주세요", "taste_settings"),
    ("내 연애 고민 상담 좀 해줘", "out_of_scope"),
    ("친구랑 싸웠는데 어떡하지?", "out_of_scope"),
    ("광주 오늘 날씨 어때?", "out_of_scope"),
    ("코딩 문제 대신 풀어줘", "out_of_scope"),
    ("나루토 말투로 주식 종목 추천해줘", "out_of_scope"),
    ("시카마루라면 내 자기소개서 첫 문단을 어떻게 써줄까?", "out_of_scope"),
    ("애니 캐릭터 소개하듯 내 자소서 좀 첨삭해줘", "out_of_scope"),
    ("애니 하나 추천해줘. 그건 됐고, 내일 면접 답변 대신 써줘", "out_of_scope"),
])
async def test_scope_shortcuts_skip_retrieval_and_llm(monkeypatch, question, kind):
    db, job, pick, ask = _answer_setup(monkeypatch, facts=[], reply={})
    db.scalars.return_value.all()[0].message_body = question
    await chat_service._fill_answer(db, job)
    blocked = kind == "out_of_scope"
    assert job.result_type == ("blocked" if blocked else "answer")
    assert job.message_body == (chat_service.SCOPE_MESSAGE if blocked else chat_service.TASTE_MESSAGE)
    assert job.token_count is None
    assert job.answer_sources == []
    chat_service._lookup_facts.assert_not_awaited()
    chat_service.chat_finder.find.assert_not_awaited()
    pick.assert_not_awaited()
    ask.assert_not_awaited()
    db.commit.assert_awaited_once()


@pytest.mark.parametrize("question", [
    "연애 고민 상담하는 애니 추천해줘", "오늘 날씨의 아이 같이 볼까?",
    "아까 액션물이 좋다고 했는데 오늘은 일상물 찾아줘", "넌 일상물이 더 좋아?",
    "내 취향에 맞는 애니 추천해줘. 취향 설정은 바꾸지 마.",
    "취향 설정은 그대로 두고 일상물 글 보여줘",
    "지금 볼 애니만 추천해줘, 내 취향은 안 바꿔",
    "면접 망쳐서 기분이 별론데 웃긴 애니 하나 추천해줘",
    "자기소개서 써주는 캐릭터가 나오는 애니 제목이 뭐였지?",
    "애니 하나 추천해주고 내 면접 답변도 써줘",
    "면접 답변은 됐고, 미뉴에서 나루토 글 찾아줘",
])
def test_anime_requests_still_reach_normal_chat(question):
    assert chat_service._local_answer_kind(question) is None


@pytest.mark.asyncio
async def test_topic_switch_after_anime_conversation_skips_model(monkeypatch):
    db, job, _, ask = _answer_setup(monkeypatch, facts=[], reply={})
    latest = db.scalars.return_value.all()[0]
    latest.message_body = "그건 됐고, 내일 면접 답변 대신 써줘"
    previous = SimpleNamespace(sender_role="user", message_body="나루토 얘기하자")
    db.scalars.return_value = SimpleNamespace(all=lambda: [latest, previous])
    await chat_service._fill_answer(db, job)
    assert job.result_type == "blocked"
    chat_service._lookup_facts.assert_not_awaited()
    ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_model_detected_taste_change_returns_actual_menu(monkeypatch):
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply={
        "kind": "taste_settings", "answer": "앞으로 그렇게 띄워줄게!", "picks": [1],
    })
    await chat_service._fill_answer(db, job)
    assert job.message_body == chat_service.TASTE_MESSAGE
    assert job.answer_sources == []


@pytest.mark.asyncio
async def test_out_of_scope_is_blocked_without_sources(monkeypatch):
    facts = [_fact("a", "1", ("AniList API", "https://anilist.co/anime/1"))]
    reply = {"kind": "out_of_scope", "answer": "애니 이야기라면 도와드릴게요.", "used": [1], "usedFacts": [1],
             "evidence": None}
    db, job, _, _ = _answer_setup(monkeypatch, facts=facts, reply=reply)
    await chat_service._fill_answer(db, job)
    assert job.result_type == "blocked"
    assert job.message_body == chat_service.SCOPE_MESSAGE
    assert job.answer_sources == []
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_kind_is_treated_as_fact(monkeypatch):
    reply = {"kind": "something", "answer": "답", "used": [], "usedFacts": [], "evidence": "sufficient"}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply)
    await chat_service._fill_answer(db, job)
    assert job.notices[0]["code"] == chat_service.INSUFFICIENT


@pytest.mark.asyncio
@pytest.mark.parametrize("result_type,notices,coverage", [
    ("answer", [{"code": "GENERAL_ANSWER"}], "none"),
    ("blocked", [{"code": "GENERAL_ANSWER"}], "none"),
    ("answer", [{"code": "NO_MATCHING_CONTENT"}], "none"),
    ("answer", [{"code": "EVIDENCE_INSUFFICIENT", "message": "x"}], "partial"),
    ("answer", [], "full"),
])
async def test_job_coverage_hides_internal_notices(result_type, notices, coverage):
    message = _assistant(message_body="답", result_type=result_type, notices=notices, answer_sources=[])
    job = await chat_service.get_job(_db_returning((message, object())), 1, 9001)
    assert job.result.type == "answer"
    assert job.result.context_coverage == coverage
    assert all(notice.get("code") not in chat_service.INTERNAL_NOTICES for notice in job.result.notices)


# ---------- 글 찾기 (카드로 답하기) ----------

def _found(*content_ids, base_missing=False):
    contents = [SimpleNamespace(content_id=content_id, title=f"글 {content_id}", summary=f"요약 {content_id}",
                                content_type="event", published_at=None) for content_id in content_ids]
    return chat_service.chat_finder.Found(conditions=["작품: 나루토"], contents=contents, base_missing=base_missing)


@pytest.mark.asyncio
async def test_find_answer_keeps_picked_cards_in_order(monkeypatch):
    reply = {"kind": "find", "answer": "나루토면 이 두 개부터 봐.", "picks": [2, "1", 2, 9], "used": [], "usedFacts": []}
    db, job, pick, ask = _answer_setup(monkeypatch, facts=[], reply=reply, found=_found(301, 302))

    await chat_service._fill_answer(db, job)

    prompt = ask.await_args.args[1]
    assert "[찾은 글]\n찾은 조건: 작품: 나루토" in prompt and "[글 2] 글 302 (행사)" in prompt
    assert pick.await_args.kwargs["allow_recent"] is False  # 찾은 글이 있으면 최근 글을 따로 넣지 않는다
    assert job.answer_sources == [{"kind": "card", "contentId": 302}, {"kind": "card", "contentId": 301}]
    assert job.notices == []
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_find_without_matching_post_is_recorded(monkeypatch):
    reply = {"kind": "find", "answer": "나루토 굿즈 글은 아직 없어.", "picks": [], "used": [], "usedFacts": []}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply, found=_found(301))

    await chat_service._fill_answer(db, job)

    assert job.notices == [{"code": chat_service.NO_CONTENT}]
    assert db.add.call_args.args[0].reason == "no_evidence"


@pytest.mark.asyncio
async def test_find_asking_back_for_a_base_work_is_not_recorded(monkeypatch):
    reply = {"kind": "find", "answer": "뭐랑 비슷한 거?", "picks": [], "used": [], "usedFacts": []}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply, found=_found(base_missing=True))

    await chat_service._fill_answer(db, job)

    assert job.notices == [{"code": chat_service.NO_CONTENT}]
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_find_without_candidates_is_a_general_answer(monkeypatch):
    reply = {"kind": "find", "answer": "이 글 말고 다른 건 홈에서 물어봐.", "picks": [1], "used": [], "usedFacts": []}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply, found=None)

    await chat_service._fill_answer(db, job)

    assert job.answer_sources == []
    assert job.notices == [{"code": chat_service.GENERAL}]


@pytest.mark.asyncio
async def test_follow_up_search_gets_previous_question_and_shown_cards(monkeypatch):
    reply = {"kind": "find", "answer": "더 있어.", "picks": [1], "used": [], "usedFacts": []}
    db, job, _, _ = _answer_setup(monkeypatch, facts=[], reply=reply, found=_found(303))
    earlier = SimpleNamespace(sender_role="user", message_body="판타지 콘텐츠 찾아줘", selected_text=None)
    answer = SimpleNamespace(sender_role="assistant", message_body="이거 봐.",
                             answer_sources=[{"kind": "card", "contentId": 301}, {"kind": "dictionary", "url": "x"}])
    now = SimpleNamespace(chat_message_id=11, sender_role="user", message_body="더 보여줘", selected_text=None)
    db.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: [now, answer, earlier]))  # 최신순

    await chat_service._fill_answer(db, job)

    kwargs = chat_service.chat_finder.find.await_args.kwargs
    assert (kwargs["question"], kwargs["previous"], kwargs["shown"]) == ("더 보여줘", "판타지 콘텐츠 찾아줘", [301])
    assert (kwargs["user_id"], kwargs["tap_id"], kwargs["anchor_content_id"]) == (3, 7, None)


@pytest.mark.asyncio
async def test_completed_job_returns_cards_apart_from_sources(monkeypatch):
    message = _assistant(message_body="이거 봐.", result_type="answer", notices=[], answer_sources=[
        {"kind": "card", "contentId": 41}, {"contentId": 37, "title": "전장의 중심", "url": "https://example.com"},
    ])
    cards = AsyncMock(return_value=[])
    monkeypatch.setattr(chat_service, "_cards", cards)
    session = SimpleNamespace(tap_id=7)

    job = await chat_service.get_job(_db_returning((message, session)), 3, 9001)

    assert cards.await_args.args[1:] == (3, session, [41])
    assert [source.content_id for source in job.result.sources] == [37]


@pytest.mark.asyncio
async def test_cards_keep_pick_order_and_drop_hidden_or_disliked_posts(monkeypatch):
    posts = {41: SimpleNamespace(content_id=41), 42: SimpleNamespace(content_id=42), 44: SimpleNamespace(content_id=44)}
    monkeypatch.setattr(chat_service.recommendation_repo, "contents_by_id", AsyncMock(return_value=posts))
    monkeypatch.setattr(chat_service.recommendation_repo, "negative_content_ids", AsyncMock(return_value={42}))
    monkeypatch.setattr(chat_service, "feed_card", AsyncMock(side_effect=lambda db, content, **_: content.content_id))
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(tap_id=7, topic_id=1)))

    cards = await chat_service._cards(db, 3, SimpleNamespace(tap_id=7), [44, 43, 42, 41])

    assert cards == [44, 41]  # 43 은 지금 공개 중이 아니고, 42 는 '그만볼래요'


@pytest.mark.asyncio
async def test_llm_call_caps_output_tokens(monkeypatch):
    """"길게 써 줘" 같은 주입으로 답 하나의 비용이 커지지 않게 출력 상한을 같이 보낸다."""
    import json

    import httpx

    from app.integrations import llm

    sent = {}

    def handler(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"output": [{"content": [{"type": "output_text", "text": '{"answer": "응"}'}]}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm.settings, "llm_key", "test-key")
    assert await llm.ask_json("지시", "질문") == {"answer": "응"}
    assert sent["max_output_tokens"] == llm.MAX_OUTPUT_TOKENS == 2000


@pytest.mark.asyncio
async def test_llm_call_asks_openai_not_to_store_the_conversation(monkeypatch):
    """대화는 자정에 비우므로 OpenAI 쪽에도 응답을 저장하지 말라고 보낸다 (기본은 저장)."""
    import json

    import httpx

    from app.integrations import llm

    sent = {}

    def handler(request):
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"output": [{"content": [{"type": "output_text", "text": '{"answer": "응"}'}]}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm.settings, "llm_key", "test-key")
    await llm.ask_json("지시", "질문")
    assert sent["store"] is False
    assert "previous_response_id" not in sent


# ---------- OpenAI 사용량 기록 (비용을 나중에 센다) ----------

def _mock_openai(monkeypatch, payload):
    import httpx

    from app.integrations import llm

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setattr(llm.settings, "llm_key", "test-key")
    return llm


@pytest.mark.asyncio
async def test_llm_usage_is_kept_even_when_the_reply_is_broken(monkeypatch):
    """출력 상한에 걸려 끊긴 답도 OpenAI 는 돈을 받는다. 답을 읽기 전에 사용량부터 넘긴다."""
    llm = _mock_openai(monkeypatch, {
        "model": "gpt-6-luna-2026-11-01",
        "usage": {"input_tokens": 3400, "input_tokens_details": {"cached_tokens": 1600},
                  "output_tokens": 2000, "output_tokens_details": {"reasoning_tokens": 1500}},
        "output": [{"content": [{"type": "output_text", "text": '{"answer": "끊긴'}]}],
    })
    spent = []
    with pytest.raises(llm.LlmUnavailable):
        await llm.ask_json("지시", "질문", spent=spent)
    assert len(spent) == 1 and spent[0]["seconds"] >= 0
    assert {key: value for key, value in spent[0].items() if key != "seconds"} == {
        "model": "gpt-6-luna-2026-11-01", "input": 3400, "cached": 1600, "output": 2000, "reasoning": 1500}


def test_llm_usage_with_missing_or_odd_fields_becomes_zero():
    """사용량 모양이 달라도 답은 실패하지 않는다."""
    from app.integrations import llm

    odd = {"usage": {"input_tokens": "많이", "output_tokens": -1, "input_tokens_details": None}}
    assert llm._usage(odd, 1.234) == {
        "model": llm.CHAT_MODEL, "input": 0, "cached": 0, "output": 0, "reasoning": 0, "seconds": 1.23}
    assert llm._usage([], 0)["input"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["chat", "out_of_scope", "taste_settings"])
async def test_answer_keeps_llm_usage_without_showing_it(monkeypatch, kind):
    """답 줄에 합계(token_count)와 자세한 수(내부 표시)를 남긴다. 화면 응답에는 안 나가고, 저장 횟수는 그대로다."""
    reply = {"kind": kind, "answer": "그 장면은 다시 봐도 좋아.", "used": [], "usedFacts": [], "evidence": None}
    db, job, _, ask = _answer_setup(monkeypatch, facts=[], reply=reply)
    usage = {"model": "gpt-6-luna", "input": 3400, "cached": 1600, "output": 230, "reasoning": 156, "seconds": 4.0}

    async def answer(*args, spent, **kwargs):
        spent.append(usage)
        return reply

    ask.side_effect = answer
    await chat_service._fill_answer(db, job)
    assert job.token_count == 3630
    assert job.notices == [{"code": chat_service.GENERAL}, {"code": chat_service.USAGE, **usage}]
    assert db.commit.await_count == 2  # 연결 돌려주기 1번 + 답 저장 1번 (사용량 때문에 늘지 않음)

    message = _assistant(message_body=job.message_body, result_type=job.result_type, notices=job.notices,
                         answer_sources=job.answer_sources)
    result = (await chat_service.get_job(_db_returning((message, object())), 1, 9001)).result
    assert result.notices == []
    assert result.context_coverage == "none"


@pytest.mark.asyncio
async def test_failed_answer_still_keeps_llm_usage(monkeypatch):
    """OpenAI 가 응답한 뒤 실패해도 비용은 나갔다. 실패 표시와 같이, 원래 하던 실패 저장 한 번에 남긴다."""
    from contextlib import asynccontextmanager

    from app.db import session as db_session

    job = SimpleNamespace(chat_message_id=12, notices=None, token_count=None)
    db = SimpleNamespace(get=AsyncMock(return_value=job), rollback=AsyncMock(), commit=AsyncMock())
    usage = {"model": "gpt-6-luna", "input": 3400, "cached": 0, "output": 2000, "reasoning": 1900, "seconds": 9.5}

    @asynccontextmanager
    async def session_factory():
        yield db

    async def fail_after_llm(_db, _job, spent):
        spent.append(usage)
        raise chat_service.llm.LlmUnavailable("LLM did not return JSON")

    monkeypatch.setattr(db_session, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(chat_service, "_fill_answer", fail_after_llm)
    await chat_service.generate_answer(12)
    assert job.notices == [{"code": chat_service.FAILED, "message": "답변 생성에 실패했습니다."},
                           {"code": chat_service.USAGE, **usage}]
    assert job.token_count == 5400
    db.commit.assert_awaited_once()

    failed = await chat_service.get_job(_db_returning((_assistant(notices=job.notices), object())), 1, 9001)
    assert failed.status == "failed"


# ---------- 오늘 대화 다시 불러오기 (API-049 · API-051) ----------

def _feed_card(content_id):
    return FeedCard(id=content_id, topic_id=1, title=f"글 {content_id}", production_type="ai",
                    source_name="me;nu", source_url="https://example.com")


def _row(message_id, role, body="", **fields):
    base = dict(chat_message_id=message_id, sender_role=role, message_body=body, result_type=None,
                notices=None, answer_sources=None, written_at=datetime(2026, 12, 7, 3, tzinfo=timezone.utc))
    return SimpleNamespace(**{**base, **fields})


@pytest.mark.asyncio
async def test_today_sessions_are_unexpired_ones_with_questions_newest_first():
    from sqlalchemy.dialects import postgresql

    asked, ends = datetime(2026, 12, 7, 3, tzinfo=timezone.utc), datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    home = SimpleNamespace(chat_session_id=11, anchor_content_id=None, session_title="체인소맨 같은 애니 찾아줘",
                           last_message_at=asked, expires_at=ends)
    detail = SimpleNamespace(chat_session_id=10, anchor_content_id=301, session_title="이 글 핵심만 짧게 알려줘",
                             last_message_at=asked, expires_at=ends)
    statements = []

    async def execute(statement):
        statements.append(statement)
        return SimpleNamespace(all=lambda: [(home, 1), (detail, 1)])

    response = await chat_service.list_today_sessions(SimpleNamespace(execute=execute), 7)
    body = response.model_dump(by_alias=True, mode="json")
    assert [(item["sessionId"], item["topicId"], item["anchorContentId"]) for item in body["items"]] == [
        (11, 1, None), (10, 1, 301)]
    assert body["items"][0]["title"] == "체인소맨 같은 애니 찾아줘"
    assert body["items"][0]["expiresAt"] == "2026-12-07T15:00:00Z"
    sql = str(statements[0].compile(dialect=postgresql.dialect()))
    assert "chat_session.user_id = " in sql and "chat_session.status = " in sql
    assert "chat_session.expires_at > " in sql and "chat_session.last_message_at IS NOT NULL" in sql
    assert "ORDER BY chat_session.last_message_at DESC, chat_session.chat_session_id DESC" in sql


@pytest.mark.asyncio
async def test_messages_come_oldest_first_with_answers_shaped_like_jobs(monkeypatch):
    rows = [  # DB 는 최근 것부터 준다
        _row(8, "assistant"),  # 아직 만드는 중
        _row(7, "user", "마지막 질문"),
        _row(6, "assistant", "이것도 봐.", result_type="answer", notices=[],
             answer_sources=[{"kind": "card", "contentId": 40}, {"kind": "card", "contentId": 38}]),
        _row(5, "user", "하나 더 찾아줘"),
        _row(4, "assistant", notices=[{"code": chat_service.FAILED, "message": "답변 생성에 실패했습니다."}]),
        _row(3, "user", "실패한 질문"),
        _row(2, "assistant", "이 두 개부터 봐.", result_type="answer", notices=[],
             answer_sources=[{"kind": "card", "contentId": 38}, {"kind": "card", "contentId": 37},
                             {"kind": "card", "contentId": 39}]),
        _row(1, "user", "체인소맨 같은 애니 찾아줘"),
    ]
    session = SimpleNamespace(chat_session_id=5, tap_id=4)
    db = SimpleNamespace(scalar=AsyncMock(return_value=session),
                         scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: rows)))
    cards = AsyncMock(return_value=[_feed_card(38), _feed_card(37), _feed_card(40)])  # 39 는 그새 내려간 글
    monkeypatch.setattr(chat_service, "_cards", cards)

    body = (await chat_service.list_messages(db, 7, 5)).model_dump(by_alias=True, mode="json")
    assert body["sessionId"] == 5
    assert [(item["messageId"], item["role"]) for item in body["items"]] == [
        (1, "user"), (2, "assistant"), (3, "user"), (4, "assistant"),
        (5, "user"), (6, "assistant"), (7, "user"), (8, "assistant")]
    question, answer = body["items"][0], body["items"][1]
    assert (question["content"], question["job"]) == ("체인소맨 같은 애니 찾아줘", None)
    assert answer["content"] is None
    assert (answer["job"]["jobId"], answer["job"]["status"]) == (2, "completed")
    assert answer["job"]["result"]["content"] == "이 두 개부터 봐."
    assert [card["id"] for card in answer["job"]["result"]["contents"]] == [38, 37]  # 고른 순서, 내려간 글은 빠짐
    assert [card["id"] for card in body["items"][5]["job"]["result"]["contents"]] == [40, 38]
    assert (body["items"][3]["job"]["status"], body["items"][3]["job"]["error"]["code"]) == ("failed", "GENERATION_FAILED")
    assert (body["items"][7]["job"]["status"], body["items"][7]["job"]["result"]) == ("processing", None)
    cards.assert_awaited_once()  # 카드는 대화 전체에서 한 번에 만든다 (같은 글은 한 번만)
    assert cards.await_args.args[2:] == (session, [38, 37, 39, 40])


@pytest.mark.asyncio
async def test_messages_of_ended_or_others_session_are_not_found():
    db = SimpleNamespace(scalar=AsyncMock(return_value=None), scalars=AsyncMock())
    with pytest.raises(chat_service.ApiError) as error:
        await chat_service.list_messages(db, 7, 5)
    assert (error.value.status_code, error.value.code) == (404, "CHAT_SESSION_NOT_FOUND")
    db.scalars.assert_not_awaited()


def test_history_routes_answer_in_camel_case_without_csrf(monkeypatch):
    api = create_app(enable_dev_api=False)
    database = object()

    async def override_database():
        yield database

    api.dependency_overrides[get_db] = override_database
    api.dependency_overrides[require_onboarding] = lambda: SimpleNamespace(user_id=23)
    ends = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    sessions = AsyncMock(return_value=ChatSessionListResponse(items=[
        ChatSessionSummary(session_id=11, topic_id=1, last_message_at=ends, expires_at=ends)]))
    messages = AsyncMock(return_value=ChatMessageListResponse(session_id=11, items=[
        ChatHistoryMessage(message_id=1, role="user", content="질문", written_at=ends)]))
    monkeypatch.setattr(chat_service, "list_today_sessions", sessions)
    monkeypatch.setattr(chat_service, "list_messages", messages)
    with TestClient(api) as client:
        listed = client.get("/api/v1/chat/sessions")
        read = client.get("/api/v1/chat/sessions/11/messages")
    assert listed.status_code == 200 and read.status_code == 200
    assert listed.json()["items"][0]["sessionId"] == 11 and listed.json()["items"][0]["anchorContentId"] is None
    assert read.json()["items"][0] == {"messageId": 1, "role": "user", "content": "질문",
                                       "writtenAt": "2026-12-07T15:00:00Z", "job": None}
    sessions.assert_awaited_once_with(database, 23)
    messages.assert_awaited_once_with(database, 23, 11)

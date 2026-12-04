"""Session revocation must stop existing SSE delivery, including preparation races.

HTTP checks reuse the isolated SQLite fixture. Other checks exercise actual
logout, revocation and stream functions with synthetic rows; no provider calls.
"""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from app.api.deps import AuthContext
from app.api.v1.auth.router import logout
from app.api.v1.debates import router as debate_router
from app.core.config import settings
from app.core.exceptions import ApiError
from app.core.security import csrf_token_for_session, hash_token
from app.models import AuthSession
from app.repositories.auth_session_repository import create_auth_session
from app.services import debate_room_service as room
from app.services import withdrawal_service
from app.services.debate_hub import CLOSE, hub
from test_debate_api import START, DebateSqliteSession, call, debate_api  # noqa: F401
from test_debate_realtime import (  # noqa: F401
    _chat, _plan, _view, events, fast_stream, finish, open_room, open_stream, say, stream_clock,
)


def test_actual_logout_stops_its_stream_and_preserves_another_browser(debate_api, fast_stream):
    debate_id, _author, (sender, receiver) = open_room(debate_api)

    async def second_session():
        with Session(debate_api.engine, expire_on_commit=False) as session:
            db = DebateSqliteSession(session, SimpleNamespace(enabled=False, answers_insert=False))
            _, token = await create_auth_session(db, user_id=receiver.user_id, session_state="active")
            await db.commit()
            return token

    other_token = asyncio.run(second_session())
    with TestClient(debate_api.api) as browser:
        browser.cookies.set(settings.session_cookie_name, other_token)
        other = SimpleNamespace(client=browser, csrf=csrf_token_for_session(other_token), user_id=receiver.user_id)
        first_thread, first_result = open_stream(debate_api, receiver, debate_id)
        other_thread, other_result = open_stream(debate_api, other, debate_id)
        try:
            assert call(receiver, "POST", "/auth/logout").status_code == 204
            first_thread.join(5)
            assert not first_thread.is_alive()
            assert "session-expired" in first_result["response"].text
            assert other_thread.is_alive()
            assert call(receiver, "GET", f"/debates/{debate_id}/stream").status_code == 401
            assert say(sender, debate_id, "after-logout-fixture").status_code == 201
            response = finish(other_thread, other_result)
            assert "after-logout-fixture" in response.text
            assert "after-logout-fixture" not in first_result["response"].text
            assert other_token not in response.text and hash_token(other_token) not in response.text
        finally:
            hub.close_all()
            first_thread.join(5)
            other_thread.join(5)


@pytest.mark.parametrize("end", ["revoke", "expire"])
def test_session_end_drops_replay_and_queued_events(stream_clock, end):
    async def scenario():
        token_hash = hash_token("fixture-session")
        subscriber = hub.subscribe(5, 7, 3, session_token_hash=token_hash)
        plan = _plan(subscriber, replay=[_view(1, mine=False), _view(2, mine=False)], session_in=timedelta(minutes=30))
        stream = room.stream_events(plan)
        assert await anext(stream) == "retry: 3000\n\n"
        hub.publish(5, _chat(3, sender=8))
        if end == "revoke":
            hub.close_session(token_hash)
            hub.publish(5, _chat(4, sender=8))
        else:
            stream_clock.now = START + timedelta(minutes=30)
        assert [frame async for frame in stream] == ["event: session-expired\ndata: {}\n\n"]
        assert subscriber.queue.empty() and plan.replay == [] and hub.count() == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("end", ["revoke", "expire"])
def test_session_end_between_replayed_messages_stops_remaining_data(stream_clock, end):
    async def scenario():
        token_hash = hash_token("fixture-session")
        subscriber = hub.subscribe(5, 7, 3, session_token_hash=token_hash)
        stream = room.stream_events(_plan(subscriber, replay=[_view(1, mine=False), _view(2, mine=False)],
                                         session_in=timedelta(minutes=30)))
        await anext(stream)
        assert "id: 1" in await anext(stream)
        if end == "revoke":
            hub.close_session(token_hash)
        else:
            stream_clock.now = START + timedelta(minutes=30)
        assert [frame async for frame in stream] == ["event: session-expired\ndata: {}\n\n"]
        assert hub.count() == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("timing", ["before-subscribe", "during-recheck"])
def test_prepare_revalidates_after_subscribing_and_cleans_up(monkeypatch, timing):
    async def scenario():
        token_hash = hash_token("fixture-session")
        monkeypatch.setattr(room, "_open_debate", AsyncMock(return_value=SimpleNamespace(closes_at=START + timedelta(hours=1))))
        monkeypatch.setattr(room, "_member", AsyncMock(return_value=SimpleNamespace(history_after_message_id=0)))
        db = SimpleNamespace(rollback=AsyncMock())

        async def revalidate():
            assert hub.count() == 1  # The check must happen after registration.
            db.rollback.assert_awaited_once()  # Previous read transaction is gone.
            if timing == "before-subscribe":
                raise ApiError(401, "AUTH_REQUIRED", "fixture revoked session")
            hub.close_session(token_hash)

        with pytest.raises(ApiError) as caught:
            await room.prepare_stream(db, 7, 5, resume_after=None, session_expires_at=START + timedelta(hours=1),
                                      session_token_hash=token_hash, revalidate_session=revalidate)
        assert caught.value.status_code == 401 and hub.count() == 0

    asyncio.run(scenario())


def test_logout_closes_a_stream_registered_before_postgres_commit_finishes(stream_clock):
    async def scenario():
        raw = "fixture-session"
        token_hash, csrf = hash_token(raw), csrf_token_for_session(raw)
        row = AuthSession(session_token_hash=token_hash, csrf_token_hash=hash_token(csrf),
                          session_state="active", user_id=7, expires_at=START + timedelta(hours=1))
        context = AuthContext(session=row, raw_token=raw, user=SimpleNamespace(user_id=7))
        original = hub.subscribe(5, 7, 3, session_token_hash=token_hash)
        independent = hub.subscribe(5, 7, 3, session_token_hash=hash_token("other-browser"))
        registered_during_commit = []

        async def commit():
            assert original.session_revoked
            # Another request can still read the old row until this transaction
            # commits. Its own recheck may complete in this interval.
            late = hub.subscribe(6, 7, 3, session_token_hash=token_hash)
            registered_during_commit.append(late)
            assert not late.session_revoked
            hub.publish(6, _chat(1, sender=8))

        request = Request({"type": "http", "method": "POST", "path": "/api/v1/auth/logout",
                           "scheme": "http", "server": ("testserver", 80), "headers": [], "query_string": b""})
        try:
            await logout(request, Response(), SimpleNamespace(commit=AsyncMock(side_effect=commit)), context, csrf)
            late = registered_during_commit[0]
            assert late.session_revoked and original.session_revoked
            assert not independent.session_revoked
            assert late.queue.get_nowait() is CLOSE and late.queue.empty()
        finally:
            for subscriber in [original, independent, *registered_during_commit]:
                hub.unsubscribe(subscriber)

    asyncio.run(scenario())


@pytest.mark.parametrize("store_failure", [False, True])
def test_redis_logout_closes_stream_only_after_successful_store_revocation(store_failure):
    async def scenario():
        raw = "redis-fixture-session"
        token_hash, csrf = hash_token(raw), csrf_token_for_session(raw)
        row = AuthSession(session_token_hash=token_hash, csrf_token_hash=hash_token(csrf),
                          session_state="active", user_id=7, expires_at=START + timedelta(hours=1))
        subscriber = hub.subscribe(5, 7, 3, session_token_hash=token_hash)

        async def revoke(_row):
            assert not subscriber.session_revoked
            if store_failure:
                raise ApiError(503, "SESSION_STORE_UNAVAILABLE", "synthetic store failure")

        store = SimpleNamespace(revoke=AsyncMock(side_effect=revoke))
        context = AuthContext(session=row, raw_token=raw, user=SimpleNamespace(user_id=7), session_store=store)
        db = SimpleNamespace(commit=AsyncMock())
        request = Request({"type": "http", "method": "POST", "path": "/api/v1/auth/logout",
                           "scheme": "http", "server": ("testserver", 80), "headers": [], "query_string": b""})
        try:
            if store_failure:
                with pytest.raises(ApiError) as caught:
                    await logout(request, Response(), db, context, csrf)
                assert caught.value.status_code == 503
                assert not subscriber.session_revoked and row.revoked_at is None
            else:
                await logout(request, Response(), db, context, csrf)
                assert subscriber.session_revoked and row.revoked_at is not None
                assert subscriber.queue.get_nowait() is CLOSE
            db.commit.assert_not_awaited()
        finally:
            hub.unsubscribe(subscriber)

    asyncio.run(scenario())


def test_withdrawal_closes_all_sessions_only_after_account_commit(monkeypatch):
    async def scenario():
        user = SimpleNamespace(user_id=7, account_status="active", withdrawn_at=None)
        monkeypatch.setattr(withdrawal_service, "lock_user", AsyncMock(return_value=user))
        first = hub.subscribe(5, 7, 3, session_token_hash=hash_token("first-browser"))
        second = hub.subscribe(6, 7, 3, session_token_hash=hash_token("second-browser"))
        other = hub.subscribe(5, 8, 3, session_token_hash=hash_token("other-member"))

        async def commit():
            assert not first.session_revoked and not second.session_revoked

        try:
            await withdrawal_service.request_withdrawal(
                SimpleNamespace(scalar=AsyncMock(return_value=None), commit=AsyncMock(side_effect=commit)),
                user=user, session=SimpleNamespace(revoked_at=None), store=None)
            assert first.session_revoked and second.session_revoked and not other.session_revoked
        finally:
            for subscriber in (first, second, other):
                hub.unsubscribe(subscriber)

    asyncio.run(scenario())


def test_already_validated_loopback_bypass_keeps_stream_support(monkeypatch):
    async def scenario():
        user = SimpleNamespace(user_id=7, account_status="active", onboarding_completed_at=START)
        context = AuthContext(session=SimpleNamespace(expires_at=START + timedelta(hours=1)),
                              raw_token="local-fixture-bypass", user=user, is_dev_bypass=True)
        stored_session = AsyncMock()
        current_user = AsyncMock(return_value=user)
        monkeypatch.setattr(debate_router, "find_auth_session", stored_session)
        monkeypatch.setattr(debate_router, "get_user_by_id", current_user)
        plans = []

        async def prepare(db, user_id, debate_id, **kwargs):
            await kwargs["revalidate_session"]()
            subscriber = hub.subscribe(debate_id, user_id, 3, session_token_hash=kwargs["session_token_hash"])
            plan = _plan(subscriber)
            plans.append(plan)
            return plan

        monkeypatch.setattr(room, "prepare_stream", prepare)
        try:
            await debate_router.stream(5, object(), user, context, after=None, last_event_id=None)
            stored_session.assert_not_awaited()
            current_user.assert_awaited_once()
            assert plans[0].subscriber.session_token_hash == hash_token(context.raw_token)
        finally:
            for plan in plans:
                hub.unsubscribe(plan.subscriber)

    asyncio.run(scenario())

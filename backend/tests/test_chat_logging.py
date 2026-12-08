"""Synthetic provider/DB failures must not put private data in server logs."""
import json
import logging
import traceback
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.db import session as db_session
from app.integrations import llm
from app.services import chat_service


PRIVATE = "synthetic-private-marker-987654321"
DETAIL = f"Authorization: Bearer {PRIVATE}\nCookie: session={PRIVATE}\nemail={PRIVATE}@example.invalid"


@pytest.fixture
def answer_job(monkeypatch):
    job = SimpleNamespace(chat_message_id=12, notices=None, token_count=None)
    db = SimpleNamespace(get=AsyncMock(return_value=job), rollback=AsyncMock(), commit=AsyncMock())

    @asynccontextmanager
    async def session_factory():
        yield db

    monkeypatch.setattr(db_session, "AsyncSessionLocal", session_factory)
    return db, job


def _provider_failure(monkeypatch, failure):
    def handler(request):
        if failure.startswith("http_"):
            return httpx.Response(int(failure[5:]), json={"error": {"message": DETAIL}})
        if failure == "timeout":
            raise httpx.ReadTimeout(DETAIL, request=request)
        if failure == "transport":
            raise httpx.ConnectError(DETAIL, request=request)
        if failure == "response_json":
            return httpx.Response(200, content=DETAIL)
        if failure == "response_encoding":
            return httpx.Response(200, content=b'\xff' + DETAIL.encode())
        if failure == "response_shape":
            return httpx.Response(200, json=[DETAIL])
        text = {"private": PRIVATE} if failure == "output_shape" else DETAIL
        if failure == "answer_shape":
            text = json.dumps([PRIVATE])
        return httpx.Response(200, json={
            "usage": {"input_tokens": 7, "output_tokens": 3},
            "output": [{"content": [{"type": "output_text", "text": text}]}],
        })

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))
    monkeypatch.setattr(llm.settings, "llm_key", PRIVATE)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,reason,status", [
    ("http_401", "http_status", 401),
    ("http_429", "http_status", 429),
    ("http_500", "http_status", 500),
    ("timeout", "timeout", None),
    ("transport", "transport", None),
    ("response_json", "invalid_response", None),
    ("response_encoding", "invalid_response", None),
    ("response_shape", "invalid_response", None),
    ("output_shape", "invalid_response", None),
    ("answer_json", "invalid_json", None),
    ("answer_shape", "invalid_response", None),
])
async def test_provider_failures_keep_safe_diagnostics_and_failed_job(
    monkeypatch, caplog, answer_job, failure, reason, status,
):
    _provider_failure(monkeypatch, failure)
    db, job = answer_job
    with pytest.raises(llm.LlmUnavailable) as raised:
        await llm.ask_json("instructions", PRIVATE)
    assert raised.value.reason == reason
    assert raised.value.status_code == status
    assert PRIVATE not in "".join(traceback.format_exception(raised.value))
    assert PRIVATE not in repr(raised.value)

    async def fill(_db, _job, spent):
        await llm.ask_json("instructions", PRIVATE, spent=spent)

    monkeypatch.setattr(chat_service, "_fill_answer", fill)
    with caplog.at_level(logging.ERROR, logger=chat_service.__name__):
        await chat_service.generate_answer(12)

    assert PRIVATE not in caplog.text
    records = [record for record in caplog.records if record.name == chat_service.__name__]
    assert len(records) == 1
    assert records[0].exc_info is None and records[0].exc_text is None
    assert f"reason={reason} http_status={status}" in records[0].getMessage()
    assert "job=12 stage=generation" in records[0].getMessage()
    assert job.notices[0] == {"code": chat_service.FAILED, "message": "답변 생성에 실패했습니다."}
    assert PRIVATE not in json.dumps(job.notices)
    if failure in {"output_shape", "answer_json", "answer_shape"}:
        assert job.token_count == 10
        assert job.notices[1]["code"] == chat_service.USAGE
    db.rollback.assert_awaited_once()
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_unexpected_exception_chain_does_not_enter_job_log(monkeypatch, caplog, answer_job):
    async def fail(*args):
        try:
            raise ValueError(DETAIL)
        except ValueError as cause:
            raise RuntimeError(DETAIL) from cause

    monkeypatch.setattr(chat_service, "_fill_answer", fail)
    with caplog.at_level(logging.ERROR, logger=chat_service.__name__):
        await chat_service.generate_answer(12)
    assert PRIVATE not in caplog.text
    assert "error_type=RuntimeError reason=unexpected" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
    assert answer_job[1].notices[0]["code"] == chat_service.FAILED


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["enter", "get", "rollback", "refetch", "commit", "exit"])
async def test_persistence_failures_cannot_escape_with_private_exception_chain(
    monkeypatch, caplog, answer_job, stage,
):
    db, job = answer_job
    failure = RuntimeError(DETAIL)

    @asynccontextmanager
    async def session_factory():
        if stage == "enter":
            raise failure
        try:
            yield db
        finally:
            if stage == "exit":
                raise failure

    if stage == "get":
        db.get.side_effect = failure
    elif stage == "refetch":
        db.get.side_effect = [job, failure]
    elif stage in {"rollback", "commit"}:
        getattr(db, stage).side_effect = failure

    async def fail_generation(*args):
        raise ValueError(DETAIL)

    monkeypatch.setattr(db_session, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(chat_service, "_fill_answer", fail_generation)
    with caplog.at_level(logging.ERROR, logger=chat_service.__name__):
        await chat_service.generate_answer(12)
    assert PRIVATE not in caplog.text
    assert "job=12 stage=persistence error_type=RuntimeError" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_unknown_provider_diagnostics_are_not_echoed():
    error = llm.LlmUnavailable(DETAIL, status_code=PRIVATE)
    assert error.reason == "unavailable" and error.status_code is None
    assert PRIVATE not in str(error)

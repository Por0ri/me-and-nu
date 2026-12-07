"""챗봇 대화 내역 정리 작업 (docs/CHATBOT_DESIGN_AND_POLICY.md). 서버에서 매시 7분 45초에 돈다.

대화는 만든 다음 날 0시(한국 시각)에 끝난다(chat_session.expires_at). API는 그 시각부터 끝난 대화를 보여 주지 않고
질문도 받지 않는다. 이 작업은 DB에 남은 내용을 비운다. 자정 뒤 첫 실행(0시 7분 45초)이 전날 대화를 비운다.

1. 끝난 대화의 내용을 비운다: 질문·답 글, 고른 문장, 근거·카드, 대화 제목, 보던 글 번호.
   언제 몇 번 물었는지(메시지 줄과 시각), 토큰 수, 답 종류, 안내 코드, 못 답한 질문의 분야·이유는 남긴다
   (하루 질문 수 계산과 사용량 확인에 쓴다). 못 답한 질문 기록은 원문을 따로 갖지 않아서 원문도 함께 사라진다.
2. 마지막 질문이 1년 지난 대화는 통째로 지운다. 메시지와 못 답한 질문 기록은 외래 키로 함께 지워진다.

끝나는 시각이 비어 있는 옛 대화(이 작업 전에 만든 대화)는 만든 날 다음 0시에 끝난 것으로 본다.
모두 조건을 건 UPDATE·DELETE라서 여러 번 돌아도 결과가 같고, 이미 비운 줄은 다시 건드리지 않는다.
자정 직전에 물어 자정을 넘겨 저장된 답도 다음 실행이 비운다. 트랜잭션은 호출한 쪽이 맡는다.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, null, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChatMessage, ChatSession
from app.services import chat_service as core

# 내용을 비운 뒤에도 남기는 기록(언제 몇 번 물었는지, 토큰 수)을 두는 기간
RECORD_RETENTION = timedelta(days=365)


async def purge_ended_chats(db: AsyncSession, *, apply: bool = False, now: datetime | None = None) -> dict:
    """apply=False면 할 일의 개수만 센다 (미리보기). 결과에는 개수만 담는다."""
    now = now or datetime.now(timezone.utc)
    ended = or_(
        ChatSession.expires_at <= now,
        and_(ChatSession.expires_at.is_(None), ChatSession.created_at < core._day_start(now)),
    )
    messages_to_clear = and_(
        ChatMessage.chat_session_id.in_(select(ChatSession.chat_session_id).where(ended)),
        or_(
            ChatMessage.message_body != "",
            ChatMessage.selected_text.is_not(None),
            ChatMessage.answer_sources.is_not(None),
        ),
    )
    sessions_to_clear = and_(ended, or_(ChatSession.session_title.is_not(None), ChatSession.anchor_content_id.is_not(None)))
    too_old = and_(
        ended, func.coalesce(ChatSession.last_message_at, ChatSession.created_at) < now - RECORD_RETENTION
    )
    report = {"mode": "apply" if apply else "dry_run", "record_retention_days": RECORD_RETENTION.days}

    if not apply:
        async def count(model, condition) -> int:
            return await db.scalar(select(func.count()).select_from(model).where(condition))

        report["cleared_messages"] = await count(ChatMessage, messages_to_clear)
        report["cleared_sessions"] = await count(ChatSession, sessions_to_clear)
        report["deleted_sessions"] = await count(ChatSession, too_old)
        return report

    report["cleared_messages"] = (await db.execute(
        update(ChatMessage).where(messages_to_clear)
        # JSONB 칸에 None을 넣으면 JSON null이 저장되므로 null()로 SQL NULL을 넣는다.
        .values(message_body="", selected_text=None, answer_sources=null())
        .execution_options(synchronize_session=False)
    )).rowcount
    report["cleared_sessions"] = (await db.execute(
        update(ChatSession).where(sessions_to_clear)
        .values(session_title=None, anchor_content_id=None)
        .execution_options(synchronize_session=False)
    )).rowcount
    report["deleted_sessions"] = (await db.execute(
        delete(ChatSession).where(too_old).execution_options(synchronize_session=False)
    )).rowcount
    return report

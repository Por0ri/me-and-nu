"""AI 대화 (API-048 세션 생성, API-049 오늘 대화 목록, API-051 메시지 목록, API-052 질문 전송, API-053 답변 조회)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from app.schemas.common import CamelModel
from app.schemas.feed import FeedCard

AI_NOTICE = "AI가 생성한 답변입니다. 부정확한 내용이 포함될 수 있으니 출처와 근거를 확인해 주세요."


class ChatSessionCreate(CamelModel):
    topic_id: int = Field(gt=0)
    anchor_content_id: int | None = Field(default=None, gt=0)


class ChatSessionResponse(CamelModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "sessionId": 101, "topicId": 1, "anchorContentId": 301, "aiNotice": AI_NOTICE, "expiresAt": "2026-12-07T15:00:00Z"}})
    session_id: int
    topic_id: int
    anchor_content_id: int | None = None
    ai_notice: str = AI_NOTICE
    # 대화가 끝나는 때: 만든 날 다음 날 0시(한국 시각). 지나면 질문을 받지 않고 목록에서도 빠진다.
    expires_at: datetime | None = None


class ChatMessageCreate(CamelModel):
    client_message_id: uuid.UUID
    content: str = Field(max_length=500)
    selected_text: str | None = Field(default=None, max_length=500)  # 질문과 같은 상한 (프롬프트에 그대로 들어간다)

    @field_validator("content", mode="before")
    @classmethod
    def not_blank(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        value = value.strip()
        if not value:
            raise ValueError("질문을 입력해 주세요.")
        return value


class ChatMessageAccepted(CamelModel):
    user_message_id: int
    job_id: int
    status: Literal["processing"] = "processing"


class ChatSource(CamelModel):
    content_id: int
    title: str
    url: str


class ChatFactSource(CamelModel):
    """정보사전 근거: 답에 쓴 사실의 출처 이름과 근거 주소 (예: AniList API, https://anilist.co/anime/1)."""

    name: str
    url: str


class ChatJobResult(CamelModel):
    type: Literal["answer", "topicSwitchSuggested"]
    message_id: int
    content: str
    sources: list[ChatSource] = Field(default_factory=list)
    fact_sources: list[ChatFactSource] = Field(default_factory=list)
    # 글 찾기 답에서 고른 글: 홈 피드와 같은 카드 (지금 공개 중인 글만, 저장 상태는 조회 시점 값)
    contents: list[FeedCard] = Field(default_factory=list)
    notices: list[dict[str, str]] = Field(default_factory=list)
    context_coverage: Literal["full", "partial", "none"] = "full"
    target_topic_id: int | None = None


class ChatJobError(CamelModel):
    code: str
    message: str


class ChatJobResponse(CamelModel):
    job_id: int
    status: Literal["processing", "completed", "failed"]
    result: ChatJobResult | None = None
    error: ChatJobError | None = None


class ChatSessionSummary(CamelModel):
    """오늘 대화 하나 (API-049). 홈에서 연 대화는 anchorContentId 가 없다."""

    session_id: int
    topic_id: int
    anchor_content_id: int | None = None
    title: str | None = Field(default=None, description="첫 질문 앞 30자")
    last_message_at: datetime
    expires_at: datetime


class ChatSessionListResponse(CamelModel):
    items: list[ChatSessionSummary] = Field(description="마지막 질문이 최근인 순")


class ChatHistoryMessage(CamelModel):
    """대화 메시지 하나 (API-051). 질문 줄은 content 를, 답 줄은 job(API-053 과 같은 모양)을 채운다."""

    message_id: int
    role: Literal["user", "assistant"]
    content: str | None = None
    written_at: datetime
    job: ChatJobResponse | None = None


class ChatMessageListResponse(CamelModel):
    session_id: int
    items: list[ChatHistoryMessage] = Field(description="오래된 순")

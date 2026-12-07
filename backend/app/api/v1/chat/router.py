from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Path, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_csrf, require_onboarding
from app.db.session import get_db
from app.models import UserAccount
from app.schemas.chat import (
    ChatJobResponse,
    ChatMessageAccepted,
    ChatMessageCreate,
    ChatMessageListResponse,
    ChatSessionCreate,
    ChatSessionListResponse,
    ChatSessionResponse,
)
from app.schemas.common import COMMON_ERRORS, ErrorResponse
from app.services import chat_service

router = APIRouter(prefix="/chat", tags=["AI 대화"])


@router.post(
    "/sessions",
    status_code=status.HTTP_201_CREATED,
    response_model=ChatSessionResponse,
    summary="AI 대화 생성 (API-048)",
    description="현재 분야의 AI 대화를 만듭니다. 콘텐츠 상세에서 시작하면 anchorContentId를 보냅니다. "
                "대화는 만든 날 다음 날 0시(한국 시각, expiresAt)에 끝나며, 그 뒤에는 질문을 받지 않습니다.",
    responses={**COMMON_ERRORS, 422: {"model": ErrorResponse, "description": "CHAT_TOPIC_MISMATCH"}},
)
async def create_chat_session(
    request: ChatSessionCreate,
    current_user: Annotated[UserAccount, Depends(require_onboarding)],
    _: Annotated[None, Depends(require_csrf)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ChatSessionResponse:
    return await chat_service.create_session(
        db, current_user.user_id, request.topic_id, request.anchor_content_id
    )


@router.get(
    "/sessions",
    response_model=ChatSessionListResponse,
    summary="내 오늘 AI 대화 목록 (API-049)",
    description="아직 끝나지 않은 내 대화 중 질문이 하나라도 있는 것을 마지막 질문이 최근인 순으로 줍니다. "
                "대화는 만든 날 다음 날 0시(한국 시각)에 끝나므로 어제 대화는 나오지 않습니다. "
                "홈에서 연 대화는 anchorContentId 가 null 입니다.",
    responses={**COMMON_ERRORS},
)
async def list_chat_sessions(
    current_user: Annotated[UserAccount, Depends(require_onboarding)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ChatSessionListResponse:
    return await chat_service.list_today_sessions(db, current_user.user_id)


@router.get(
    "/sessions/{sessionId}/messages",
    response_model=ChatMessageListResponse,
    summary="AI 대화 메시지 목록 (API-051)",
    description="대화의 질문과 답을 오래된 순으로 줍니다 (최근 100개). 답 줄의 job 은 GET /chat/jobs/{jobId} 와 "
                "같은 모양이라, processing 이면 그 jobId 로 이어서 조회합니다. 끝난 대화는 404 입니다.",
    responses={**COMMON_ERRORS, 404: {"model": ErrorResponse, "description": "CHAT_SESSION_NOT_FOUND"}},
)
async def list_chat_messages(
    current_user: Annotated[UserAccount, Depends(require_onboarding)],
    db: Annotated[AsyncSession, Depends(get_db)],
    session_id: Annotated[int, Path(alias="sessionId", gt=0)],
) -> ChatMessageListResponse:
    return await chat_service.list_messages(db, current_user.user_id, session_id)


@router.post(
    "/sessions/{sessionId}/messages",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ChatMessageAccepted,
    summary="질문 전송·AI 답변 생성 (API-052)",
    description="질문을 접수하고 jobId를 돌려줍니다. 답은 GET /chat/jobs/{jobId}로 조회합니다. 같은 clientMessageId는 같은 작업을 돌려줍니다.",
    responses={
        **COMMON_ERRORS,
        404: {"model": ErrorResponse, "description": "CHAT_SESSION_NOT_FOUND: 없거나 끝난 대화 (새 대화를 만들어 다시 보냅니다)"},
        429: {"model": ErrorResponse, "description": "CHAT_DAILY_LIMIT: 오늘(한국 날짜) 질문 가능 횟수를 모두 사용함 · "
                                                      "CHAT_SERVICE_DAILY_LIMIT: 오늘 모든 사용자를 합친 질문 수가 상한에 닿음"},
    },
)
async def post_chat_message(
    request: ChatMessageCreate,
    background_tasks: BackgroundTasks,
    current_user: Annotated[UserAccount, Depends(require_onboarding)],
    _: Annotated[None, Depends(require_csrf)],
    db: Annotated[AsyncSession, Depends(get_db)],
    session_id: Annotated[int, Path(alias="sessionId", gt=0)],
) -> ChatMessageAccepted:
    accepted, is_new = await chat_service.post_message(db, current_user.user_id, session_id, request)
    if is_new:
        background_tasks.add_task(chat_service.generate_answer, accepted.job_id)
    return accepted


@router.get(
    "/jobs/{jobId}",
    response_model=ChatJobResponse,
    summary="AI 답변 생성 상태·결과 (API-053)",
    description="status는 processing, completed, failed 중 하나입니다. completed면 result에 답변, 근거 콘텐츠(sources), 정보사전 근거(factSources: 출처 이름 · 근거 주소), 글 찾기 답에서 고른 글(contents: 홈 피드와 같은 카드)이 있습니다.",
    responses={**COMMON_ERRORS, 404: {"model": ErrorResponse, "description": "CHAT_JOB_NOT_FOUND"}},
)
async def get_chat_job(
    current_user: Annotated[UserAccount, Depends(require_onboarding)],
    db: Annotated[AsyncSession, Depends(get_db)],
    job_id: Annotated[int, Path(alias="jobId", gt=0)],
) -> ChatJobResponse:
    return await chat_service.get_job(db, current_user.user_id, job_id)

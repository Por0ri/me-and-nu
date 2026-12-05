"""Public session status and logout endpoints."""

from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response, Security
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    csrf_header_scheme,
    get_optional_auth_context,
    require_csrf,
)
from app.core.config import settings
from app.api.session_store import get_session_store
from app.core.exceptions import ApiError
from app.core.security import (
    csrf_token_for_session,
    delete_session_cookie,
    hash_token,
    set_session_cookie,
)
from app.db.session import get_db
from app.repositories.auth_session_repository import close_session_streams, create_auth_session, revoke_auth_session
from app.repositories.redis_session_store import RedisSessionStore
from app.schemas.auth import SessionResponse, SessionUser
from app.schemas.common import COMMON_ERRORS, ErrorResponse
from app.schemas.withdrawal import WithdrawalRestorationResponse
from app.services.withdrawal_service import restore_withdrawal, scheduled_delete_at

router = APIRouter(prefix="/auth", tags=["인증·세션"])


def _validate_anonymous_session_source(request: Request) -> None:
    """Reject browser requests from untrusted sites before issuing a new cookie."""
    allowed = {str(request.base_url).rstrip("/"), *(origin.rstrip("/") for origin in settings.cors_origins)}
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in allowed:
        raise ApiError(403, "CSRF_INVALID", "요청 출처가 허용되지 않습니다.")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise ApiError(403, "CSRF_INVALID", "요청 출처가 허용되지 않습니다.")
    referer = request.headers.get("referer")
    if not origin and referer:
        parsed = urlsplit(referer)
        if f"{parsed.scheme}://{parsed.netloc}" not in allowed:
            raise ApiError(403, "CSRF_INVALID", "요청 출처가 허용되지 않습니다.")


@router.get(
    "/session",
    response_model=SessionResponse,
    summary="현재 세션과 온보딩 상태 조회",
    description="비로그인도 200을 반환합니다. 최초 요청에는 익명 세션 쿠키와 CSRF 토큰을 발급합니다. 변경 요청에는 csrfToken을 X-CSRF-Token 헤더에 넣으세요. 캐시하지 마세요.",
    responses={200: {"description": "익명 또는 인증 세션의 상태"}},
)
async def get_session(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    context: Annotated[AuthContext | None, Depends(get_optional_auth_context)],
    store: Annotated[RedisSessionStore | None, Depends(get_session_store)],
) -> SessionResponse:
    response.headers["Cache-Control"] = "private, no-store"
    if context is None:
        _validate_anonymous_session_source(request)
        _, raw_token = await create_auth_session(db, user_id=None, session_state="anonymous", store=store)
        if store is None:
            await db.commit()
        set_session_cookie(response, raw_token)
        return SessionResponse(
            authenticated=False,
            session_state="anonymous",
            user=None,
            onboarding_completed=False,
            csrf_token=csrf_token_for_session(raw_token),
        )

    session = context.session
    user = context.user
    if context.restoring_user is not None:
        return SessionResponse(
            authenticated=False,
            session_state="restoration_pending",
            user=None,
            onboarding_completed=context.restoring_user.onboarding_completed_at is not None,
            csrf_token=csrf_token_for_session(context.raw_token),
            scheduled_delete_at=scheduled_delete_at(context.restoring_user.withdrawn_at),
        )
    if user is None:
        return SessionResponse(
            authenticated=False,
            session_state="anonymous",
            user=None,
            onboarding_completed=False,
            csrf_token=csrf_token_for_session(context.raw_token),
        )
    complete = user.onboarding_completed_at is not None
    return SessionResponse(
        authenticated=True,
        session_state=session.session_state,
        user=SessionUser(id=user.user_id, account_type=user.account_type) if complete else None,
        onboarding_completed=complete,
        csrf_token=csrf_token_for_session(context.raw_token),
    )


@router.post(
    "/logout",
    status_code=204,
    summary="현재 기기 로그아웃",
    description="유효 세션에는 X-CSRF-Token이 필요합니다. 세션 폐기 후 쿠키를 삭제합니다. 반복 호출도 204이며 응답 본문은 없습니다.",
    responses={**COMMON_ERRORS, 204: {"description": "로그아웃됨. 본문 없음"}},
)
async def logout(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    context: Annotated[AuthContext | None, Depends(get_optional_auth_context)],
    csrf_token: Annotated[str | None, Security(csrf_header_scheme)],
) -> None:
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in {str(request.base_url).rstrip("/"), *settings.cors_origins}:
        raise ApiError(403, "CSRF_INVALID", "요청 출처가 허용되지 않습니다.")
    if context is not None:
        await require_csrf(request, context, csrf_token)
        await revoke_auth_session(context.session, store=context.session_store)
        if context.session_store is None:
            await db.commit()
        close_session_streams(hash_token(context.raw_token))
    delete_session_cookie(response)


@router.post(
    "/withdrawal-restorations",
    response_model=WithdrawalRestorationResponse,
    summary="유예 중 탈퇴 복구",
    description="API-010. 탈퇴 유예 중 같은 소셜 계정으로 로그인해 받은 복구 대기 세션(restoration_pending)에서만 씁니다. 계정을 되살리고 세션을 새로 발급합니다. 서버 redirect는 없으니 GET /auth/session을 다시 조회해 새 csrfToken을 받으세요. Body 없음, X-CSRF-Token 필요.",
    responses={
        **COMMON_ERRORS,
        409: {"model": ErrorResponse, "description": "복구 기한이 지남(RESTORATION_EXPIRED)", "content": {"application/json": {"example": {"code": "RESTORATION_EXPIRED", "message": "복구 기한이 지났습니다."}}}},
    },
)
async def restore_account(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    context: Annotated[AuthContext | None, Depends(get_optional_auth_context)],
    _: Annotated[None, Depends(require_csrf)],
) -> WithdrawalRestorationResponse:
    if context is None or context.restoring_user is None:
        raise ApiError(403, "RESTORATION_SESSION_REQUIRED", "탈퇴 유예 중 다시 로그인한 뒤에 복구할 수 있습니다.")
    user, raw_token = await restore_withdrawal(
        db, user_id=context.restoring_user.user_id, session=context.session, store=context.session_store
    )
    set_session_cookie(response, raw_token)
    return WithdrawalRestorationResponse(
        user=SessionUser(id=user.user_id, account_type=user.account_type),
        status="active",
        onboarding_completed=user.onboarding_completed_at is not None,
    )

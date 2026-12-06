from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, get_auth_context, require_csrf, require_onboarding
from app.core.exceptions import ApiError
from app.core.security import delete_session_cookie
from app.db.session import get_db
from app.models import UserAccount
from app.schemas.common import COMMON_ERRORS, ErrorResponse
from app.schemas.onboarding import NICKNAME_TAKEN, NicknameCheckResponse
from app.schemas.profile import ProfilePatchRequest, ProfileResponse
from app.schemas.withdrawal import WithdrawalResponse
from app.services.onboarding_service import check_nickname, reject_taken_nickname
from app.services.profile_image_service import (
    UPLOAD_CONTENT_TYPES, lock_member, prepare_upload, remove_profile_image, save_profile_image,
)
from app.services.withdrawal_service import request_withdrawal

router = APIRouter(prefix="/users/me", tags=["사용자"])


def profile_response(user: UserAccount) -> ProfileResponse:
    return ProfileResponse(
        user_id=user.user_id,
        nickname=user.nickname,
        email=user.email,
        profile_image_id=None,
        profile_image_url=user.profile_image_url,
        account_type=user.account_type,
    )


def _error(description: str, code: str, message: str) -> dict:
    return {"model": ErrorResponse, "description": description,
            "content": {"application/json": {"example": {"code": code, "message": message}}}}


@router.get(
    "",
    response_model=ProfileResponse,
    summary="내 프로필 조회",
    description="완료된 로그인 세션의 본인 프로필만 반환합니다. 온보딩 전에는 403입니다. 생년월일(birthDate)은 응답에 포함하지 않습니다.",
    responses=COMMON_ERRORS,
)
async def get_profile(
    user: Annotated[UserAccount, Depends(require_onboarding)],
) -> ProfileResponse:
    return profile_response(user)


@router.get(
    "/nickname",
    response_model=NicknameCheckResponse,
    summary="닉네임 바꾸기 전 사용 가능 여부 확인",
    description="온보딩을 마친 회원이 마이페이지에서 닉네임을 바꾸기 전에 확인합니다. GET /onboarding/nickname 과 같은 규칙(앞뒤 공백을 지운 2~20자 한글·영문·숫자, 띄어쓰기·특수문자 제외)과 중복 검사(온보딩을 마친 다른 회원, 영문 대소문자 구분 없이)입니다. 규칙 위반은 available=false·reason=invalid, 욕설 · 선정적인 말이나 운영자 · me;nu 로 오해할 낱말(운영 · 관리자 · 어드민 · admin · 미뉴 · menu)이 들어 있으면 reason=banned, 중복은 reason=taken입니다. 본인의 지금 닉네임은 중복으로 보지 않지만, 그 닉네임에 금지어가 들어 있으면 banned입니다. 확인만 하고 닉네임을 맡아 두지 않으므로 PATCH /users/me 에서 다시 검사합니다.",
    responses=COMMON_ERRORS,
)
async def check_profile_nickname(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserAccount, Depends(require_onboarding)],
    nickname: Annotated[str, Query(min_length=1, max_length=100)],
) -> NicknameCheckResponse:
    return await check_nickname(db, nickname, user_id=user.user_id)


@router.patch(
    "",
    response_model=ProfileResponse,
    summary="내 프로필 정정",
    description="nickname과 profileImageId만 수정합니다. nickname은 온보딩과 같은 규칙(앞뒤 공백을 지운 2~20자 한글·영문·숫자, 띄어쓰기·특수문자 제외)이며, 온보딩을 마친 다른 회원이 이미 쓰면 409 NICKNAME_TAKEN입니다. 본인의 지금 닉네임은 그대로 저장할 수 있습니다. 사진은 PUT /users/me/profile-image 로 올리며 사진 번호(imageId)를 따로 주지 않으므로 profileImageId는 null만 받고, null이면 프로필 사진을 지웁니다(DELETE /users/me/profile-image 와 같음). birthDate는 null을 포함해 전송하면 422이며 응답에도 포함하지 않습니다. X-CSRF-Token이 필요합니다.",
    responses={
        **COMMON_ERRORS,
        404: {"description": "프로필 이미지 없음", "content": {"application/json": {"example": {"code": "IMAGE_NOT_FOUND", "message": "사진 번호로는 바꿀 수 없습니다. PUT /users/me/profile-image 로 올려 주세요."}}}},
        409: {"description": "닉네임 중복(NICKNAME_TAKEN)", "content": {"application/json": {"example": {"code": "NICKNAME_TAKEN", "message": NICKNAME_TAKEN}}}},
    },
)
async def patch_profile(
    payload: ProfilePatchRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserAccount, Depends(require_onboarding)],
    _: Annotated[None, Depends(require_csrf)],
) -> ProfileResponse:
    if payload.profile_image_id is not None:
        raise ApiError(404, "IMAGE_NOT_FOUND", "사진 번호로는 바꿀 수 없습니다. PUT /users/me/profile-image 로 올려 주세요.")
    if "profile_image_id" in payload.model_fields_set:
        # 닉네임을 바꾸기 전에 잠그고 새로 읽는다 (새로 읽은 값이 바꾼 닉네임을 덮지 않게). 같은 트랜잭션이라 함께 저장된다.
        user = await lock_member(db, user)
        await remove_profile_image(db, user)
    if "nickname" in payload.model_fields_set:
        assert payload.nickname is not None
        await reject_taken_nickname(db, payload.nickname, user_id=user.user_id)
        user.nickname = payload.nickname
    await db.commit()
    return profile_response(user)


@router.put(
    "/profile-image",
    response_model=ProfileResponse,
    summary="프로필 사진 올리기 · 바꾸기",
    description=(
        "요청 본문에 사진 파일을 그대로 보냅니다 (multipart 아님). Content-Type은 image/jpeg · image/png · image/webp 이고 "
        "5MB까지 받습니다. 서버가 폰 회전 정보를 반영해 가운데 정사각형으로 잘라 256px WEBP로 다시 만들어 저장하므로 "
        "촬영 위치 같은 사진 정보는 남지 않습니다. 회원당 한 장이며 다시 올리면 바뀝니다. 응답의 profileImageUrl은 "
        "API 주소 뒤에 붙여 쓰는 경로이고 사진이 바뀔 때마다 v 값이 바뀝니다. 온보딩을 마친 회원만 쓸 수 있고 X-CSRF-Token이 필요합니다."
    ),
    openapi_extra={"requestBody": {"required": True, "content": {
        content_type: {"schema": {"type": "string", "format": "binary"}} for content_type in sorted(UPLOAD_CONTENT_TYPES)
    }}},
    responses={
        **COMMON_ERRORS,
        413: _error("5MB 초과 또는 너무 큰 가로세로", "PROFILE_IMAGE_TOO_LARGE", "사진이 너무 커요. 5MB 이하 사진을 골라 주세요."),
        415: _error("JPG · PNG · WEBP 가 아님", "PROFILE_IMAGE_TYPE_UNSUPPORTED", "JPG · PNG · WEBP 사진만 올릴 수 있어요."),
        422: _error("빈 본문 또는 읽을 수 없는 사진", "PROFILE_IMAGE_INVALID", "사진을 읽지 못했어요. 다른 사진을 골라 주세요."),
    },
)
async def put_profile_image(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserAccount, Depends(require_onboarding)],
    _: Annotated[None, Depends(require_csrf)],
) -> ProfileResponse:
    # 인증 때 연 읽기 트랜잭션을 끝내 DB 연결부터 돌려준다. 사진을 받고 푸는 동안 (느린 폰 망이면 수십 초) 연결을 쥐면
    # 운영 API (연결 2개) 의 다른 요청이 다 멈춘다. expire_on_commit=False 라 user 는 그대로 쓴다 (chat_service 와 같은 방식).
    await db.commit()
    image = await prepare_upload(request)
    user = await lock_member(db, user)
    await save_profile_image(db, user, image)
    await db.commit()
    return profile_response(user)


@router.delete(
    "/profile-image",
    response_model=ProfileResponse,
    summary="프로필 사진 지우기",
    description="프로필 사진을 지우고 profileImageUrl을 null로 돌려줍니다. 사진이 없어도 200입니다. X-CSRF-Token이 필요합니다.",
    responses=COMMON_ERRORS,
)
async def delete_profile_image(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserAccount, Depends(require_onboarding)],
    _: Annotated[None, Depends(require_csrf)],
) -> ProfileResponse:
    user = await lock_member(db, user)
    await remove_profile_image(db, user)
    await db.commit()
    return profile_response(user)


@router.delete(
    "",
    status_code=202,
    response_model=WithdrawalResponse,
    summary="회원 탈퇴 신청 (30일 유예)",
    description="API-009. 계정을 바로 막고 30일 뒤 삭제를 예약합니다. 데이터는 유예 기간 동안 그대로 둡니다. 지금 세션을 끝내고 쿠키를 지우며, 다른 기기의 세션도 더는 인증되지 않습니다. 유예 안에 같은 소셜 계정으로 로그인하면 복구 대기 세션을 받고 POST /auth/withdrawal-restorations 로 되돌릴 수 있습니다(API-010). 유예가 끝나면 회원과 연결 데이터(관심 분야 · 온보딩 답 · 좋아요 · 저장 · O/X · 행동 기록 · 알림 · 챗봇 대화 · 추천 결과 · 문의)를 지우고, 콘텐츠 신고는 글 검토용으로 남기되 신고자만 비웁니다. mode는 grace만 지원하고 immediate는 422 WITHDRAWAL_MODE_UNSUPPORTED입니다. 명세의 소셜 재인증은 아직 없습니다. 온보딩을 마친 회원만 쓸 수 있고 X-CSRF-Token이 필요합니다.",
    responses={
        **COMMON_ERRORS,
        409: {
            "model": ErrorResponse,
            "description": "크리에이터 채널이 연결되어 있거나 관리자 권한을 부여받은 이력이 있는 계정(WITHDRAWAL_BLOCKED), 계정 상태 변경(WITHDRAWAL_STATE_CONFLICT)",
            "content": {"application/json": {"examples": {
                "creator_channel": {"value": {"code": "WITHDRAWAL_BLOCKED", "message": "연결된 크리에이터 채널이 있어 탈퇴할 수 없습니다."}},
                "admin_history": {"value": {"code": "WITHDRAWAL_BLOCKED", "message": "관리자 권한 이력이 있어 탈퇴할 수 없습니다."}},
            }}},
        },
        503: {"model": ErrorResponse, "description": "탈퇴 보호 이력 확인 불가(WITHDRAWAL_UNAVAILABLE)", "content": {"application/json": {"example": {"code": "WITHDRAWAL_UNAVAILABLE", "message": "탈퇴 가능 여부를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."}}}},
        422: {"model": ErrorResponse, "description": "mode 없음 · 잘못된 값(VALIDATION_ERROR) 또는 지원하지 않는 즉시 삭제(WITHDRAWAL_MODE_UNSUPPORTED)", "content": {"application/json": {"example": {"code": "WITHDRAWAL_MODE_UNSUPPORTED", "message": "즉시 삭제는 지원하지 않습니다. mode=grace 로 요청해 주세요."}}}},
    },
)
async def withdraw(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserAccount, Depends(require_onboarding)],
    context: Annotated[AuthContext, Depends(get_auth_context)],
    _: Annotated[None, Depends(require_csrf)],
    mode: Annotated[Literal["grace", "immediate"], Query(description="grace(30일 유예)만 지원합니다.")],
) -> WithdrawalResponse:
    if mode != "grace":
        raise ApiError(422, "WITHDRAWAL_MODE_UNSUPPORTED", "즉시 삭제는 지원하지 않습니다. mode=grace 로 요청해 주세요.")
    delete_at = await request_withdrawal(db, user=user, session=context.session, store=context.session_store)
    delete_session_cookie(response)
    return WithdrawalResponse(status="withdrawal_pending", mode="grace", scheduled_delete_at=delete_at)

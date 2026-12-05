"""다른 회원의 프로필 사진 보기 (토론방 채팅 · 카드 · 마이페이지 공통, 2026-12-05)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_onboarding
from app.core.exceptions import ApiError
from app.db.session import get_db
from app.models import UserAccount
from app.schemas.common import COMMON_ERRORS, ErrorResponse
from app.services.profile_image_service import VERSION_LENGTH, find_visible_profile_image

router = APIRouter(prefix="/users", tags=["사용자"])

# 주소의 v 가 지금 사진과 같으면 그 주소의 내용은 바뀌지 않으므로 브라우저가 오래 저장해 둔다.
# 로그인한 회원에게만 보이는 사진이라 공용 캐시(CDN 등)에는 두지 않는다 (private).
FRESH_CACHE = "private, max-age=31536000, immutable"
# v 가 없거나 옛 사진의 v 면 지금 사진을 주되 저장해 두지 않고 매번 확인하게 한다.
CHECK_CACHE = "private, no-cache"


@router.get(
    "/{userId}/profile-image",
    response_class=Response,
    summary="회원 프로필 사진 보기",
    description=(
        "그 회원이 올린 256px WEBP 사진을 돌려줍니다. 온보딩을 마친 로그인 회원만 볼 수 있습니다. "
        "사진이 없거나, 탈퇴를 신청했거나 정지된 회원이면 404 PROFILE_IMAGE_NOT_FOUND 입니다 (토론방의 '알 수 없음'과 같은 규칙). "
        "profileImageUrl 그대로 (v 포함) 부르면 브라우저가 오래 저장해 둡니다."
    ),
    responses={
        **COMMON_ERRORS,
        200: {"description": "WEBP 사진", "content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}},
        304: {"description": "브라우저가 가진 사진과 같음 (If-None-Match)"},
        404: {"model": ErrorResponse, "description": "PROFILE_IMAGE_NOT_FOUND",
              "content": {"application/json": {"example": {"code": "PROFILE_IMAGE_NOT_FOUND", "message": "프로필 사진이 없어요."}}}},
    },
)
async def get_profile_image(
    request: Request,
    _viewer: Annotated[UserAccount, Depends(require_onboarding)],
    db: Annotated[AsyncSession, Depends(get_db)],
    user_id: Annotated[int, Path(alias="userId", gt=0, le=9223372036854775807)],
    version: Annotated[str | None, Query(alias="v", max_length=64)] = None,
) -> Response:
    image = await find_visible_profile_image(db, user_id)
    if image is None:
        raise ApiError(404, "PROFILE_IMAGE_NOT_FOUND", "프로필 사진이 없어요.")
    etag = f'"{image.sha256}"'
    headers = {
        "Cache-Control": FRESH_CACHE if version == image.version and len(version) == VERSION_LENGTH else CHECK_CACHE,
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if etag in {value.strip() for value in request.headers.get("if-none-match", "").split(",")}:
        return Response(status_code=304, headers=headers)
    return Response(image.data, media_type="image/webp", headers=headers)

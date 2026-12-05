"""프로필 사진 다시 만들기 · 저장 · 지우기 · 보여 주기.

2026-12-05 결정:
- 사진은 DB 작은 표 user_profile_image 에 회원당 한 장 둔다 (운영 API 컨테이너가 읽기 전용이라 서버 폴더는 안 쓴다).
- 받은 파일을 그대로 두지 않고 Pillow 로 다시 그린다: 폰 회전 정보 반영 → 가운데 정사각형 → 256px WEBP.
  새로 그린 그림만 저장하므로 촬영 위치 · 기기 같은 EXIF · XMP 와 색 프로필은 남지 않는다.
- user_account.profile_image_url 에 보여 주는 주소와 버전(사진 해시 앞 16자)을 넣는다. 사진이 바뀌면 주소도 바뀌어서
  브라우저가 옛 주소를 오래 저장해 둬도 새 사진을 새 주소로 다시 받는다.
- 다른 회원에게는 토론방에서 닉네임을 보여 주는 회원 상태(활동 · 경고)일 때만 보인다. 탈퇴 유예 · 정지 회원은 안 보인다.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import re
import warnings

import anyio
import anyio.to_thread
from fastapi import Request
from PIL import ExifTags, Image, ImageOps
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ApiError
from app.models import UserAccount, UserProfileImage
from app.models.user_profile_image import PROFILE_IMAGE_MAX_BYTES
from app.repositories.onboarding_repository import lock_user

# 올리는 파일 하나의 상한. 화면이 먼저 줄여서 보내므로 보통은 수백 KB 다.
UPLOAD_MAX_BYTES = 5 * 1024 * 1024
UPLOAD_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
# Image.open 이 시도하는 해석기는 이 셋뿐이다. ICO 처럼 열자마자 다 풀어 버리는 형식은 아예 열지 않는다.
OPEN_FORMATS = ("JPEG", "PNG", "WEBP")
# MPO = 미리보기 그림이 더 든 카메라 · 폰 JPEG (JPEG 해석기가 연다). 첫 장이 사진이라 JPEG 과 같이 다룬다.
JPEG_FORMATS = frozenset({"JPEG", "MPO"})
SOURCE_FORMATS = JPEG_FORMATS | {"PNG", "WEBP"}
# 풀었을 때 메모리를 지키는 상한 (운영 API 는 512MB, 그중 앱이 약 100MB). 형식과 상관없이 1200만 화소다.
# 화면은 400만 화소가 넘는 사진을 줄여서 보내므로 보통은 훨씬 작다. 2026-12-05 검토: JPEG 에 더 큰 한도를 주면
# 가로로 긴 JPEG (draft 가 못 줄임) · 프로그레시브 JPEG (원본 크기 계수 버퍼) 한 장으로 메모리가 넘친다.
# 1200만 화소면 RGBA 48MB, 프로그레시브 CMYK JPEG 계수 버퍼도 96MB 안쪽이다.
SOURCE_MAX_PIXELS = 12_000_000
# JPEG 스캔 (SOS 표식 FF DA) 수 상한. 보통 사진은 1~20개다. 스캔을 수만 개 넣어 CPU 를 몇 분씩 붙잡는 파일을 막는다.
# 엔트로피 데이터 안의 FF 뒤에는 00 이나 RST 만 오므로 FF DA 를 세면 실제 스캔 수보다 적게 셀 수 없다.
JPEG_MAX_SCANS = 64
OUTPUT_SIDE = 256
OUTPUT_QUALITY = 80
VERSION_LENGTH = 16
# 토론방에서 닉네임을 보여 주는 회원 상태와 같다 (debate_service.ACTIVE_STATUSES).
VISIBLE_ACCOUNT_STATUSES = ("active", "warned")
# 사진은 한 번에 한 장씩만 푼다 (여러 장이 한꺼번에 들어와도 API 메모리가 넘치지 않게, 한 장은 1초 안쪽).
# 기다리는 동안은 스레드를 쥐지 않는다 (스레드는 다른 모든 요청과 같이 쓴다).
_DECODE_SLOTS = anyio.CapacityLimiter(1)
# 폰 회전 정보 → 세우는 방법 (ImageOps.exif_transpose 와 같은 표).
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}

UPLOAD_PATH = "/api/v1/users/me/profile-image"
VIEW_PATH = re.compile(r"^/api/v1/users/[1-9][0-9]{0,18}/profile-image$")


def unsupported() -> ApiError:
    return ApiError(415, "PROFILE_IMAGE_TYPE_UNSUPPORTED", "JPG · PNG · WEBP 사진만 올릴 수 있어요.")


def too_large() -> ApiError:
    return ApiError(413, "PROFILE_IMAGE_TOO_LARGE", "사진이 너무 커요. 5MB 이하 사진을 골라 주세요.")


def invalid() -> ApiError:
    return ApiError(422, "PROFILE_IMAGE_INVALID", "사진을 읽지 못했어요. 다른 사진을 골라 주세요.")


def profile_image_url(user_id: int, sha256: str) -> str:
    """화면이 API 주소 뒤에 붙여 쓰는 경로 (카드 그림 imageUrl 과 같은 방식)."""
    return f"/api/v1/users/{user_id}/profile-image?v={sha256[:VERSION_LENGTH]}"


@dataclass(frozen=True)
class StoredImage:
    data: bytes
    sha256: str

    @property
    def version(self) -> str:
        return self.sha256[:VERSION_LENGTH]


async def read_upload(request: Request) -> bytes:
    """요청 본문을 상한까지만 읽는다. 상한을 넘으면 나머지는 읽지 않고 413."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in UPLOAD_CONTENT_TYPES:
        raise unsupported()
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > UPLOAD_MAX_BYTES:
        raise too_large()
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > UPLOAD_MAX_BYTES:
            raise too_large()
        chunks.append(chunk)
    if total == 0:
        raise invalid()
    return b"".join(chunks)


def _upright(image: Image.Image) -> Image.Image:
    """폰 회전 정보대로 세운다. 회전 정보가 깨졌으면 그대로 둔다 (EXIF 는 어차피 버리므로 다시 쓰지 않는다)."""
    try:
        method = _UPRIGHT.get(image.getexif().get(ExifTags.Base.Orientation, 1))
    except Exception:
        method = None
    return image if method is None else image.transpose(method)


def normalize_profile_image(data: bytes) -> bytes:
    """받은 사진을 256px 정사각형 WEBP 로 새로 그린다. 원본의 메타데이터는 하나도 옮기지 않는다."""
    try:
        with warnings.catch_warnings():
            # 픽셀 수는 아래에서 직접 막는다. Pillow 의 경고는 오류로 바꿔 두 겹으로 지킨다.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=OPEN_FORMATS) as source:
                if source.format not in SOURCE_FORMATS:
                    raise unsupported()
                width, height = source.size
                if width < 1 or height < 1 or width * height > SOURCE_MAX_PIXELS:
                    raise too_large()
                if source.format in JPEG_FORMATS:
                    if data.count(b"\xff\xda") > JPEG_MAX_SCANS:
                        raise invalid()
                    # 큰 JPEG 은 처음부터 1/2 · 1/4 · 1/8 로 줄여 풀어서 빨리 푼다 (512px 보다는 크게).
                    source.draft("RGB", (OUTPUT_SIDE * 2, OUTPUT_SIDE * 2))
                # 움직이는 WEBP · PNG 는 첫 장만 쓴다 (Image.open 은 첫 장을 연다).
                source.load()
                picture = _upright(source)
                mode = "RGBA" if picture.has_transparency_data else "RGB"
                if picture.mode != mode:
                    picture = picture.convert(mode)
                square = ImageOps.fit(
                    picture, (OUTPUT_SIDE, OUTPUT_SIDE), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5),
                )
                # 새 그림에 픽셀만 옮겨서 원본 info(EXIF · XMP · ICC)가 따라오지 않게 한다.
                clean = Image.new(square.mode, square.size)
                clean.paste(square)
                output = io.BytesIO()
                clean.save(output, format="WEBP", quality=OUTPUT_QUALITY, method=6)
    except ApiError:
        raise
    except Exception:
        # 깨진 파일 · 낯선 형식 · 망가진 EXIF 같은 Pillow 안쪽 오류는 모두 '읽지 못함' 이다 (500 대신 422).
        raise invalid() from None
    result = output.getvalue()
    if not 0 < len(result) <= PROFILE_IMAGE_MAX_BYTES:
        raise invalid()
    return result


async def prepare_upload(request: Request) -> bytes:
    data = await read_upload(request)
    # 그림 풀기 · 다시 그리기는 CPU 일이라 이벤트 루프를 막지 않게 스레드에서, 한 번에 한 장씩 한다.
    return await anyio.to_thread.run_sync(normalize_profile_image, data, limiter=_DECODE_SLOTS)


async def lock_member(db: AsyncSession, user: UserAccount) -> UserAccount:
    """사진을 쓰거나 지우기 직전에 회원 줄을 잠그고 새로 읽는다.

    인증 때 읽은 user 는 그사이 다른 기기의 요청으로 낡았을 수 있다. 낡은 값과 같은 주소를 쓰면 SQLAlchemy 가
    UPDATE 를 빼먹어 사진 표와 주소가 어긋난다. 잠그는 순서도 운영자 명령 · 탈퇴 정리와 같은 '회원 줄 → 사진 줄' 이다.
    """
    locked = await lock_user(db, user.user_id)
    if locked is None:
        raise ApiError(401, "AUTH_REQUIRED", "로그인이 필요합니다.")
    return locked


async def save_profile_image(db: AsyncSession, user: UserAccount, image: bytes) -> None:
    """사진을 넣거나 바꾼다 (한 회원 한 줄). 커밋은 부르는 쪽이 한다."""
    digest = hashlib.sha256(image).hexdigest()
    statement = insert(UserProfileImage).values(user_id=user.user_id, image_data=image, image_sha256=digest)
    await db.execute(statement.on_conflict_do_update(
        index_elements=[UserProfileImage.user_id],
        set_={
            "image_data": statement.excluded.image_data,
            "image_sha256": statement.excluded.image_sha256,
            "updated_at": func.now(),
        },
    ))
    user.profile_image_url = profile_image_url(user.user_id, digest)


async def remove_profile_image(db: AsyncSession, user: UserAccount) -> bool:
    """사진을 지운다. 없어도 괜찮다 (주소 칸만 비운다). 커밋은 부르는 쪽이 한다."""
    result = await db.execute(delete(UserProfileImage).where(UserProfileImage.user_id == user.user_id))
    user.profile_image_url = None
    return bool(result.rowcount)


async def find_visible_profile_image(db: AsyncSession, user_id: int) -> StoredImage | None:
    """다른 회원에게 보여 줄 수 있는 사진만 돌려준다 (탈퇴 유예 · 정지 회원은 None)."""
    row = (await db.execute(
        select(UserProfileImage.image_data, UserProfileImage.image_sha256)
        .join(UserAccount, UserAccount.user_id == UserProfileImage.user_id)
        .where(
            UserProfileImage.user_id == user_id,
            UserAccount.account_status.in_(VISIBLE_ACCOUNT_STATUSES),
        )
    )).one_or_none()
    if row is None:
        return None
    return StoredImage(data=bytes(row.image_data), sha256=row.image_sha256)


async def remove_profile_image_for_operator(db: AsyncSession, *, user_id: int, apply: bool) -> dict:
    """신고된 사진을 운영자가 지운다 (app.jobs.remove_profile_image). 결과에는 번호와 참/거짓만 담는다."""
    report = {"mode": "apply" if apply else "dry_run", "user_id": user_id,
              "account_found": False, "had_image": False, "removed": False}
    query = select(UserAccount).where(UserAccount.user_id == user_id)
    if apply:
        # 그사이 회원이 사진을 바꾸거나 탈퇴 정리가 돌아도 둘 중 하나만 이기게 회원 줄을 잠근다.
        query = query.with_for_update()
    user = (await db.execute(query)).scalar_one_or_none()
    if user is None:
        return report
    report["account_found"] = True
    report["had_image"] = bool(await db.scalar(
        select(func.count()).select_from(UserProfileImage).where(UserProfileImage.user_id == user_id)
    ))
    if apply and (report["had_image"] or user.profile_image_url is not None):
        report["removed"] = await remove_profile_image(db, user)
    return report

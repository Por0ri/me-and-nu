"""프로필 사진 (2026-12-05): 다시 그리기 · 올리기 · 지우기 · 다른 회원에게 보여 주기 · 운영자 삭제."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import io
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import zlib

import anyio.to_thread
from fastapi import Request
from fastapi.testclient import TestClient
from PIL import ExifTags, Image, ImageCms
import pytest
from sqlalchemy.dialects import postgresql

from app.api.deps import AuthContext, get_optional_auth_context
from app.api.v1.users import profile_image as profile_image_route
from app.core.config import settings
from app.core.exceptions import ApiError
from app.core.security import create_session_id, csrf_token_for_session, hash_token
from app.db.session import get_db
from app.jobs import remove_profile_image as remove_job
from app.main import app
from app.models.user import UserAccount
from app.models.user_profile_image import PROFILE_IMAGE_MAX_BYTES
from app.services import debate_service
from app.services import profile_image_service as photos

RED = (220, 30, 30)
BLUE = (30, 30, 220)
UPLOAD = "/api/v1/users/me/profile-image"


def encode(image: Image.Image, fmt: str, **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, fmt, **options)
    return buffer.getvalue()


def halves(size=(400, 200), first=RED, second=BLUE, mode="RGB") -> Image.Image:
    """왼쪽 반은 first, 오른쪽 반은 second."""
    image = Image.new(mode, size, second)
    image.paste(Image.new(mode, (size[0] // 2, size[1]), first), (0, 0))
    return image


def phone_jpeg() -> bytes:
    """폰 사진처럼 '90도 돌려서 보라' 는 회전 정보와 촬영 위치 · 기기 · XMP · 색 프로필이 붙은 JPEG."""
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    exif[ExifTags.Base.Make] = "SyntheticPhone"
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N"
    gps[ExifTags.GPS.GPSLatitude] = (37.0, 33.0, 0.0)
    gps[ExifTags.GPS.GPSLongitudeRef] = "E"
    gps[ExifTags.GPS.GPSLongitude] = (126.0, 58.0, 0.0)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    return encode(halves(), "JPEG", quality=95, exif=exif, icc_profile=icc,
                  xmp=b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>synthetic-location</x:xmpmeta>")


def opened(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def close_to(pixel, color, tolerance=40) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(pixel[:3], color))


# ---------- 다시 그리기 ----------

def test_phone_photo_is_turned_upright_cropped_and_stripped_of_every_metadata():
    source = phone_jpeg()
    original = opened(source)
    # 시험이 의미 있으려면 원본에 정말 위치 · 기기 정보가 있어야 한다.
    assert original.getexif().get_ifd(ExifTags.IFD.GPSInfo)
    assert original.getexif()[ExifTags.Base.Make] == "SyntheticPhone"
    assert original.info.get("icc_profile")

    result = photos.normalize_profile_image(source)

    assert result[:4] == b"RIFF" and result[8:12] == b"WEBP"
    for chunk in (b"EXIF", b"XMP ", b"ICCP"):
        assert chunk not in result
    assert b"SyntheticPhone" not in result and b"synthetic-location" not in result
    image = opened(result)
    assert image.format == "WEBP" and image.size == (256, 256)
    assert len(image.getexif()) == 0
    assert not image.info.get("exif") and not image.info.get("xmp") and not image.info.get("icc_profile")
    # 회전 정보 6 = 시계 방향 90도: 원본 왼쪽(빨강)이 위, 오른쪽(파랑)이 아래로 온다.
    assert close_to(image.getpixel((128, 40)), RED)
    assert close_to(image.getpixel((128, 216)), BLUE)


def test_landscape_photo_keeps_the_middle_square():
    image = opened(photos.normalize_profile_image(encode(halves((600, 200)), "PNG")))
    assert image.size == (256, 256)
    assert close_to(image.getpixel((40, 128)), RED) and close_to(image.getpixel((216, 128)), BLUE)


def test_transparent_png_keeps_transparency():
    source = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    source.paste(Image.new("RGBA", (100, 100), (*RED, 255)), (100, 100))
    image = opened(photos.normalize_profile_image(encode(source, "PNG")))
    assert image.mode == "RGBA"
    assert image.getpixel((5, 5))[3] == 0
    assert image.getpixel((128, 128))[3] == 255


def test_palette_png_with_a_transparent_index_becomes_rgba():
    source = Image.new("P", (300, 300), 0)
    source.putpalette([0, 0, 0, *RED] + [0] * (256 * 3 - 6))
    source.paste(1, (100, 100, 200, 200))
    image = opened(photos.normalize_profile_image(encode(source, "PNG", transparency=0)))
    assert image.mode == "RGBA" and image.getpixel((5, 5))[3] == 0 and close_to(image.getpixel((128, 128)), RED)


@pytest.mark.parametrize("source, fmt", [
    (Image.new("CMYK", (300, 300), (0, 255, 255, 0)), "JPEG"),
    (Image.new("L", (300, 300), 128), "PNG"),
    (Image.new("LA", (300, 300), (128, 255)), "PNG"),
    (Image.new("I;16", (300, 300), 30000), "PNG"),
    (Image.new("RGB", (1, 1), RED), "PNG"),
    (Image.new("RGB", (3000, 40), BLUE), "WEBP"),
])
def test_other_color_modes_and_extreme_shapes_still_become_one_square_webp(source, fmt):
    image = opened(photos.normalize_profile_image(encode(source, fmt)))
    assert image.format == "WEBP" and image.size == (256, 256) and image.mode in {"RGB", "RGBA"}


def test_moving_webp_keeps_only_the_first_frame():
    frames = [Image.new("RGB", (300, 300), RED), Image.new("RGB", (300, 300), BLUE)]
    source = encode(frames[0], "WEBP", save_all=True, append_images=frames[1:], duration=100, loop=0)
    assert getattr(opened(source), "n_frames", 1) == 2
    image = opened(photos.normalize_profile_image(source))
    assert getattr(image, "n_frames", 1) == 1 and close_to(image.getpixel((128, 128)), RED)


def test_stored_photo_is_small():
    noise = Image.effect_noise((2000, 2000), 120).convert("RGB")
    result = photos.normalize_profile_image(encode(noise, "PNG"))
    assert len(result) <= PROFILE_IMAGE_MAX_BYTES // 2


@pytest.mark.parametrize("source, fmt", [
    (Image.new("RGB", (300, 300), RED), "GIF"),
    (Image.new("RGB", (300, 300), RED), "BMP"),
    (Image.new("RGB", (300, 300), RED), "TIFF"),
    (Image.new("RGBA", (64, 64), RED), "ICO"),
])
def test_formats_other_than_jpeg_png_webp_are_not_even_opened(source, fmt):
    # Content-Type 은 맞게 적고 본문만 다른 형식이면 '읽지 못함' 이다 (화면은 이런 파일을 JPEG 으로 바꿔 보낸다).
    with pytest.raises(ApiError) as error:
        photos.normalize_profile_image(encode(source, fmt))
    assert (error.value.status_code, error.value.code) == (422, "PROFILE_IMAGE_INVALID")


def test_ico_is_never_tried_because_it_decodes_while_opening(monkeypatch):
    # 2026-12-05 검토: ICO 해석기는 열자마자 안에 든 PNG 를 다 풀어서, 형식 · 화소 검사보다 먼저 메모리를 쓴다.
    from PIL import IcoImagePlugin
    tried = []

    def spy(self):
        tried.append(self)
        raise SyntaxError("spy")

    monkeypatch.setattr(IcoImagePlugin.IcoImageFile, "_open", spy)
    with pytest.raises(ApiError):
        photos.normalize_profile_image(encode(Image.new("RGBA", (64, 64), RED), "ICO"))
    assert tried == []


def test_camera_jpeg_with_a_preview_picture_mpo_is_a_jpeg():
    # 2026-12-05 검토: 미리보기 그림이 더 든 JPEG 은 Pillow 가 MPO 로 열어서, 지금까지는 'JPG 아님' 으로 잘못 막았다.
    frames = [Image.new("RGB", (300, 300), RED), Image.new("RGB", (160, 120), BLUE)]
    source = encode(frames[0], "MPO", save_all=True, append_images=frames[1:])
    assert Image.open(io.BytesIO(source)).format == "MPO"
    image = opened(photos.normalize_profile_image(source))
    assert image.size == (256, 256) and close_to(image.getpixel((128, 128)), RED)


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_broken_exif_keeps_the_photo_instead_of_a_server_error(fmt):
    # 2026-12-05 검토: 깨진 EXIF 는 회전을 읽거나 다시 쓰다가 struct.error 가 나서 500 이 됐다. 회전 정보만 무시한다.
    image = opened(photos.normalize_profile_image(encode(halves(), fmt, exif=b"II*\x00\x08\x00")))
    assert image.size == (256, 256)
    assert close_to(image.getpixel((40, 128)), RED) and close_to(image.getpixel((216, 128)), BLUE)


@pytest.mark.parametrize("data", [
    b"not an image at all",
    b"\xff\xd8\xff\xe0" + b"\x00" * 64,
    encode(Image.new("RGB", (300, 300), RED), "JPEG")[:200],
    encode(Image.new("RGB", (300, 300), RED), "PNG")[:-30],
])
def test_broken_files_are_refused_without_a_server_error(data):
    with pytest.raises(ApiError) as error:
        photos.normalize_profile_image(data)
    assert (error.value.status_code, error.value.code) == (422, "PROFILE_IMAGE_INVALID")


def test_too_many_pixels_are_refused_before_decoding(monkeypatch):
    monkeypatch.setattr(photos, "SOURCE_MAX_PIXELS", 300 * 300 - 1)
    for fmt in ("PNG", "JPEG", "WEBP"):
        with pytest.raises(ApiError) as error:
            photos.normalize_profile_image(encode(Image.new("RGB", (300, 300), RED), fmt))
        assert (error.value.status_code, error.value.code) == (413, "PROFILE_IMAGE_TOO_LARGE")


def test_jpeg_has_the_same_pixel_budget_even_when_it_could_decode_reduced(monkeypatch):
    # 2026-12-05 검토: draft 는 짧은 변이 1024px 보다 짧으면 못 줄이고, 프로그레시브 JPEG 은 줄여 풀어도 원본 크기
    # 계수 버퍼를 잡는다. 그래서 JPEG 에 더 큰 한도를 주지 않는다 (줄여 풀기는 빨리 풀려고만 쓴다).
    monkeypatch.setattr(photos, "SOURCE_MAX_PIXELS", 300_000 - 1)
    for size, options in (((3000, 100), {}), ((600, 500), {"progressive": True})):
        with pytest.raises(ApiError) as error:
            photos.normalize_profile_image(encode(Image.new("RGB", size, RED), "JPEG", **options))
        assert (error.value.status_code, error.value.code) == (413, "PROFILE_IMAGE_TOO_LARGE")


def with_comment(jpeg: bytes, payload: bytes) -> bytes:
    """JPEG 머리 (SOI) 바로 뒤에 설명 (COM) 조각을 넣는다."""
    return jpeg[:2] + b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload + jpeg[2:]


def test_jpeg_with_too_many_scans_is_refused_before_decoding():
    # 2026-12-05 검토: 스캔을 수만 개 넣은 1MB JPEG 은 푸는 데 1분 넘게 걸린다. 보통 사진은 1~20개.
    base = encode(Image.new("RGB", (64, 64), RED), "JPEG")
    assert opened(photos.normalize_profile_image(with_comment(base, b"\xff\xda" * 60))).size == (256, 256)
    with pytest.raises(ApiError) as error:
        photos.normalize_profile_image(with_comment(base, b"\xff\xda" * 70))
    assert (error.value.status_code, error.value.code) == (422, "PROFILE_IMAGE_INVALID")
    progressive = encode(Image.new("RGB", (640, 480), RED), "JPEG", progressive=True)
    assert 1 < progressive.count(b"\xff\xda") <= photos.JPEG_MAX_SCANS
    assert opened(photos.normalize_profile_image(progressive)).size == (256, 256)


def png_header_only(width: int, height: int) -> bytes:
    """그림 데이터는 거의 없이 머리말에만 가로세로를 적은 PNG."""
    tiny = encode(Image.new("1", (1, 1)), "PNG")
    ihdr = tiny.index(b"IHDR")
    header = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    crc = zlib.crc32(b"IHDR" + header + tiny[ihdr + 12:ihdr + 17]).to_bytes(4, "big")
    return tiny[:ihdr + 4] + header + tiny[ihdr + 12:ihdr + 17] + crc + tiny[ihdr + 21:]


def test_pixel_budget_is_read_from_the_header_before_decoding():
    # 1600만 화소는 Pillow 자체 폭탄 검사 (약 8950만) 아래라 우리 검사만 막는다. 풀어 봤다면 데이터가 없어 422 였다.
    with pytest.raises(ApiError) as error:
        photos.normalize_profile_image(png_header_only(4000, 4000))
    assert (error.value.status_code, error.value.code) == (413, "PROFILE_IMAGE_TOO_LARGE")


def test_decompression_bomb_header_is_refused():
    with pytest.raises(ApiError) as error:
        photos.normalize_profile_image(png_header_only(40000, 40000))
    assert error.value.status_code in {413, 422}


def test_photos_are_decoded_one_at_a_time_and_waiting_does_not_hold_a_thread(monkeypatch):
    # 2026-12-05 검토: 기다리는 업로드가 스레드를 쥐면, 모든 요청이 같이 쓰는 스레드 (기본 40개) 가 모자랄 수 있다.
    running, peak = [0], [0]
    count = threading.Lock()

    def slow(data):
        with count:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with count:
            running[0] -= 1
        return data

    async def read(request):
        return request

    monkeypatch.setattr(photos, "normalize_profile_image", slow)
    monkeypatch.setattr(photos, "read_upload", read)

    async def case():
        tasks = [asyncio.ensure_future(photos.prepare_upload(index)) for index in range(4)]
        await asyncio.sleep(0.02)
        borrowed = anyio.to_thread.current_default_thread_limiter().borrowed_tokens
        return await asyncio.gather(*tasks), borrowed

    results, borrowed = asyncio.run(case())
    assert results == [0, 1, 2, 3] and peak[0] == 1 and borrowed == 0


# ---------- API ----------

@pytest.fixture
def photo_api():
    user = UserAccount(
        user_id=23, nickname="공룡", auth_provider="kakao", provider_user_id="synthetic-23",
        account_status="active", onboarding_completed_at=datetime.now(timezone.utc),
    )
    async def execute(statement, *args, **kwargs):
        # 쓰기 직전 회원 줄 잠그기 (SELECT ... FOR UPDATE) 는 이 회원을 다시 읽어 온다.
        result = MagicMock(rowcount=1)
        result.scalar_one_or_none.return_value = user
        return result

    db = SimpleNamespace(
        execute=AsyncMock(side_effect=execute), scalar=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock(),
    )
    sessions: dict[str, SimpleNamespace] = {}

    async def override_get_db():
        yield db

    async def override_get_context(request: Request):
        raw = request.cookies.get(settings.session_cookie_name)
        row = sessions.get(raw or "")
        if row is None:
            return None
        return AuthContext(session=row, raw_token=raw, user=user)

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_optional_auth_context] = override_get_context
    with TestClient(app) as client:
        def login() -> str:
            raw = create_session_id()
            sessions[raw] = SimpleNamespace(
                user_id=user.user_id, session_state="active", revoked_at=None,
                csrf_token_hash=hash_token(csrf_token_for_session(raw)),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            )
            client.cookies.set(settings.session_cookie_name, raw)
            return csrf_token_for_session(raw)
        yield SimpleNamespace(client=client, user=user, db=db, login=login)
    app.dependency_overrides.clear()


def statements(db) -> list[str]:
    return [str(call.args[0].compile(dialect=postgresql.dialect())) for call in db.execute.await_args_list]


def test_upload_saves_one_redrawn_photo_and_returns_its_versioned_address(photo_api):
    csrf = photo_api.login()
    response = photo_api.client.put(
        UPLOAD, content=phone_jpeg(), headers={"Content-Type": "image/jpeg", "X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    saved = photo_api.db.execute.await_args.args[0]
    params = saved.compile(dialect=postgresql.dialect()).params
    stored = params["image_data"]
    assert opened(stored).format == "WEBP" and params["image_sha256"] == hashlib.sha256(stored).hexdigest()
    assert params["user_id"] == 23
    sql = str(saved.compile(dialect=postgresql.dialect()))
    assert "INSERT INTO user_profile_image" in sql and "ON CONFLICT (user_id) DO UPDATE" in sql
    url = f"/api/v1/users/23/profile-image?v={params['image_sha256'][:16]}"
    assert response.json()["profileImageUrl"] == url == photo_api.user.profile_image_url
    assert response.json()["profileImageId"] is None
    lock, _ = statements(photo_api.db)
    assert "FROM user_account" in lock and lock.endswith("FOR UPDATE")
    assert photo_api.db.commit.await_count == 2


def test_upload_lets_the_db_connection_go_before_reading_the_photo_and_locks_the_member_before_writing(
    photo_api, monkeypatch,
):
    # 2026-12-05 검토: 운영 API 는 DB 연결이 2개뿐이다. 사진을 받고 푸는 동안 (느린 망이면 수십 초) 연결을 쥐면
    # 다른 요청이 다 멈춘다. 그리고 인증 때 읽은 회원 값은 낡았을 수 있어서 쓰기 직전에 잠그고 새로 읽는다.
    from app.api.v1.users.me import router as profile_router
    events = []
    photo_api.db.commit.side_effect = lambda: events.append("commit")
    read_row = photo_api.db.execute.side_effect

    async def execute(statement, *args, **kwargs):
        events.append("lock" if getattr(statement, "_for_update_arg", None) is not None else "write")
        return await read_row(statement, *args, **kwargs)

    async def prepare(request):
        events.append("photo")
        return b"RIFF....WEBPVP8 synthetic"

    photo_api.db.execute.side_effect = execute
    monkeypatch.setattr(profile_router, "prepare_upload", prepare)
    csrf = photo_api.login()
    response = photo_api.client.put(UPLOAD, content=b"jpeg", headers={"Content-Type": "image/jpeg", "X-CSRF-Token": csrf})
    assert response.status_code == 200, response.text
    assert events == ["commit", "photo", "lock", "write", "commit"]


@pytest.mark.parametrize("content_type", ["image/gif", "application/json", "text/plain", ""])
def test_upload_refuses_other_content_types_with_its_own_message(photo_api, content_type):
    csrf = photo_api.login()
    headers = {"X-CSRF-Token": csrf, **({"Content-Type": content_type} if content_type else {})}
    response = photo_api.client.put(UPLOAD, content=b"GIF89a....", headers=headers)
    assert response.status_code == 415
    assert response.json()["code"] == "PROFILE_IMAGE_TYPE_UNSUPPORTED"
    photo_api.db.execute.assert_not_awaited()


def test_upload_refuses_more_than_5mb_whether_declared_or_streamed(photo_api):
    csrf = photo_api.login()
    headers = {"Content-Type": "image/jpeg", "X-CSRF-Token": csrf}
    declared = photo_api.client.put(UPLOAD, content=b"\xff" * (photos.UPLOAD_MAX_BYTES + 1), headers=headers)
    assert declared.status_code == 413 and declared.json()["code"] == "PROFILE_IMAGE_TOO_LARGE"

    def chunks():
        for _ in range(6):
            yield b"\xff" * (1024 * 1024)

    streamed = photo_api.client.put(UPLOAD, content=chunks(), headers=headers)
    assert streamed.status_code == 413 and streamed.json()["code"] == "PROFILE_IMAGE_TOO_LARGE"
    photo_api.db.execute.assert_not_awaited()


@pytest.mark.parametrize("body", [b"", b"definitely not a photo"])
def test_upload_refuses_empty_or_unreadable_files(photo_api, body):
    csrf = photo_api.login()
    response = photo_api.client.put(UPLOAD, content=body, headers={"Content-Type": "image/png", "X-CSRF-Token": csrf})
    assert response.status_code == 422 and response.json()["code"] == "PROFILE_IMAGE_INVALID"
    photo_api.db.execute.assert_not_awaited()


def test_upload_and_delete_need_a_session_and_the_csrf_token(photo_api):
    body = encode(Image.new("RGB", (300, 300), RED), "PNG")
    assert photo_api.client.put(UPLOAD, content=body, headers={"Content-Type": "image/png"}).status_code == 401
    assert photo_api.client.delete(UPLOAD).status_code == 401
    photo_api.login()
    for response in (
        photo_api.client.put(UPLOAD, content=body, headers={"Content-Type": "image/png"}),
        photo_api.client.put(UPLOAD, content=body, headers={"Content-Type": "image/png", "X-CSRF-Token": "wrong"}),
        photo_api.client.delete(UPLOAD),
    ):
        assert response.status_code == 403 and response.json()["code"] == "CSRF_INVALID"
    photo_api.db.execute.assert_not_awaited()


def test_other_write_apis_still_accept_only_json(photo_api):
    csrf = photo_api.login()
    for method, path in (("PUT", "/api/v1/contents/1/preference"), ("PATCH", "/api/v1/users/me"),
                         ("POST", UPLOAD), ("PATCH", UPLOAD)):
        response = photo_api.client.request(
            method, path, content=b"\xff\xd8", headers={"Content-Type": "image/jpeg", "X-CSRF-Token": csrf},
        )
        assert response.status_code == 415, (method, path)
        assert response.json()["code"] == "UNSUPPORTED_MEDIA_TYPE"


def test_delete_and_patch_null_remove_the_photo(photo_api):
    csrf = photo_api.login()
    photo_api.user.profile_image_url = "/api/v1/users/23/profile-image?v=0123456789abcdef"
    assert photo_api.client.get("/api/v1/users/me").json()["profileImageUrl"] == photo_api.user.profile_image_url

    deleted = photo_api.client.delete(UPLOAD, headers={"X-CSRF-Token": csrf})
    assert deleted.status_code == 200 and deleted.json()["profileImageUrl"] is None
    # 회원 줄을 먼저 잠그고 (운영자 명령 · 탈퇴 정리와 같은 순서) 사진 줄을 지운다.
    lock, remove = statements(photo_api.db)
    assert "FROM user_account" in lock and lock.endswith("FOR UPDATE")
    assert remove.startswith("DELETE FROM user_profile_image WHERE user_profile_image.user_id = ")

    photo_api.user.profile_image_url = "/api/v1/users/23/profile-image?v=0123456789abcdef"
    patched = photo_api.client.patch("/api/v1/users/me", json={"profileImageId": None}, headers={"X-CSRF-Token": csrf})
    assert patched.status_code == 200 and patched.json()["profileImageUrl"] is None
    assert len(statements(photo_api.db)) == 4
    assert statements(photo_api.db)[2].endswith("FOR UPDATE") and statements(photo_api.db)[3].startswith("DELETE FROM user_profile_image")
    assert photo_api.db.commit.await_count == 2

    by_number = photo_api.client.patch("/api/v1/users/me", json={"profileImageId": 501}, headers={"X-CSRF-Token": csrf})
    assert by_number.status_code == 404 and by_number.json()["code"] == "IMAGE_NOT_FOUND"


def test_nickname_only_patch_keeps_the_photo(photo_api, monkeypatch):
    from app.api.v1.users.me import router as profile_router
    monkeypatch.setattr(profile_router, "reject_taken_nickname", AsyncMock())
    csrf = photo_api.login()
    photo_api.user.profile_image_url = "/api/v1/users/23/profile-image?v=0123456789abcdef"
    patched = photo_api.client.patch("/api/v1/users/me", json={"nickname": "새이름"}, headers={"X-CSRF-Token": csrf})
    assert patched.status_code == 200 and patched.json()["profileImageUrl"] == photo_api.user.profile_image_url
    photo_api.db.execute.assert_not_awaited()


def stored(data=b"RIFF....WEBPVP8 synthetic") -> photos.StoredImage:
    return photos.StoredImage(data=data, sha256=hashlib.sha256(data).hexdigest())


def test_members_see_a_photo_and_browsers_keep_it_while_the_version_matches(photo_api, monkeypatch):
    image = stored()
    finder = AsyncMock(return_value=image)
    monkeypatch.setattr(profile_image_route, "find_visible_profile_image", finder)
    photo_api.login()

    fresh = photo_api.client.get(f"/api/v1/users/77/profile-image?v={image.version}")
    assert fresh.status_code == 200 and fresh.content == image.data
    assert fresh.headers["content-type"] == "image/webp"
    assert fresh.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert fresh.headers["etag"] == f'"{image.sha256}"'
    assert fresh.headers["x-content-type-options"] == "nosniff"
    assert finder.await_args.args[1] == 77

    for stale in ("/api/v1/users/77/profile-image", "/api/v1/users/77/profile-image?v=0000000000000000",
                  f"/api/v1/users/77/profile-image?v={image.version[:8]}"):
        response = photo_api.client.get(stale)
        assert response.status_code == 200 and response.headers["cache-control"] == "private, no-cache"

    again = photo_api.client.get("/api/v1/users/77/profile-image", headers={"If-None-Match": f'"{image.sha256}"'})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == f'"{image.sha256}"'


def test_missing_or_hidden_photos_are_404_and_never_cached(photo_api, monkeypatch):
    monkeypatch.setattr(profile_image_route, "find_visible_profile_image", AsyncMock(return_value=None))
    photo_api.login()
    response = photo_api.client.get("/api/v1/users/77/profile-image?v=0123456789abcdef")
    assert response.status_code == 404 and response.json()["code"] == "PROFILE_IMAGE_NOT_FOUND"
    assert response.headers["cache-control"] == "private, no-store"


def test_photos_are_only_for_logged_in_members(photo_api, monkeypatch):
    monkeypatch.setattr(profile_image_route, "find_visible_profile_image", AsyncMock(return_value=stored()))
    response = photo_api.client.get("/api/v1/users/77/profile-image")
    assert response.status_code == 401 and response.headers["cache-control"] == "private, no-store"
    photo_api.user.onboarding_completed_at = None
    photo_api.login()
    response = photo_api.client.get("/api/v1/users/77/profile-image")
    assert response.status_code == 403 and response.json()["code"] == "ONBOARDING_REQUIRED"


@pytest.mark.parametrize("path", ["/api/v1/users/0/profile-image", "/api/v1/users/me/profile-image",
                                  "/api/v1/users/-1/profile-image", "/api/v1/users/99999999999999999999/profile-image"])
def test_photo_address_takes_only_a_member_number(photo_api, monkeypatch, path):
    finder = AsyncMock(return_value=stored())
    monkeypatch.setattr(profile_image_route, "find_visible_profile_image", finder)
    photo_api.login()
    response = photo_api.client.get(path)
    assert response.status_code in {404, 405, 422}
    assert response.headers["cache-control"] == "private, no-store"
    finder.assert_not_awaited()


def test_openapi_documents_the_raw_photo_body():
    operation = app.openapi()["paths"]["/api/v1/users/me/profile-image"]["put"]
    assert set(operation["requestBody"]["content"]) == {"image/jpeg", "image/png", "image/webp"}
    assert {"413", "415", "422"} <= set(operation["responses"])


# ---------- 저장 · 보여 주기 쿼리 ----------

def test_visible_photo_query_hides_withdrawn_and_suspended_members():
    async def case():
        db = SimpleNamespace(execute=AsyncMock(return_value=MagicMock(one_or_none=MagicMock(return_value=None))))
        assert await photos.find_visible_profile_image(db, 77) is None
        sql = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        assert "JOIN user_account ON user_account.user_id = user_profile_image.user_id" in sql
        assert "user_profile_image.user_id = 77" in sql
        assert "user_account.account_status IN ('active', 'warned')" in sql

    asyncio.run(case())

def test_photo_visibility_matches_the_debate_nickname_rule():
    assert photos.VISIBLE_ACCOUNT_STATUSES == debate_service.ACTIVE_STATUSES


def test_visible_photo_returns_bytes_and_version():
    async def case():
        row = SimpleNamespace(image_data=memoryview(b"webp-bytes"), image_sha256="a" * 64)
        db = SimpleNamespace(execute=AsyncMock(return_value=MagicMock(one_or_none=MagicMock(return_value=row))))
        image = await photos.find_visible_profile_image(db, 77)
        assert image == photos.StoredImage(data=b"webp-bytes", sha256="a" * 64) and image.version == "a" * 16

    asyncio.run(case())

# ---------- 운영자 삭제 ----------

def operator_db(user, had_image):
    found = MagicMock()
    found.scalar_one_or_none.return_value = user
    return SimpleNamespace(execute=AsyncMock(side_effect=[found, MagicMock(rowcount=1)]),
                           scalar=AsyncMock(return_value=1 if had_image else 0))


def test_operator_preview_changes_nothing_and_does_not_lock():
    async def case():
        user = SimpleNamespace(user_id=23, profile_image_url="/api/v1/users/23/profile-image?v=0123456789abcdef")
        db = operator_db(user, had_image=True)
        report = await photos.remove_profile_image_for_operator(db, user_id=23, apply=False)
        assert report == {"mode": "dry_run", "user_id": 23, "account_found": True, "had_image": True, "removed": False}
        assert db.execute.await_count == 1 and "FOR UPDATE" not in str(db.execute.await_args_list[0].args[0])
        assert user.profile_image_url is not None

    asyncio.run(case())

def test_operator_apply_locks_the_member_then_removes_the_photo():
    async def case():
        user = SimpleNamespace(user_id=23, profile_image_url="/api/v1/users/23/profile-image?v=0123456789abcdef")
        db = operator_db(user, had_image=True)
        report = await photos.remove_profile_image_for_operator(db, user_id=23, apply=True)
        assert report == {"mode": "apply", "user_id": 23, "account_found": True, "had_image": True, "removed": True}
        first, second = (str(call.args[0].compile(dialect=postgresql.dialect())) for call in db.execute.await_args_list)
        assert "FOR UPDATE" in first and second.startswith("DELETE FROM user_profile_image")
        assert user.profile_image_url is None

    asyncio.run(case())

def test_operator_reports_unknown_members_and_members_without_photos():
    async def case():
        missing = operator_db(None, had_image=False)
        assert await photos.remove_profile_image_for_operator(missing, user_id=99, apply=True) == {
            "mode": "apply", "user_id": 99, "account_found": False, "had_image": False, "removed": False}
        plain = SimpleNamespace(user_id=24, profile_image_url=None)
        db = operator_db(plain, had_image=False)
        assert (await photos.remove_profile_image_for_operator(db, user_id=24, apply=True))["removed"] is False
        assert db.execute.await_count == 1

    asyncio.run(case())

def test_operator_command_needs_a_positive_member_number():
    assert remove_job.positive_id("12") == 12
    for value in ("0", "-3"):
        with pytest.raises(Exception):
            remove_job.positive_id(value)

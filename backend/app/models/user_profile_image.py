"""회원 프로필 사진 (회원당 한 장).

2026-12-05 결정: 사진은 서버 폴더가 아니라 이 작은 표에 둔다. 운영 API 컨테이너가 읽기 전용이고,
서버가 256px WEBP (보통 20KB 안팎) 로 다시 만든 것만 넣어서 공용 DB 를 거의 늘리지 않는다.
회원 줄이 지워지면 (탈퇴 30일 뒤 정리) 사진도 같이 지워진다.
"""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, LargeBinary, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# 저장하는 사진 한 장의 상한. 256px 정사각형 WEBP 는 원본이 아무리 복잡해도 이보다 훨씬 작다.
PROFILE_IMAGE_MAX_BYTES = 256 * 1024


class UserProfileImage(Base):
    __tablename__ = "user_profile_image"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("user_account.user_id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    # 목록 · 프로필 조회에서 그림 바이트까지 읽지 않게 미뤄 둔다 (content_slide.image_data 와 같은 방식).
    image_data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
    image_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            f"length(image_data) BETWEEN 1 AND {PROFILE_IMAGE_MAX_BYTES}",
            name="ck_user_profile_image_size",
        ),
        CheckConstraint("length(image_sha256) = 64", name="ck_user_profile_image_hash_length"),
    )

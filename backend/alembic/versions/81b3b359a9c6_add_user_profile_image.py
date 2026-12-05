"""프로필 사진 표 (회원당 한 장)

Revision ID: 81b3b359a9c6
Revises: c3f7a9e1d264
Create Date: 2026-12-05

2026-12-05 결정: 프로필 사진은 서버 폴더 대신 DB 작은 표에 둔다 (운영 API 컨테이너가 읽기 전용).
서버가 256px WEBP 로 다시 만든 것만 넣으므로 한 장이 보통 20KB 안팎이고 상한은 256KB 다.
새 표 하나만 더하고 기존 표는 건드리지 않는다. user_account.profile_image_url 칸은 원래 있던 것을
그대로 쓴다 (사진 주소 + 버전). 회원 줄이 지워지면 (탈퇴 30일 뒤 정리) 사진도 같이 지워진다.
되돌릴 때: 회원이 올린 사진이 하나라도 있으면 downgrade 를 거부한다 (지우면 다시 만들 수 없다).
PostgreSQL 전용이다 (SQLite 테스트는 a67ddf3dc55f까지만 만든다).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "81b3b359a9c6"
down_revision: str | Sequence[str] | None = "c3f7a9e1d264"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# app/models/user_profile_image.py 의 PROFILE_IMAGE_MAX_BYTES 와 같은 값 (migration 은 바뀌어 가는 모델을 가져오지 않는다).
PROFILE_IMAGE_MAX_BYTES = 256 * 1024
# 외래 키를 걸 때 user_account 를 잠깐 잠근다. 운영 API 가 회원 줄을 붙잡고 있으면 기다리지 않고 실패한다. 다시 돌리면 된다.
LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    op.create_table(
        "user_profile_image",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("image_data", sa.LargeBinary(), nullable=False),
        sa.Column("image_sha256", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_user_profile_image"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user_account.user_id"], name="fk_user_profile_image_user_id", ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            f"length(image_data) BETWEEN 1 AND {PROFILE_IMAGE_MAX_BYTES}", name="ck_user_profile_image_size",
        ),
        sa.CheckConstraint("length(image_sha256) = 64", name="ck_user_profile_image_hash_length"),
    )


def downgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    # 확인과 지우기 사이에 새 사진이 끼지 않게 먼저 잠근다.
    op.execute("LOCK TABLE user_profile_image IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM user_profile_image) THEN
                RAISE EXCEPTION 'Refusing to discard uploaded profile images';
            END IF;
        END $$;
    """)
    op.drop_table("user_profile_image")

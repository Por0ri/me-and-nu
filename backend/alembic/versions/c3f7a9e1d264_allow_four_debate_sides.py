"""토론 선택지를 4개까지 (3·4번 선택지 칼럼)

Revision ID: c3f7a9e1d264
Revises: 7f843b19debf
Create Date: 2026-11-30

2026-11-30 결정: 주제를 올릴 때 선택지를 2~4개 적을 수 있다 (디자인 3161:21940, 전에는 2개 고정).
debate 표 끝에 3·4번 선택지 이름(비어 있으면 그 선택지가 없는 주제)과 진영 인원 칼럼을 더하고, 그 규칙
(ck_debate_extra_sides)을 건다. 진영(debate_side) · 채팅의 진영(debate_message) 값에는 c · d 를 더 허용한다.
칼럼을 더하고 규칙을 넓히기만 해서 이 revision 전 이미지(선택지 2개 코드)도 그대로 돌아간다 (새 칼럼을 모르고 a · b 만 쓴다).
되돌릴 때: 3·4번 선택지가 있는 주제가 하나라도 있으면 downgrade를 거부한다 (지우면 그 주제의 선택지와 진영이 사라진다).
PostgreSQL 전용이다 (SQLite 테스트는 a67ddf3dc55f까지만 만든다).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "c3f7a9e1d264"
down_revision: str | Sequence[str] | None = "7f843b19debf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SIDE_LABEL_MAX = 20
# app/models/debate.py 의 EXTRA_SIDES_RULE 과 같은 문장 (migration 은 바뀌어 가는 모델을 가져오지 않는다).
# 이름은 비어 있지 않고 넷 다 서로 다르며, 4번은 3번이 있을 때만 있고, 없는 선택지의 진영 인원은 0이다.
EXTRA_SIDES_RULE = (
    "side_c_count >= 0 AND side_d_count >= 0"
    " AND (side_c_label IS NOT NULL OR (side_d_label IS NULL AND side_c_count = 0))"
    " AND (side_d_label IS NOT NULL OR side_d_count = 0)"
    " AND (side_c_label IS NULL OR (side_c_label <> '' AND side_c_label <> side_a_label AND side_c_label <> side_b_label))"
    " AND (side_d_label IS NULL OR (side_d_label <> '' AND side_d_label <> side_a_label AND side_d_label <> side_b_label"
    " AND side_d_label <> side_c_label))"
)
# 운영 API가 토론 표를 오래 붙잡고 있으면 기다리지 않고 실패한다 (API가 멈춰 있지 않게). 다시 돌리면 된다.
LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"


def _allow_sides(sides: str) -> None:
    for table, name in (("debate_side", "ck_debate_side_side"), ("debate_message", "ck_debate_message_side")):
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"side IN ({sides})")


def upgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    for name in ("side_c_label", "side_d_label"):
        op.add_column("debate", sa.Column(name, sa.String(SIDE_LABEL_MAX), nullable=True))
    for name in ("side_c_count", "side_d_count"):
        op.add_column("debate", sa.Column(name, sa.Integer(), server_default="0", nullable=False))
    op.create_check_constraint("ck_debate_extra_sides", "debate", EXTRA_SIDES_RULE)
    _allow_sides("'a', 'b', 'c', 'd'")


def downgrade() -> None:
    op.execute(LOCK_TIMEOUT)
    # 확인과 되돌리기 사이에 3·4번 선택지가 있는 주제나 그 진영이 새로 끼지 않게 먼저 잠근다.
    op.execute("LOCK TABLE debate, debate_side, debate_message IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM debate WHERE side_c_label IS NOT NULL) THEN
                RAISE EXCEPTION 'Refusing to discard debate sides c and d';
            END IF;
        END $$;
    """)
    _allow_sides("'a', 'b'")
    op.drop_constraint("ck_debate_extra_sides", "debate", type_="check")
    for name in ("side_d_count", "side_c_count", "side_d_label", "side_c_label"):
        op.drop_column("debate", name)

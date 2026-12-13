"""Add three explicitly fictional debate examples to a dedicated local test DB.

Only debate/debate_work rows are added. Existing examples, including changed
votes, participation, dates and results, are never reset or reopened. Open and
closed examples bypass opening votes only as fixtures; normal service rules stay
unchanged. DATABASE_URL must be explicit; this module never loads backend/.env.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
import sys

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.migration_policy import SERVICE_SCHEMA_REVISION, service_schema_ready
from app.models import Debate, DebateWork, Entity, Topic
from app.seeds.team_local import TeamLocalError, validate_target


class DebateDemoError(ValueError):
    """Safe diagnostics without credentials or existing user-authored contents."""


@dataclass(frozen=True)
class Example:
    kind: str
    title: str
    description: str
    side_a: str
    side_b: str


EXAMPLES = (
    Example("open", "[로컬 더미] 나루토, 노력과 재능 중 더 중요한 것은?",
            "[로컬 더미] 실제 개설 투표 없이 만든 시연 방입니다. 입장해 채팅과 선택지를 확인하세요.", "노력", "재능"),
    Example("voting", "[로컬 더미] 나루토의 매력은 성장 과정일까, 최종 결전일까?",
            "[로컬 더미] 주제 투표 동작을 확인하는 시연용 주제입니다. 실제 운영 기록이 아닙니다.", "성장 과정", "최종 결전"),
    Example("closed", "[로컬 더미] 나루토, 전략과 힘 중 더 중요한 것은?",
            "[로컬 더미] 결과 화면 시연용입니다. 전략 6표·힘 4표는 예시 수치이며 실제 이용 기록이 아닙니다.", "전략", "힘"),
)
WORK_NAME = "나루토"


def new_values(example: Example, *, topic_id: int, now: datetime) -> dict:
    """Dates use real time, independently of LOCAL_CONTENT_AS_OF."""
    created = now - timedelta(hours=50) if example.kind == "closed" else now
    opened = (now - timedelta(hours=49) if example.kind == "closed"
              else now if example.kind == "open" else None)
    closes = opened + timedelta(hours=48) if opened is not None else None
    return {
        "topic_id": topic_id, "author_user_id": None, "title": example.title,
        "description": example.description, "side_a_label": example.side_a, "side_b_label": example.side_b,
        "side_c_label": None, "side_d_label": None, "status": example.kind, "vote_count": 0,
        "side_a_count": 6 if example.kind == "closed" else 0,
        "side_b_count": 4 if example.kind == "closed" else 0,
        "side_c_count": 0, "side_d_count": 0, "message_count": 0,
        "created_at": created, "updated_at": closes if example.kind == "closed" else now,
        "voting_ends_at": created + timedelta(days=7), "opened_at": opened, "closes_at": closes,
    }


async def seed_debate_demo(db, *, apply: bool = False, now: datetime | None = None) -> dict:
    """Plan every example before adding rows; caller owns transaction and locks."""
    now = now if now is not None else datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise DebateDemoError("The fixture time must include a timezone.")
    now = now.astimezone(timezone.utc)
    topic = await db.scalar(select(Topic).where(Topic.topic_code == "anime", Topic.is_active.is_(True)))
    if topic is None:
        raise DebateDemoError("Prepare the active anime catalog with init-db first.")
    works = (await db.scalars(select(Entity).where(
        Entity.topic_id == topic.topic_id, Entity.entity_type == "anime", Entity.is_active.is_(True),
        Entity.name == WORK_NAME,
    ))).all()
    if len(works) != 1:
        raise DebateDemoError("The active anime catalog must contain exactly one matching demo work.")
    work = works[0]
    plans = []
    for example in EXAMPLES:
        existing = (await db.scalars(select(Debate).where(Debate.title == example.title))).all()
        if len(existing) > 1:
            raise DebateDemoError(f"Duplicate {example.kind} demo titles exist; nothing will be replaced.")
        debate = existing[0] if existing else None
        if debate is not None:
            immutable = {
                "topic_id": topic.topic_id, "author_user_id": None, "description": example.description,
                "side_a_label": example.side_a, "side_b_label": example.side_b,
                "side_c_label": None, "side_d_label": None,
            }
            links = (await db.execute(select(DebateWork.entity_id, DebateWork.topic_id, DebateWork.position)
                                      .where(DebateWork.debate_id == debate.debate_id))).all()
            if (any(getattr(debate, name) != value for name, value in immutable.items())
                    or [tuple(row) for row in links] != [(work.entity_id, topic.topic_id, 0)]):
                raise DebateDemoError(f"The existing {example.kind} demo conflicts with its fixed identity; it will not be changed.")
        plans.append((example, debate))

    created = sum(debate is None for _, debate in plans)
    report = {"mode": "apply" if apply else "dry_run", "created": created,
              "unchanged": len(plans) - created, "work_links_created": created, "items": []}
    for example, debate in plans:
        is_new = debate is None
        if apply and is_new:
            debate = Debate(**new_values(example, topic_id=topic.topic_id, now=now))
            db.add(debate)
            await db.flush()
            db.add(DebateWork(debate_id=debate.debate_id, entity_id=work.entity_id,
                              topic_id=topic.topic_id, position=0))
        report["items"].append({"kind": example.kind, "action": "create" if is_new else "unchanged",
                                "debate_id": debate.debate_id if debate is not None else None,
                                "status": debate.status if debate is not None else example.kind})
    if apply:
        await db.flush()
    return report


async def run(*, expected_database: str, apply: bool = False, database_url: str | None = None) -> dict:
    database_url = database_url if database_url is not None else os.environ.get("DATABASE_URL", "")
    validate_target(database_url, expected_database)
    engine = create_async_engine(database_url, echo=False, hide_parameters=True, connect_args={"connect_timeout": 10})
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
            if not apply:
                await db.execute(text("SET TRANSACTION READ ONLY"))
            else:
                await db.execute(text("SET LOCAL lock_timeout = '5s'"))
                await db.execute(text("SET LOCAL statement_timeout = '30s'"))
            if await db.scalar(text("SELECT current_database()")) != expected_database:
                raise DebateDemoError("Connected database differs from the explicit target.")
            revisions = set((await db.scalars(text("SELECT version_num FROM alembic_version"))).all())
            if not service_schema_ready(revisions):
                raise DebateDemoError(f"Apply service migration {SERVICE_SCHEMA_REVISION} before seeding.")
            if apply:
                await db.execute(text("SELECT pg_advisory_xact_lock(20261213, 3)"))
                # Also serialize normal API writes: a title has no unique index,
                # and catalog eligibility/links must not change during the plan.
                await db.execute(text("LOCK TABLE topic, entity, debate, debate_work IN SHARE ROW EXCLUSIVE MODE"))
            return {"database": expected_database, **await seed_debate_demo(db, apply=apply)}
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--apply", action="store_true", help="Commit additions; default is a read-only preview.")
    args = parser.parse_args()
    try:
        task = run(expected_database=args.expected_database, apply=args.apply)
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                report = runner.run(task)
        else:
            report = asyncio.run(task)
    except (DebateDemoError, TeamLocalError) as error:
        parser.exit(1, f"Debate demo seed stopped: {error}\n")
    except SQLAlchemyError:
        parser.exit(1, "Debate demo seed failed; no changes committed. Check the dedicated local DB and migration.\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

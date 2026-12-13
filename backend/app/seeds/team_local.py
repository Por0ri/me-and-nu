"""Add a local team catalog and login account without replacing existing data.

Run after the service migrations. DATABASE_URL must be explicitly present in the
process environment; this module never loads backend/.env. Preview is read-only.
--catalog-only prepares policies/catalog without touching accounts. The legacy
demo-account mode needs TEAM_LOCAL_PASSWORD once and never resets existing data.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
import re
import sys

from pwdlib import PasswordHash
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.migration_policy import SERVICE_SCHEMA_REVISION, service_schema_ready
from app.models import EntityExternalId, EntityTag, Policy, PreferenceTag, Subtopic, Topic, UserAccount
from app.seeds import menu_works


DEMO_EMAIL = "local-demo@example.com"
POLICY_VERSION = "team-local-v1"
SUBTOPIC_NAME = "애니메이션 정보"
POLICIES = (
    {"policy_type": "terms", "title": "[로컬 테스트] 서비스 이용약관", "is_required": True,
     "content": "각 PC의 로컬 개발 환경에서 가입 및 서비스 흐름을 확인하는 예시 약관입니다. 실제 서비스 약관이 아닙니다."},
    {"policy_type": "privacy", "title": "[로컬 테스트] 개인정보 처리 안내", "is_required": True,
     "content": "로컬 테스트 계정과 선택한 취향은 각 PC의 테스트 DB에 저장됩니다. 실제 서비스의 개인정보 처리방침이 아닙니다."},
    {"policy_type": "advertising", "title": "[로컬 테스트] 광고성 정보 수신 동의", "is_required": False,
     "content": "선택 동의 저장 동작을 확인하기 위한 예시입니다. 실제 광고를 발송하지 않습니다."},
    {"policy_type": "marketing", "title": "[로컬 테스트] 마케팅 정보 수신 동의", "is_required": False,
     "content": "선택 동의 저장 동작을 확인하기 위한 예시입니다. 실제 마케팅에 사용하지 않습니다."},
)


class TeamLocalError(ValueError):
    """A safe error that does not contain credentials or existing row contents."""


def validate_target(database_url: str, expected_database: str) -> None:
    if any(name in os.environ for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")):
        raise TeamLocalError("Unset PGHOSTADDR, PGSERVICE and PGSERVICEFILE; ambient libpq routing is refused.")
    try:
        url = make_url(database_url)
    except (TypeError, ValueError, SQLAlchemyError):
        raise TeamLocalError("An explicit DATABASE_URL is required.") from None
    if (url.drivername != "postgresql+psycopg"
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not url.username or url.port is None or not 1 <= url.port <= 65535
            or url.query or url.database != expected_database
            or not re.fullmatch(r"[a-z][a-z0-9_]*_test", expected_database or "")
            or any(word in expected_database for word in ("main", "prod"))):
        raise TeamLocalError("Only an exactly matching loopback PostgreSQL *_test database is allowed.")


def require_additive(works: dict, chips: dict) -> None:
    if (works.get("updated", 0) or chips.get("chips_updated", 0)
            or chips.get("chips_deactivated") or chips.get("links_removed", 0)):
        raise TeamLocalError("Catalog changes would replace existing values, deactivate tags, or remove links; review them separately.")


def validate_existing_account(user: UserAccount) -> None:
    if (user.email != DEMO_EMAIL or user.auth_provider != "local"
            or user.provider_user_id is not None or not user.hashed_password
            or user.account_status != "active"):
        raise TeamLocalError("The demo email is already used by an incompatible account; it will not be changed.")


def validate_new_password(password: str | None) -> None:
    if password is None or not 8 <= len(password) <= 128 or not password.strip():
        raise TeamLocalError("Set TEAM_LOCAL_PASSWORD to 8–128 characters to create the demo account.")


async def plan_base(db, *, password: str | None, now: datetime, catalog_only: bool = False) -> dict:
    topic = await db.scalar(select(Topic).where(Topic.topic_code == "anime"))
    if topic is not None and not topic.is_active:
        raise TeamLocalError("The existing anime topic is inactive; it will not be changed.")
    subtopic = None
    if topic is not None:
        matches = (await db.scalars(select(Subtopic).where(
            Subtopic.topic_id == topic.topic_id, Subtopic.parent_subtopic_id.is_(None),
            Subtopic.subtopic_name == SUBTOPIC_NAME,
        ))).all()
        if len(matches) > 1 or (matches and matches[0].depth_level != 1):
            raise TeamLocalError("The local anime subtopic conflicts with existing rows.")
        subtopic = matches[0] if matches else None
    missing_policies, preserved_policies = [], []
    for values in POLICIES:
        rows = (await db.scalars(select(Policy).where(
            Policy.policy_type == values["policy_type"],
        ).order_by(Policy.effective_at.desc(), Policy.policy_id.desc()))).all()
        own = next((row for row in rows if row.policy_version == POLICY_VERSION), None)
        if own is not None and (not own.is_active or own.content_url is not None
                               or any(getattr(own, key) != value for key, value in values.items())):
            raise TeamLocalError("An existing team-local policy differs; it will not be replaced.")
        # SQLite unit fixtures may return naive UTC datetimes; PostgreSQL uses aware values.
        effective = [row for row in rows if row.is_active and
                     (row.effective_at.replace(tzinfo=timezone.utc) if row.effective_at.tzinfo is None
                      else row.effective_at.astimezone(timezone.utc)) <= now]
        if effective:
            if effective[0].is_required != values["is_required"]:
                raise TeamLocalError("An existing policy has incompatible required/optional status.")
            preserved_policies.append(values["policy_type"])
        elif rows:
            raise TeamLocalError("Existing policies are inactive or scheduled; review them before adding test policies.")
        else:
            missing_policies.append(values)
    user = None
    if not catalog_only:
        users = (await db.scalars(select(UserAccount).where(func.lower(UserAccount.email) == DEMO_EMAIL))).all()
        if len(users) > 1:
            raise TeamLocalError("The demo email matches multiple existing accounts.")
        user = users[0] if users else None
        if user is None:
            validate_new_password(password)
        else:
            validate_existing_account(user)
    return {"topic": topic, "subtopic": subtopic, "policies": missing_policies,
            "preserved_policies": preserved_policies, "user": user}


async def plan_catalog(db, *, topic: Topic | None, works: list, chips: list, work_chips: dict) -> tuple[dict, dict]:
    shown = {chip.key for chip in chips if chip.show in menu_works.SHOWN}
    if topic is None:
        if await db.scalar(select(EntityExternalId.entity_id).where(
            EntityExternalId.provider == menu_works.MENU_WORK_PROVIDER,
        ).limit(1)) is not None:
            raise TeamLocalError("Work mappings exist without an anime topic; review them separately.")
        return (
            {"works": len(works), "created": len(works), "updated": 0, "unchanged": 0},
            {"chips_shown": len(shown), "chips_created": len(shown), "chips_updated": 0,
             "chips_deactivated": [], "links_removed": 0,
             "links_added": sum(len(work_chips.get(str(work.menu_work_id), set()) & shown) for work in works)},
        )
    work_report = await menu_works.seed_works(db, works, apply=False)
    chip_report = await menu_works.seed_chips(db, chips, work_chips, apply=False)
    require_additive(work_report, chip_report)
    # The existing importer preview counts only links whose work/tag already
    # exists. Include links involving the new works and tags in this preview.
    current = set((await db.execute(
        select(EntityExternalId.external_id, PreferenceTag.kind, PreferenceTag.code)
        .join(EntityTag, EntityTag.entity_id == EntityExternalId.entity_id)
        .join(PreferenceTag, PreferenceTag.tag_id == EntityTag.tag_id)
        .where(EntityExternalId.provider == menu_works.MENU_WORK_PROVIDER)
    )).all())
    desired = {(str(work.menu_work_id), *key) for work in works
               for key in work_chips.get(str(work.menu_work_id), set()) & shown}
    chip_report["links_added"] = len(desired - current)
    return work_report, chip_report


async def seed_team_local(db, *, works: list, chips: list, work_chips: dict,
                          password: str | None, apply: bool = False, catalog_only: bool = False) -> dict:
    """Read the complete plan first; caller owns transaction and write locks."""
    known = {str(work.menu_work_id) for work in works}
    if set(work_chips) - known:
        raise TeamLocalError("Work-chip mappings reference works absent from the catalog.")
    now = datetime.now(timezone.utc)
    base = await plan_base(db, password=password, now=now, catalog_only=catalog_only)
    work_report, chip_report = await plan_catalog(
        db, topic=base["topic"], works=works, chips=chips, work_chips=work_chips,
    )
    require_additive(work_report, chip_report)
    report = {"mode": "apply" if apply else "dry_run", "topics_created": int(base["topic"] is None),
              "subtopics_created": int(base["subtopic"] is None), "policies_created": len(base["policies"]),
              "policies_preserved": base["preserved_policies"], "accounts_created": int(not catalog_only and base["user"] is None),
              "account": "not_touched" if catalog_only else "created" if base["user"] is None else "preserved",
              "works": work_report, "chips": chip_report}
    if not apply:
        return report
    topic = base["topic"]
    if topic is None:
        topic = Topic(topic_code="anime", topic_name="애니메이션", is_active=True,
                      description="로컬 팀 개발용 관심 분야", sort_order=0)
        db.add(topic)
        await db.flush()
    if base["subtopic"] is None:
        db.add(Subtopic(topic_id=topic.topic_id, subtopic_name=SUBTOPIC_NAME, depth_level=1,
                        linked_content_count=0))
    for values in base["policies"]:
        db.add(Policy(**values, policy_version=POLICY_VERSION, is_active=True, effective_at=now))
    if not catalog_only and base["user"] is None:
        # Same Argon2 implementation as app.core.security, without importing
        # that module's implicit .env/config singleton.
        db.add(UserAccount(email=DEMO_EMAIL, nickname="로컬 데모", auth_provider="local",
                           provider_user_id=None, account_status="active",
                           hashed_password=PasswordHash.recommended().hash(password)))
    await db.flush()
    report["works"] = await menu_works.seed_works(db, works, apply=True)
    report["chips"] = await menu_works.seed_chips(db, chips, work_chips, apply=True)
    require_additive(report["works"], report["chips"])
    return report


async def run(*, expected_database: str, apply: bool = False,
              database_url: str | None = None, password: str | None = None, catalog_only: bool = False) -> dict:
    database_url = database_url if database_url is not None else os.environ.get("DATABASE_URL", "")
    validate_target(database_url, expected_database)
    password = password if password is not None else os.environ.get("TEAM_LOCAL_PASSWORD")
    works = menu_works.load_works(menu_works.WORK_LIST_DIR / "menu_works.csv",
                                 menu_works.WORK_LIST_DIR / "menu_work_entries.csv",
                                 menu_works.WORK_LIST_DIR / "search_aliases.csv")
    chips = menu_works.load_chips(menu_works.CHIP_DIR / "chips.csv")
    work_chips = menu_works.load_work_chips(menu_works.CHIP_DIR / "work_chips.csv", chips)
    engine = create_async_engine(database_url, echo=False, connect_args={"connect_timeout": 10})
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
            if apply:
                await db.execute(text("SET LOCAL lock_timeout = '5s'"))
                await db.execute(text("SELECT pg_advisory_xact_lock(20261028, 1)"))
                await db.execute(text("LOCK TABLE topic, subtopic, policy, user_account, entity, "
                                      "entity_external_id, preference_tag, entity_tag IN SHARE ROW EXCLUSIVE MODE"))
            else:
                await db.execute(text("SET TRANSACTION READ ONLY"))
            if await db.scalar(text("SELECT current_database()")) != expected_database:
                raise TeamLocalError("Connected database differs from the explicit target.")
            revisions = set((await db.scalars(text("SELECT version_num FROM alembic_version"))).all())
            if not service_schema_ready(revisions):
                raise TeamLocalError(f"Apply service migration {SERVICE_SCHEMA_REVISION} before seeding.")
            report = await seed_team_local(db, works=works, chips=chips, work_chips=work_chips,
                                          password=password, apply=apply, catalog_only=catalog_only)
            return {"database": expected_database, **report}
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--apply", action="store_true", help="Commit additions; default is read-only preview.")
    parser.add_argument("--catalog-only", action="store_true", help="Prepare policies and catalog without reading or creating login accounts.")
    args = parser.parse_args()
    try:
        task = run(expected_database=args.expected_database, apply=args.apply, catalog_only=args.catalog_only)
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                report = runner.run(task)
        else:
            report = asyncio.run(task)
    except (TeamLocalError, menu_works.MenuWorksError) as exc:
        parser.exit(1, f"Team local seed stopped: {exc}\n")
    except SQLAlchemyError:
        parser.exit(1, "Team local seed failed; no changes committed. Check the local DB and migration.\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

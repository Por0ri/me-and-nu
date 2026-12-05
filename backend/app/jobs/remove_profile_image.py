"""신고된 프로필 사진을 지웁니다 (운영자가 손으로 실행, 2026-12-05).

사진 신고는 마이페이지 '문의 및 신고'로 받습니다. 운영자가 확인한 뒤 그 회원 번호로 실행합니다.
기본은 미리보기입니다. 대상 DB 이름을 --expected-database 로 정확히 적어야 하고,
--apply 를 붙여야 실제로 지웁니다. 결과에는 회원 번호와 참/거짓만 찍습니다 (사진 · 닉네임은 안 찍음).

    python -m app.jobs.remove_profile_image --expected-database me_nu_checking --user-id 123 --apply

회원은 지운 뒤에도 새 사진을 다시 올릴 수 있습니다. 반복되면 운영정책 제재 절차를 따릅니다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.seeds.menu_works import MenuWorksError, validate_target
from app.services.profile_image_service import remove_profile_image_for_operator


async def run(*, expected_database: str, apply: bool, user_id: int, database_url: str | None = None) -> dict:
    if database_url is None:
        from app.core.config import settings
        database_url = settings.database_url
    validate_target(database_url, expected_database)
    engine = create_async_engine(database_url, echo=False)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
            if not apply:
                await db.execute(text("SET TRANSACTION READ ONLY"))
            return await remove_profile_image_for_operator(db, user_id=user_id, apply=apply)
    finally:
        await engine.dispose()


def positive_id(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("회원 번호는 1 이상이어야 합니다.")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expected-database", required=True, help="대상 DB 이름 (주소 말고 이름만)")
    parser.add_argument("--database-url", help="DB 주소. 없으면 설정값을 씁니다. 화면에 찍지 않습니다.")
    parser.add_argument("--user-id", required=True, type=positive_id, help="사진을 지울 회원 번호")
    parser.add_argument("--apply", action="store_true", help="실제로 지웁니다. 없으면 미리보기입니다.")
    args = parser.parse_args()
    try:
        task = run(expected_database=args.expected_database, apply=args.apply, user_id=args.user_id,
                   database_url=args.database_url)
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                report = runner.run(task)
        else:
            report = asyncio.run(task)
    except MenuWorksError as exc:
        parser.exit(1, f"Profile image removal stopped: {exc}\n")
    except (ValueError, SQLAlchemyError):
        parser.exit(1, "Profile image removal failed; no changes were committed. Check configuration and migrations.\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

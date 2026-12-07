"""챗봇 대화 내역 정리 작업. 서버에서 매시 7분 45초에 실행합니다 (docs/CHATBOT_DESIGN_AND_POLICY.md).

끝난 대화(만든 다음 날 0시, 한국 시각)의 질문·답 글과 근거를 비우고, 언제 몇 번 물었는지와 토큰 수만 남깁니다.
마지막 질문이 1년 지난 대화는 통째로 지웁니다. 자세한 기준은 app/services/chat_purge_service.py 에 있습니다.

기본은 미리보기입니다. 대상 DB 이름을 --expected-database 로 정확히 적어야 하고,
--apply 를 붙여야 실제로 저장합니다. 결과에는 개수만 찍습니다.

토론 정리 작업과 같은 방식으로 스스로 끝납니다: 접속 5초, 잠금 대기 5초, 문장 하나 60초, 전체 180초를 넘으면
실패로 끝납니다. 한 트랜잭션이라 보통은 아무것도 저장되지 않습니다. 커밋하는 순간에 끊기면 이미 저장됐을 수
있지만, 여러 번 돌아도 결과가 같아서 다음 실행이 이어서 합니다. main 서버 타이머(deploy/main/main_chat_purge.py)는
240초 뒤 docker 명령만 끊고 rollout 잠금을 풀기 때문에, 컨테이너 안 작업이 그보다 먼저 끝나야 잠금 약속이
지켜집니다(systemd 제한 8분은 잠금 안 사전 검사와 240초를 합친 것보다 깁니다).

    python -m app.jobs.purge_chat_history --expected-database me_nu_checking --apply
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
from app.services.chat_purge_service import purge_ended_chats

# 서버 타이머의 240초보다 짧게 (deploy/main/main_chat_purge.py 의 runtime.run timeout).
JOB_TIMEOUT_SECONDS = 180


async def run(*, expected_database: str, apply: bool, database_url: str | None = None) -> dict:
    if database_url is None:
        from app.core.config import settings
        database_url = settings.database_url
    validate_target(database_url, expected_database)
    engine = create_async_engine(database_url, echo=False, hide_parameters=True, connect_args={"connect_timeout": 5})
    try:
        async with asyncio.timeout(JOB_TIMEOUT_SECONDS):
            async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
                if not apply:
                    await db.execute(text("SET TRANSACTION READ ONLY"))
                # 끝난 대화에는 API가 쓰지 않는다. 자정을 넘겨 저장되는 답과 겹쳐도 몇 ms면 풀린다.
                # 오래 잡힌 잠금(열어 둔 psql 등) 뒤에 줄 서지 않는다.
                await db.execute(text("SET LOCAL lock_timeout = '5s'"))
                # 처음 실행 때 쌓인 대화를 한꺼번에 비워도 넉넉히 끝나는 값. 프로세스가 갑자기 죽어도 DB 쪽에서 문장이 멈춘다.
                await db.execute(text("SET LOCAL statement_timeout = '60s'"))
                return await purge_ended_chats(db, apply=apply)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expected-database", required=True, help="대상 DB 이름 (주소 말고 이름만)")
    parser.add_argument("--database-url", help="DB 주소. 없으면 설정값을 씁니다. 화면에 찍지 않습니다.")
    parser.add_argument("--apply", action="store_true", help="실제로 저장합니다. 없으면 미리보기입니다.")
    args = parser.parse_args()
    try:
        task = run(expected_database=args.expected_database, apply=args.apply, database_url=args.database_url)
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                report = runner.run(task)
        else:
            report = asyncio.run(task)
    except MenuWorksError as exc:
        parser.exit(1, f"Chat purge stopped: {exc}\n")
    except (ValueError, SQLAlchemyError, TimeoutError):
        # 한 트랜잭션이라 보통은 아무것도 저장되지 않는다. 커밋 순간에 끊기면 저장됐을 수 있지만 다시 돌려도
        # 결과가 같다. 주소·값은 찍지 않는다.
        parser.exit(1, "Chat purge failed or timed out; rerunning is safe and the next run retries.\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

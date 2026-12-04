from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext
from app.core.exceptions import ApiError
from app.core.security import hash_token
from app.models import NotificationSetting, OnboardingAnswersRecord, Tap, TapEntity, TapPreferenceTag, UserAccount
from app.repositories.auth_session_repository import (
    close_session_streams,
    create_auth_session,
    discard_uncommitted_session,
    revoke_auth_session,
    utcnow,
)
from app.repositories.onboarding_repository import add_consumption_types, find_active_topic, lock_user
from app.repositories.policy_repository import add_consent_history, get_current_policies
from app.schemas.onboarding import (
    NICKNAME_BANNED,
    NICKNAME_TAKEN,
    ActiveTopic,
    NicknameCheckResponse,
    OnboardingAnswers,
    OnboardingAnswersV2,
    OnboardingRequest,
    OnboardingResponse,
    OnboardingUser,
    nickname_problem,
)
from app.services.policy_service import validate_consent_inputs
from app.services.onboarding_catalog_service import validate_v2_selection


async def nickname_taken(db: AsyncSession, nickname: str, *, user_id: int) -> bool:
    """Whether another member who finished onboarding uses it (English letters case-insensitively)."""
    taken = await db.scalar(select(UserAccount.user_id).where(
        func.lower(UserAccount.nickname) == nickname.lower(), UserAccount.user_id != user_id,
        UserAccount.onboarding_completed_at.is_not(None)).limit(1))
    return taken is not None


async def reject_taken_nickname(db: AsyncSession, nickname: str, *, user_id: int) -> None:
    """409 NICKNAME_TAKEN when another onboarded member uses it (onboarding completion and the My Page change)."""
    if await nickname_taken(db, nickname, user_id=user_id):
        raise ApiError(409, "NICKNAME_TAKEN", NICKNAME_TAKEN,
                       [{"field": "nickname", "code": "NICKNAME_TAKEN", "message": NICKNAME_TAKEN}])


async def check_nickname(db: AsyncSession, nickname: str, *, user_id: int) -> NicknameCheckResponse:
    value = nickname.strip()
    if problem := nickname_problem(value):
        # 욕설 · 선정적인 말은 규칙 위반(invalid)과 나눠서 알려 준다: 화면이 '2~20자' 대신 알맞은 안내를 보여 준다
        return NicknameCheckResponse(nickname=value, available=False, reason="banned" if problem == NICKNAME_BANNED else "invalid")
    if await nickname_taken(db, value, user_id=user_id):
        return NicknameCheckResponse(nickname=value, available=False, reason="taken")
    return NicknameCheckResponse(nickname=value, available=True)


async def complete_onboarding(
    db: AsyncSession,
    *,
    context: AuthContext,
    payload: OnboardingRequest,
) -> tuple[OnboardingResponse, str]:
    new_session = None
    try:
        user = await lock_user(db, context.session.user_id)
        if user is None:
            raise ApiError(401, "AUTH_REQUIRED", "사용자 정보를 찾을 수 없습니다.")
        if user.onboarding_completed_at is not None:
            raise ApiError(409, "ONBOARDING_ALREADY_COMPLETED", "온보딩이 이미 완료되었습니다.")
        policies = await get_current_policies(db)
        if not policies:
            raise ApiError(409, "STATE_CONFLICT", "활성 정책이 없습니다. 로컬 정책 seed를 실행해 주세요.")
        submitted = validate_consent_inputs(payload.consents, policies, require_all=True)

        topic = await find_active_topic(db, payload.topic_id)
        if topic is None:
            raise ApiError(404, "TOPIC_NOT_FOUND", "Topic을 찾을 수 없습니다.")

        if isinstance(payload.answers, OnboardingAnswersV2):
            await validate_v2_selection(db, topic.topic_id, payload.answers)

        # The check before Q1 holds nothing, so someone may have finished with it since.
        await reject_taken_nickname(db, payload.nickname, user_id=user.user_id)
        user.nickname = payload.nickname
        user.onboarding_completed_at = utcnow()
        for consent_type, item in submitted.items():
            add_consent_history(
                db,
                user_id=user.user_id,
                consent_type=consent_type,
                policy_version=item.policy_version,
                agreed=item.agreed,
            )
        tap = Tap(user_id=user.user_id, topic_id=topic.topic_id)
        db.add(tap)
        await db.flush()
        if isinstance(payload.answers, OnboardingAnswersV2):
            types = list(payload.answers.consumption_types)   # tapped order = ranking, never sorted
            answers = OnboardingAnswersRecord(
                tap_id=tap.tap_id, schema_version=2,
                consumption_type=types[0],   # rank 1: the column the production main code and admin read
                q1_choice=None, q2_choice=None,
            )
            add_consumption_types(db, tap.tap_id, types)
            for entity_id in sorted(payload.answers.favorite_entity_ids):
                db.add(TapEntity(
                    tap_id=tap.tap_id, entity_id=entity_id,
                    topic_id=topic.topic_id, source="onboarding",
                ))
            for tag_id in sorted(payload.answers.preference_tag_ids):
                db.add(TapPreferenceTag(tap_id=tap.tap_id, tag_id=tag_id, topic_id=topic.topic_id))
            response_answers = OnboardingAnswersV2(
                version=2,
                favorite_entity_ids=sorted(payload.answers.favorite_entity_ids),
                preference_tag_ids=sorted(payload.answers.preference_tag_ids),
                consumption_types=types,   # consumptionType is filled with rank 1
            )
        else:
            answers = OnboardingAnswersRecord(
                tap_id=tap.tap_id, schema_version=1,
                q1_choice=payload.answers.q1, q2_choice=payload.answers.q2,
            )
            response_answers = OnboardingAnswers(q1=payload.answers.q1, q2=payload.answers.q2)
        db.add(answers)

        db.add(NotificationSetting(user_id=user.user_id))
        # Validate all onboarding writes before rotating an external session.
        await db.flush()
        await revoke_auth_session(context.session, store=context.session_store)
        new_session, raw_token = await create_auth_session(
            db, user_id=user.user_id, session_state="active", store=context.session_store
        )
        await db.commit()
        close_session_streams(hash_token(context.raw_token))

        active_topic = ActiveTopic(
            id=topic.topic_id,
            code=topic.topic_code,
            name=topic.topic_name,
            subtopic_ids=[],
        )
        return (
            OnboardingResponse(
                user=OnboardingUser(id=user.user_id, account_type=user.account_type),
                onboarding_completed=True,
                active_topic=active_topic,
                answers=response_answers,
            ),
            raw_token,
        )
    except Exception:
        await db.rollback()
        await discard_uncommitted_session(new_session, store=context.session_store)
        raise

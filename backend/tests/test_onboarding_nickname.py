"""Nickname rule (2~20 Korean, English or digit characters, no profanity, no word that passes for the operator or
me;nu) and uniqueness among onboarded members, at onboarding and on the My Page profile change (PATCH /users/me), on
the disposable SQLite flow of test_oauth_postgres_flow."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import UserAccount
from app.schemas.onboarding import NICKNAME_BANNED, OnboardingRequest, is_reserved_nickname, nickname_problem
from test_oauth_postgres_flow import onboarding_flow, pending_onboarding, postgres_flow, signup_request  # noqa: F401

LEGACY_ANSWERS = {"q1": "world", "q2": "releases"}


def request(nickname):
    return {
        "nickname": nickname, "accountType": "user", "topicId": 1, "answers": LEGACY_ANSWERS,
        "consents": [{"type": "terms", "policyVersion": "v1", "agreed": True}],
    }


@pytest.mark.parametrize("nickname", ["애니덕후", "anime", "Anime12", "ㅋㅋ", "가" * 20, " 덕후 "])
def test_rule_accepts_korean_english_digits_and_jamo(nickname):
    assert nickname_problem(nickname.strip()) is None
    assert OnboardingRequest.model_validate(request(nickname)).nickname == nickname.strip()


@pytest.mark.parametrize("nickname", ["", "덕", "가" * 21, "애니 덕후", "애니!", "ani_me", "😀😀"])
def test_rule_rejects_length_spaces_and_symbols(nickname):
    assert nickname_problem(nickname.strip()) is not None
    with pytest.raises(ValidationError) as caught:
        OnboardingRequest.model_validate(request(nickname))
    assert [error["loc"] for error in caught.value.errors()] == [("nickname",)]


@pytest.mark.parametrize("nickname", ["씨발왕", "야동배우이타치", "개새끼123"])
def test_rule_rejects_banned_words(nickname):
    """욕설 · 선정적인 말이 든 닉네임은 가입 · 프로필 수정 · 닉네임 확인 모두에서 막는다 (2026-11-25 사용자 결정)."""
    assert nickname_problem(nickname) == NICKNAME_BANNED
    with pytest.raises(ValidationError) as caught:
        OnboardingRequest.model_validate(request(nickname))
    assert NICKNAME_BANNED in caught.value.errors()[0]["msg"]


@pytest.mark.parametrize("nickname", [
    "운영자", "미뉴", "미뉴운영자",   # 2026-12-06 피드백: 셋 다 바꿀 수 있었다
    "운영진", "운영팀", "진짜운영자", "관리자", "미뉴관리자", "어드민", "admin", "ADMIN", "Admin1", "badmintonadmin",
    "menu", "MENU", "Menu12", "menu공식", "미뉴공식", "운1영자", "미1뉴", "me2nu",
])
def test_rule_rejects_words_that_pass_for_the_operator_or_menu(nickname):
    """운영자 · 운영진 · me;nu 로 오해할 낱말이 든 닉네임 (운영정책 제5조) 은 욕설과 같은 안내로 막는다 (2026-12-06 사용자 결정).
    대소문자를 가리지 않고, 사이에 숫자를 넣어도 걸린다."""
    assert is_reserved_nickname(nickname)
    assert nickname_problem(nickname) == NICKNAME_BANNED
    with pytest.raises(ValidationError) as caught:
        OnboardingRequest.model_validate(request(nickname))
    assert NICKNAME_BANNED in caught.value.errors()[0]["msg"]


@pytest.mark.parametrize("nickname", ["메뉴판", "점심메뉴", "badminton", "Badminton99", "애니덕후", "렌고쿠"])
def test_reserved_words_leave_ordinary_nicknames_alone(nickname):
    """보통 낱말 '메뉴' 는 막지 않고, badminton 안의 admin 처럼 멀쩡한 말 안에서 걸린 건 넘긴다."""
    assert not is_reserved_nickname(nickname)
    assert nickname_problem(nickname) is None


def add_member(flow, nickname, *, onboarded=True):
    with Session(flow.engine) as session:
        session.add(UserAccount(nickname=nickname, auth_provider="kakao", provider_user_id=f"other-{nickname}",
                                onboarding_completed_at=datetime.now(timezone.utc) if onboarded else None))
        session.commit()


def check(flow, nickname):
    response = flow.client.get("/api/v1/onboarding/nickname", params={"nickname": nickname})
    assert response.status_code == 200, response.text
    return response.json()


def test_check_finds_onboarded_members_case_insensitively_and_ignores_pending_ones(onboarding_flow):
    flow = onboarding_flow
    pending_onboarding(flow)
    add_member(flow, "Anime")
    add_member(flow, "가입대기", onboarded=False)
    assert check(flow, "anime") == {"nickname": "anime", "available": False, "reason": "taken"}
    assert check(flow, "가입대기") == {"nickname": "가입대기", "available": True, "reason": None}
    assert check(flow, " 애니덕후 ") == {"nickname": "애니덕후", "available": True, "reason": None}
    assert check(flow, "애니!") == {"nickname": "애니!", "available": False, "reason": "invalid"}
    # 욕설 · 선정적인 말은 규칙 위반과 나눠서 알려 준다 (2026-11-25)
    assert check(flow, "씨발왕") == {"nickname": "씨발왕", "available": False, "reason": "banned"}
    assert check(flow, "시발점덕후") == {"nickname": "시발점덕후", "available": True, "reason": None}
    # 운영자 · me;nu 로 오해할 낱말도 같은 banned 라서 화면이 같은 안내를 보여 준다 (2026-12-06)
    assert check(flow, "미뉴운영자") == {"nickname": "미뉴운영자", "available": False, "reason": "banned"}


def test_check_needs_a_pending_onboarding_session(onboarding_flow):
    response = onboarding_flow.client.get("/api/v1/onboarding/nickname", params={"nickname": "애니덕후"})
    assert response.status_code == 401


def test_completion_rejects_a_nickname_taken_since_the_check(onboarding_flow):
    flow = onboarding_flow
    csrf, _ = pending_onboarding(flow)
    add_member(flow, "애니덕후")
    taken = signup_request(flow, csrf, LEGACY_ANSWERS, nickname="애니덕후")
    assert taken.status_code == 409, taken.text
    assert taken.json()["code"] == "NICKNAME_TAKEN"
    assert [field["field"] for field in taken.json()["fields"]] == ["nickname"]
    with Session(flow.engine) as session:
        onboarded = select(func.count()).select_from(UserAccount).where(UserAccount.onboarding_completed_at.is_not(None))
        assert session.scalar(onboarded) == 1   # only the other member
    assert signup_request(flow, csrf, LEGACY_ANSWERS, nickname="애니덕후2").status_code == 201


def test_completion_rejects_a_reserved_nickname_with_the_banned_message(onboarding_flow):
    flow = onboarding_flow
    csrf, _ = pending_onboarding(flow)
    rejected = signup_request(flow, csrf, LEGACY_ANSWERS, nickname="운영자")
    assert rejected.status_code == 422, rejected.text
    assert [field["field"] for field in rejected.json()["fields"]] == ["nickname"]
    assert NICKNAME_BANNED in rejected.json()["fields"][0]["message"]   # the screen shows its banned line for it
    assert signup_request(flow, csrf, LEGACY_ANSWERS, nickname="애니덕후").status_code == 201


def onboarded(flow, nickname):
    """Finishes onboarding as nickname; returns the CSRF token of the new active session."""
    csrf, _ = pending_onboarding(flow)
    assert signup_request(flow, csrf, LEGACY_ANSWERS, nickname=nickname).status_code == 201
    return flow.client.get("/api/v1/auth/session").json()["csrfToken"]


def change(flow, csrf, nickname):
    return flow.client.patch("/api/v1/users/me", json={"nickname": nickname}, headers={"X-CSRF-Token": csrf})


@pytest.mark.parametrize("nickname", ["", "덕", "가" * 21, "애니 덕후", "애니!", "ani_me", "😀😀"])
def test_profile_change_follows_the_onboarding_rule(onboarding_flow, nickname):
    flow = onboarding_flow
    csrf = onboarded(flow, "애니덕후")
    rejected = change(flow, csrf, nickname)
    assert rejected.status_code == 422, rejected.text
    assert [field["field"] for field in rejected.json()["fields"]] == ["nickname"]
    assert change(flow, csrf, " 애니덕후2 ").json()["nickname"] == "애니덕후2"


def test_profile_change_rejects_reserved_words_with_the_banned_message(onboarding_flow):
    flow = onboarding_flow
    csrf = onboarded(flow, "애니덕후")
    for nickname in ("운영자", "미뉴", "미뉴운영자", "MENU"):
        rejected = change(flow, csrf, nickname)
        assert rejected.status_code == 422, rejected.text
        assert NICKNAME_BANNED in rejected.json()["fields"][0]["message"], nickname
    assert flow.client.get("/api/v1/users/me").json()["nickname"] == "애니덕후"   # unchanged


def my_check(flow, nickname):
    return flow.client.get("/api/v1/users/me/nickname", params={"nickname": nickname})


def test_my_page_check_uses_the_onboarding_rule_and_keeps_ones_own_name(onboarding_flow):
    flow = onboarding_flow
    onboarded(flow, "애니덕후")
    add_member(flow, "Anime")
    add_member(flow, "가입대기", onboarded=False)
    assert my_check(flow, "anime").json() == {"nickname": "anime", "available": False, "reason": "taken"}
    assert my_check(flow, "애니덕후").json() == {"nickname": "애니덕후", "available": True, "reason": None}   # one's own
    assert my_check(flow, "가입대기").json() == {"nickname": "가입대기", "available": True, "reason": None}
    assert my_check(flow, " 애니! ").json() == {"nickname": "애니!", "available": False, "reason": "invalid"}
    assert my_check(flow, "야동배우이타치").json() == {"nickname": "야동배우이타치", "available": False, "reason": "banned"}
    assert my_check(flow, "운영진").json() == {"nickname": "운영진", "available": False, "reason": "banned"}


def test_a_name_taken_before_the_reserved_rule_stays_until_the_member_changes_it(onboarding_flow):
    """규칙 전에 바꾼 닉네임은 그대로 남는다 (운영정책 제5조 2·3항대로 운영자가 바꾸라고 알린다).
    그 이름은 확인하면 banned, 다시 저장하면 422 이고, 다른 이름으로는 바꿀 수 있다."""
    flow = onboarding_flow
    csrf = onboarded(flow, "애니덕후")
    with Session(flow.engine) as session:
        session.execute(update(UserAccount).where(UserAccount.nickname == "애니덕후").values(nickname="미뉴운영자"))
        session.commit()
    assert flow.client.get("/api/v1/users/me").json()["nickname"] == "미뉴운영자"
    assert my_check(flow, "미뉴운영자").json() == {"nickname": "미뉴운영자", "available": False, "reason": "banned"}
    assert change(flow, csrf, "미뉴운영자").status_code == 422
    assert change(flow, csrf, "애니덕후").json()["nickname"] == "애니덕후"


def test_my_page_check_needs_an_onboarded_session(onboarding_flow):
    flow = onboarding_flow
    assert my_check(flow, "애니덕후").status_code == 401
    pending_onboarding(flow)
    assert my_check(flow, "애니덕후").status_code == 403


def test_profile_change_rejects_a_name_another_member_uses(onboarding_flow):
    flow = onboarding_flow
    csrf = onboarded(flow, "애니덕후")
    add_member(flow, "Anime")
    add_member(flow, "가입대기", onboarded=False)
    taken = change(flow, csrf, "anime")
    assert taken.status_code == 409, taken.text
    assert taken.json()["code"] == "NICKNAME_TAKEN"
    assert [field["field"] for field in taken.json()["fields"]] == ["nickname"]
    assert flow.client.get("/api/v1/users/me").json()["nickname"] == "애니덕후"   # unchanged
    assert change(flow, csrf, "가입대기").status_code == 200   # a pending account does not hold its name
    assert change(flow, csrf, "가입대기").status_code == 200   # and keeping one's own name is fine

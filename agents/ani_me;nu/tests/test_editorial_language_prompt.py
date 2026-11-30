from ani_menu_agent.agents.content_generation.detail_writer import (
    DETAIL_WRITER_PROMPT,
    _detail_writer_revision_issues,
    _strip_inline_fact_ids,
)
from ani_menu_agent.agents.reviewer.prompt import MINIMAL_REVIEW_PROMPT, REVIEWER_PROMPT
from ani_menu_agent.generation import _clean_card_copy
from ani_menu_agent.models import CopyCard, QualityIssue
from ani_menu_agent.prompts import COPY_WRITER, FAN_VOICE


def test_copy_writer_preserves_meaning_in_puns_and_avoids_ambiguous_compression() -> None:
    assert "Translate the meaning and reading experience, not just the sounds" in COPY_WRITER
    assert "Weak" in COPY_WRITER
    assert "로만의 카메라 뒤" in COPY_WRITER
    assert "subject, action, object, and referent explicit" in COPY_WRITER
    assert "Treat term_glossary and verified-fact entity names as locked references" in COPY_WRITER
    assert "Track who did what in every sentence" in COPY_WRITER
    assert (
        "Do not translate English idioms, Japanese phrasing, or review headlines word-for-word"
        in COPY_WRITER
    )


def test_detail_writer_distinguishes_attributed_review_opinions_from_facts() -> None:
    assert "Attribute review judgments naturally to the source review" in DETAIL_WRITER_PROMPT
    assert "unsupported praise" in DETAIL_WRITER_PROMPT


def test_card_detail_and_both_reviewers_share_the_voice() -> None:
    for prompt in (COPY_WRITER, DETAIL_WRITER_PROMPT, REVIEWER_PROMPT, MINIMAL_REVIEW_PROMPT):
        assert prompt.count(FAN_VOICE) == 1


def test_detail_writer_revision_feedback_accepts_serialized_and_model_issues() -> None:
    issues = _detail_writer_revision_issues(
        [
            QualityIssue(
                code="DETAIL_BODY_FACTUAL_SUPPORT",
                message="근거 보완",
                owner="detail_writer",
            ),
            {"code": "COPY_FLOW", "message": "카피 수정", "owner": "copy_writer"},
            {"code": "DETAIL_BODY_CLARITY", "message": "문장 명확화", "owner": "detail_writer"},
        ]
    )
    assert [issue["code"] for issue in issues] == [
        "DETAIL_BODY_FACTUAL_SUPPORT",
        "DETAIL_BODY_CLARITY",
    ]


def test_reviewer_gives_specific_repairs_and_calibrates_opinion_support() -> None:
    assert "give one concise" in REVIEWER_PROMPT
    assert "Weak" in REVIEWER_PROMPT
    assert (
        "Treat a reviewer's explicitly attributed opinion as a sourced opinion" in REVIEWER_PROMPT
    )
    assert "Do not lower a score just because copy is informal" in REVIEWER_PROMPT


def test_detail_cleans_only_the_initial_filler_after_internal_fact_markers() -> None:
    assert _strip_inline_fact_ids(
        "[fact-1]  야， 야, 리바이가 왔어!\n\n야, 이건 인물의 다음 말이야."
    ) == "리바이가 왔어!\n\n야, 이건 인물의 다음 말이야."
    for text in ["“야, 같이 가!”라는 대사야.", "야마토가 왔어.", "야! 이 장면 봐."]:
        assert _strip_inline_fact_ids(text) == text


def test_cover_cleans_standalone_greeting_lines_and_preserves_the_other_cards() -> None:
    card = CopyCard(
        page=1, role="cover", image_id="poster",
        eyebrow="야， 팝업 소식", title_lines=["야,", "블리치 팬들아, 이번엔", "통장이 만해할 시간이야"],
        body_sentences=["야, 첫날은 금요일이야.", "야, 이건 둘째 문장이야."],
    )
    cover = _clean_card_copy(card)
    assert cover.eyebrow == "팝업 소식"
    assert cover.title_lines == ["블리치 팬들아, 이번엔", "통장이 만해할 시간이야"]
    assert cover.body_sentences == ["첫날은 금요일이야.", "야, 이건 둘째 문장이야."]
    detail = card.model_copy(update={"page": 2, "role": "detail"})
    assert _clean_card_copy(detail) == detail

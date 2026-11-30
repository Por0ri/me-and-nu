from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.deps import require_onboarding
from app.db.session import get_db
from app.main import create_app
from app.services import feed_service
from app.services.rag_presentation import native_credits


def _content(*, production_type: str, source_draft_id: int | None):
    return SimpleNamespace(
        content_id=301,
        topic_id=1,
        production_type=production_type,
        source_draft_id=source_draft_id,
        title="Agent가 작성한 영화 글",
        summary="영화 글의 요약",
        body="첫 문단\n<script>alert('plain text')</script>",
        image_url=None,
        published_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        is_sponsored=False,
        content_type="movie_review",
        creator_channel_id=None,
        judgment_status="confirmed",
        ai_judgment_basis=None,
    )


@pytest.fixture(autouse=True)
def _stub_subtopic_names(monkeypatch):
    monkeypatch.setattr(feed_service.content_repo, "list_content_subtopic_names", AsyncMock(return_value=["액션"]))
    monkeypatch.setattr(feed_service.content_repo, "list_content_sources", AsyncMock(return_value=[]))
    # No recommendation round and no just-finished onboarding or taste edit: the home feed uses the fallback list
    # (추천 없을 때 비상 목록) in these tests, with nothing read, disliked or seen today.
    for name, value in {"latest_round": None, "onboarding_completed_at": None, "taste_edited_at": None,
                        "negative_content_ids": set(), "fully_read_content_ids": set(), "shown_content_ids": set(),
                        "main_works": {}}.items():
        monkeypatch.setattr(feed_service.recommendation_repo, name, AsyncMock(return_value=value))


def _fallback_feed_returns(monkeypatch, content):
    """비상 목록 후보와 카드 조회가 content 하나를 돌려줌."""
    monkeypatch.setattr(feed_service.recommendation_repo, "latest_typed_contents",
                        AsyncMock(return_value=[(content.content_id, content.content_type)]))
    monkeypatch.setattr(feed_service.recommendation_repo, "contents_by_id",
                        AsyncMock(return_value={content.content_id: content}))


def _mock_detail_dependencies(monkeypatch, content):
    monkeypatch.setattr(feed_service, "require_active_tap", AsyncMock(return_value=SimpleNamespace(tap_id=7)))
    monkeypatch.setattr(feed_service.content_repo, "get_public_content", AsyncMock(return_value=content))
    monkeypatch.setattr(feed_service, "_source_or_none", AsyncMock(return_value=("https://example.com/source", "출처")))
    monkeypatch.setattr(feed_service, "_state", AsyncMock(return_value=(None, None)))
    monkeypatch.setattr(feed_service.content_repo, "list_content_subtopic_ids", AsyncMock(return_value=[12]))


@pytest.mark.asyncio
async def test_legacy_rag_detail_moves_all_credits_out_of_visible_copy(monkeypatch):
    content = _content(production_type="ai", source_draft_id=88)
    content.title = "야, 리바이 [C1]"
    content.body = (
        "[C3] 야， 야, [후기] 첫 문단. [C1]\n\n둘째 문단 (C1, C2).\n\n"
        "출처 (ann_encyclopedia) Attack on Titan: No Regrets: https://www.animenewsnetwork.com/no-regrets\n"
        "이미지 출처 (kitsu_anime_catalog): https://kitsu.io/item\n원본 이미지: https://media.kitsu.app/a.jpg\n"
        "이미지 출처 (firecrawl_web_images): https://screenrant.com/item\n원본 이미지: https://static.srcdn.com/b.jpg\n"
        "이미지 출처 (firecrawl_web_images): https://in.ign.com/item\n원본 이미지: https://sm.ign.com/c.jpg\n"
        "이미지 출처 (anime_corner_interviews): https://animecorner.me/item\n원본 이미지: https://static.animecorner.me/d.jpg\n\n"
        "이 콘텐츠는 원문과 확인 자료를 바탕으로 AI를 사용해 생성·정리했습니다."
    )
    _mock_detail_dependencies(monkeypatch, content)
    source = SimpleNamespace(source_url="https://www.animenewsnetwork.com/no-regrets", source_title="Attack on Titan: No Regrets",
                             source_role="primary", citation_order=1)
    monkeypatch.setattr(feed_service.content_repo, "list_content_sources", AsyncMock(return_value=[(source, None)]))
    detail = await feed_service.get_content_detail(object(), 1, 1, 301)
    assert detail.title == "리바이"
    assert detail.body == "[후기] 첫 문단.\n\n둘째 문단."
    assert [row.publisher for row in detail.sources] == ["Anime News Network"]
    assert detail.sources[0].citation_order == 1
    images = detail.model_dump(by_alias=True)["imageSources"]
    assert [row["label"] for row in images] == ["Kitsu", "ScreenRant", "IGN", "Anime Corner"]
    assert images[2] == {"label": "IGN", "sourceUrl": "https://in.ign.com/item", "originalUrl": "https://sm.ign.com/c.jpg"}
    assert "[C1]" in content.body  # Read-only projection.


@pytest.mark.asyncio
@pytest.mark.parametrize("rag", [False, True])
async def test_public_opening_is_cleaned_without_rewriting_other_lines(monkeypatch, rag):
    content = _content(production_type="ai", source_draft_id=88)
    content.title = "야, 신작 소식"
    content.summary = "야，야, 야구부가 돌아와."
    content.body = '야, 합숙이 시작돼.\n\n“야, 준비됐어?”라고 묻지.'
    content.ai_judgment_basis = {"method": feed_service.carousel_repo.CAROUSEL_METHOD}
    if rag:
        content.ai_judgment_basis["rag_credits"] = {"sources": [], "imageSources": []}
    box = {"x": 0, "y": 0, "width": 1, "height": 1}
    rows = [
        SimpleNamespace(page=page, role=role, eyebrow="야가미", title_lines=["야,", "신작 소식"],
                        body_sentences=["야, 출발!", "야, 이건 대사야."], layout_json={"imageBox": box, "copyBox": box},
                        image_width=1308, image_height=1632)
        for page, role in [(1, "cover"), (2, "ending")]
    ]
    _mock_detail_dependencies(monkeypatch, content)
    _fallback_feed_returns(monkeypatch, content)
    monkeypatch.setattr(feed_service.carousel_repo, "list_slides", AsyncMock(return_value=rows))
    detail = await feed_service.get_content_detail(object(), 1, 1, 301)
    feed = await feed_service.get_feed(object(), user_id=1, topic_id=1, subtopic_id=None, cursor=None, limit=20)
    card = feed.sections[0].contents[0]
    assert card.title == detail.title == "신작 소식"
    assert card.summary == detail.excerpt == "야구부가 돌아와."
    assert detail.body == '합숙이 시작돼.\n\n“야, 준비됐어?”라고 묻지.'
    assert detail.slides == card.slides
    assert detail.slides[0].eyebrow == "야가미"
    assert detail.slides[0].title_lines == ["신작 소식"]
    assert detail.slides[0].body_sentences == ["출발!", "야, 이건 대사야."]
    assert detail.slides[1].title_lines == rows[1].title_lines
    assert detail.slides[1].body_sentences == rows[1].body_sentences
    assert content.body.startswith("야,") and rows[0].title_lines[0] == "야,"
    rows[0].title_lines = ["야,,"]
    assert (await feed_service._slides(object(), content))[0].title_lines == ["신작 소식"]


@pytest.mark.asyncio
async def test_new_rag_detail_uses_only_the_selected_image_assets(monkeypatch):
    content = _content(production_type="ai", source_draft_id=88)
    content.body = "본문. [C1] 일반 C1 등급은 유지."
    images = {
        "cover": {"source_page_url": "https://example.com/page", "source_url": "https://example.com/one.jpg"},
        "tile": {"source_page_url": "https://example.com/page", "source_url": "https://example.com/two.jpg"},
        "other": {"source_url": "https://example.com/unused.jpg"},
    }
    credits = native_credits({
        "draft": {"cards": [{"image_asset_id": "cover", "component_image_asset_ids": ["tile"]}, {"image_asset_id": "tile"}],
                  "ai_judgment_basis": {"primary_web_source": {"url": "https://example.com/story", "title": "원문"}},
                  "source_footer": "예전 형식으로 저장된 주석"},
        "images": images,
    })
    assert credits["sources"] == [{"url": "https://example.com/story", "title": "원문", "role": "primary"}]
    assert all(set(row) == {"sourceUrl", "originalUrl"} for row in credits["imageSources"])
    content.ai_judgment_basis = {"rag_credits": credits}
    monkeypatch.setitem(feed_service.rag_presentation._PUBLISHERS, "example.com", "새 매체명")
    _mock_detail_dependencies(monkeypatch, content)
    detail = await feed_service.get_content_detail(object(), 1, 1, 301)
    assert detail.body == "본문. 일반 C1 등급은 유지."
    assert [row.url for row in detail.sources] == ["https://example.com/story"]
    assert detail.sources[0].publisher == detail.image_sources[0].label == "새 매체명"
    assert [row.original_url for row in detail.image_sources] == ["https://example.com/one.jpg", "https://example.com/two.jpg"]


@pytest.mark.asyncio
async def test_unrelated_copy_and_unrecognized_credit_like_paragraphs_are_preserved(monkeypatch):
    content = _content(production_type="ai", source_draft_id=88)
    prose = "[C1] 등급의 의미\n\n출처 설명: 다음 장에서 다뤄."
    content.body = prose
    _mock_detail_dependencies(monkeypatch, content)
    unchanged = await feed_service.get_content_detail(object(), 1, 1, 301)
    assert unchanged.body == prose
    assert unchanged.image_sources is None

    content.ai_judgment_basis = {"rag_credits": {"sources": [], "imageSources": []}}
    content.body = "본문.\n\n출처 (원문) 제목: https://example.com/one\n이 문장은 실제 본문이야.\n\n" + (
        "이 콘텐츠는 원문과 확인 자료를 바탕으로 AI를 사용해 생성·정리했습니다.")
    detail = await feed_service.get_content_detail(object(), 1, 1, 301)
    assert detail.body.endswith("이 문장은 실제 본문이야.")
    assert "https://example.com/one" in detail.body
    assert detail.image_sources == []


@pytest.mark.parametrize("creator_channel_id", [None, 91])
def test_published_original_ai_detail_exposes_full_body_without_channel(monkeypatch, creator_channel_id):
    content = _content(production_type="ai", source_draft_id=88)
    content.creator_channel_id = creator_channel_id
    _mock_detail_dependencies(monkeypatch, content)
    monkeypatch.setattr(
        feed_service,
        "_state",
        AsyncMock(return_value=(SimpleNamespace(is_liked=True, ox_feedback="O"), SimpleNamespace(saved_item_id=5))),
    )
    app = create_app(enable_dev_api=False)

    async def override_db():
        yield object()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[require_onboarding] = lambda: SimpleNamespace(user_id=1)
    with TestClient(app) as client:
        result = client.get("/api/v1/contents/301?topicId=1")

    assert result.status_code == 200
    response = result.json()
    assert "channel" not in response
    assert response["contentId"] == 301
    assert response["topicId"] == 1
    assert response["title"] == content.title
    assert response["productionType"] == "ai"
    assert response["displayMode"] == "full_body"
    assert response["body"] == "첫 문단\n<script>alert('plain text')</script>"
    assert response["excerpt"] == "영화 글의 요약"
    assert response["sourceUrl"] == "https://example.com/source"
    assert response["publisher"] == "출처"
    assert response["share"]["url"] == "https://example.com/source"
    assert response["myReaction"] == {"liked": True, "preference": "positive", "bookmarked": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("image_url", [None, "/local-content/the-host-still.jpg"])
async def test_detail_exposes_same_image_url_as_feed(monkeypatch, image_url):
    content = _content(production_type="ai", source_draft_id=88)
    content.image_url = image_url
    _mock_detail_dependencies(monkeypatch, content)
    _fallback_feed_returns(monkeypatch, content)

    feed = await feed_service.get_feed(
        object(), user_id=1, topic_id=1, subtopic_id=None, cursor=None, limit=20
    )
    detail = await feed_service.get_content_detail(
        object(), user_id=1, topic_id=1, content_id=301
    )

    card = feed.model_dump(by_alias=True)["sections"][0]["contents"][0]
    assert card["imageUrl"] == image_url
    assert detail.model_dump(by_alias=True)["imageUrl"] == image_url


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("production_type", "source_draft_id"),
    [("human", None), ("human", 88), ("hybrid", 88), ("ai", None)],
)
async def test_non_original_ai_content_remains_excerpt_only(monkeypatch, production_type, source_draft_id):
    _mock_detail_dependencies(
        monkeypatch,
        _content(production_type=production_type, source_draft_id=source_draft_id),
    )

    detail = await feed_service.get_content_detail(object(), user_id=1, topic_id=1, content_id=301)

    assert detail.display_mode == "link_excerpt"
    assert detail.body is None
    assert detail.excerpt == "영화 글의 요약"


@pytest.mark.asyncio
async def test_feed_card_labels_agent_generated_content(monkeypatch):
    content = _content(production_type="ai", source_draft_id=88)
    monkeypatch.setattr(feed_service, "require_active_tap", AsyncMock(return_value=SimpleNamespace(tap_id=7)))
    _fallback_feed_returns(monkeypatch, content)
    monkeypatch.setattr(feed_service, "_source_or_none", AsyncMock(return_value=("https://example.com/source", "출처")))
    monkeypatch.setattr(feed_service, "_state", AsyncMock(return_value=(None, None)))

    feed = await feed_service.get_feed(
        object(), user_id=1, topic_id=1, subtopic_id=None, cursor=None, limit=20
    )

    card = feed.model_dump(by_alias=True)["sections"][0]["contents"][0]
    assert card["productionType"] == "ai"
    assert card["id"] == 301


@pytest.mark.asyncio
async def test_preview_notice_appears_in_feed_and_detail(monkeypatch):
    content = _content(production_type="ai", source_draft_id=88)
    content.judgment_status = "needs_review"
    content.ai_judgment_basis = {"preview": True}
    _mock_detail_dependencies(monkeypatch, content)
    _fallback_feed_returns(monkeypatch, content)

    feed = await feed_service.get_feed(
        object(), user_id=1, topic_id=1, subtopic_id=None, cursor=None, limit=20
    )
    detail = await feed_service.get_content_detail(
        object(), user_id=1, topic_id=1, content_id=301
    )

    expected = [
        {"code": "REVIEW_REQUIRED", "message": "검토 필요"},
        {"code": "DEV_PREVIEW", "message": "개발용 미리보기"},
    ]
    assert feed.model_dump(by_alias=True)["sections"][0]["contents"][0]["notices"] == expected
    assert detail.model_dump(by_alias=True)["notices"] == expected

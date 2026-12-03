from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import HttpUrl

from ani_menu_agent.agents.reviewer import agent as reviewer
from ani_menu_agent.models import ContentPackage
from ani_menu_agent.nodes import route_review
from ani_menu_agent.quality import check_images


@pytest.fixture
def mitsuri(monkeypatch):
    sample = Path(__file__).resolve().parents[1] / "examples" / "sample_content.json"
    package = ContentPackage.model_validate_json(sample.read_bytes())
    package.content_type = "goods"
    package.topic = "S.H.Figuarts 甘露寺蜜璃"
    package.sources[0].url = HttpUrl("https://tamashiiweb.com/item/16148/")
    package.cards = package.cards[:2]
    package.cards[-1].role = "ending"
    package.images = package.images[:3]
    photos = [
        "/storage/images/products/sub/6cc0a77d-0104-48cd-99b6-22c48b51981d.webp",
        "/storage/images/products/sub/c00509f8-717e-4350-b195-421ccbe03dc6.webp",
        "/assets/img/noimg/1920_1080.png",
    ]
    for asset, path in zip(package.images, photos, strict=True):
        asset.url = HttpUrl("https://tamashiiweb.com" + path)
        asset.source_url = package.sources[0].url
    monkeypatch.setattr(reviewer, "AgentRepository", Mock())
    monkeypatch.setattr(reviewer, "get_settings", lambda: SimpleNamespace(openai_api_key=""))
    return package


@pytest.mark.parametrize("minimal", [True, False])
@pytest.mark.parametrize("page,supplement", [(1, False), (2, False), (1, True), (2, True)])
def test_used_placeholder_in_saved_draft_routes_to_collection(mitsuri, minimal, page, supplement):
    card = mitsuri.cards[page - 1]
    placeholder = mitsuri.images[-1].id
    if supplement:
        card.layout.supplemental_image_ids = [placeholder]
    else:
        card.image_id = placeholder
    result = reviewer.review_content({"package": mitsuri.model_dump(mode="json"), "minimal_review": minimal})
    code = "COVER_SOURCE_IMAGE_MISSING" if page == 1 else "SOURCE_IMAGE_MISSING"
    assert [(issue["code"], issue["page"], issue["owner"]) for issue in result["qa_report"]
            if "이미지 없음" in issue["message"]] == [(code, page, "crawler")]
    assert result["status"] == "needs_crawler_update"
    assert route_review(result) == "crawler_update_required"
    assert not result["needs_revision"] and result["review_failures"] == 0


def test_two_real_product_photos_with_unused_placeholder_proceed_to_language_review(mitsuri):
    assert not any("이미지 없음" in issue.message for issue in check_images(mitsuri))
    result = reviewer.review_content({"package": mitsuri.model_dump(mode="json"), "minimal_review": True})
    assert result["status"] == "review_api_required"
    assert result["qa_report"] == []

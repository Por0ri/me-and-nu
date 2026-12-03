import io
import json

from PIL import Image
from pydantic import HttpUrl

from ani_menu_agent.agents.content_generation.renderer import render_card_png
from ani_menu_agent.event_invitation import invitation_dateline
from ani_menu_agent.goods_publication import set_card_image_labels
from ani_menu_agent.image_selection import assign_distinct_images, image_visual_keys, is_event_key_visual
from ani_menu_agent.layout_engine import build_cards, reflow_for_composition
from ani_menu_agent.models import ContentPackage, CopyCard, Fact, ImageAsset, RightsStatus, SourceEvidence
from ani_menu_agent.storage import AgentRepository, _card_overlay_json


def _event():
    primary = SourceEvidence(id="event", title="공식 행사", publisher="공식", is_official=True,
                             url="https://example.com/events/42")
    images = [
        ImageAsset(id=name, url=f"https://example.com/images/{name}.jpg", source_url=primary.url,
                   source_caption=caption, storage_key=name, width=1500, height=1700, official=True,
                   download_status="downloaded", rights_status=RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED,
                   rights_checked_at="2026-11-23", rights_evidence_url=primary.url, attribution_text="공식")
        for name, caption in (("a", "공식 행사 이용 안내"), ("b", "공식 행사 키비주얼"), ("c", "행사 전경"))
    ]
    return ContentPackage(request_id="event-test", topic="공식 행사", content_kind="information",
                          content_type="event", sources=[primary], images=images)


def _fact(name, kind, **details):
    return Fact(id=name, statement="행사 일정", source_ids=["event"], fact_type=kind,
                verified=True, details=details)


def _cover():
    return CopyCard(page=1, role="cover", image_id="a", eyebrow="전시 소식",
                    title_lines=["전시장에 가자"], body_sentences=["올해의 전시가 열려!"])


def test_cover_assignment_prefers_event_key_visual_and_respects_cover_history():
    package = _event()
    assert is_event_key_visual(package.images[1], package)
    cards = [_cover(), _cover().model_copy(update={"page": 2, "role": "ending", "image_id": "b"})]
    assert assign_distinct_images(cards, package)[0].image_id == "b"
    package.prior_image_fingerprints = list(image_visual_keys(package.images[1]))
    assigned = assign_distinct_images(cards, package)
    assert [card.image_id for card in assigned] == ["c", "b"]


def test_event_reference_labels_follow_the_actual_picture_at_publication(tmp_path):
    package = _event()
    package.images[0] = package.images[0].model_copy(update={
        "source_url": HttpUrl("https://kitsu.io/api/edge/anime/100"), "asset_kind": "catalog_poster",
    })
    cover = _cover().model_copy(update={"image_explanation": "행사 경품 사진"})
    ending = cover.model_copy(update={"page": 2, "role": "ending", "image_id": "c",
                                      "image_explanation": "애니 장면 사진"})
    package.cards = build_cards([cover, ending], package.images, package=package)
    set_card_image_labels(package)
    overlays = [json.loads(_card_overlay_json(card)) for card in package.cards]
    assert [o["image_label"] for o in overlays] == ["작품 포스터", "행사 원문 이미지"]
    assert "행사 전용 이미지" in package.cards[0].image_explanation
    assert package.cards[1].image_explanation == "행사 원문 이미지"
    repo = AgentRepository(path=tmp_path / "event.sqlite3")
    repo.persist_generated_content(package, "generated_pending_review")
    package.cards[0].image_label = ""
    package.cards[0].image_explanation = "옛 경품 사진 설명"
    package.cards[0].rendered_image_key = "a" * 64
    repo.update_rendered_card_refs(package)
    with repo.connect() as db:
        fields = db.execute("SELECT image_explanation,overlay_json FROM content_cards WHERE page=1").fetchone()
        credit = db.execute("SELECT image_credit FROM content_card WHERE page_no=1").fetchone()[0]
    assert "행사 전용 이미지" in fields[0] and json.loads(fields[1])["image_label"] == "작품 포스터"
    assert credit == "작품 포스터 · 공식"


def test_event_html_carries_only_confirmed_schedule_and_preserves_protected_name():
    package = _event()
    package.facts = [_fact("venue", "event_schedule", venue_name="홍대점", event_start="2026-12-03",
                           event_end="2027-01-01", source_quote="홍대점 12월 3일~1월 1일")]
    copy = _cover().model_copy(update={"eyebrow": "별빛 전시", "protected_phrases": ["별빛"]})
    cover = build_cards([copy], package.images, package=package)[0]
    overlay = json.loads(_card_overlay_json(cover))
    assert overlay["eyebrow"] == "별빛 · 홍대점 · 2026.12.03–2027.01.01"
    assert cover.fact_ids == ["venue"]
    assert overlay["layout_template"] == "event_invitation"
    revised = reflow_for_composition([cover], package.images, {1}, package=package)[0]
    assert revised.layout.template == cover.layout.template and revised.eyebrow == cover.eyebrow
    photo = io.BytesIO()
    Image.new("RGB", (400, 450), (70, 20, 80)).save(photo, format="JPEG")
    assert render_card_png(package, cover, package.images[0], photo.getvalue()) == render_card_png(
        package, cover.model_copy(update={"eyebrow": "다른 일정", "title_lines": ["다른 제목"]}),
        package.images[0], photo.getvalue()
    )


def test_event_dates_do_not_use_reservations_or_mix_dates_from_different_stops():
    package = _event()
    package.facts = [_fact("start", "source_schedule", event_start="2026-12-03",
                           reservation_ends_at="2026-12-31")]
    assert invitation_dateline(package) == ("12.03부터", ["start"])
    package.facts = [_fact("reservation", "source_schedule", reservation_opens_at="2026-12-03")]
    assert invitation_dateline(package) == ("", [])
    for venue, start in (("홍대점", "2026-11-12"), ("수원점", "2026-12-03")):
        package.facts.append(_fact(venue, "event_schedule", venue=venue, event_start=start,
                                   source_quote=f"{venue} {start}"))
    assert invitation_dateline(package) == ("", [])
    cover = build_cards([_cover()], package.images, package=package)[0]
    assert cover.eyebrow == "전시 소식" and cover.fact_ids == []


def test_recal_map_venue_only_pairs_with_the_matching_single_schedule():
    package = _event()
    package.sources[0] = package.sources[0].model_copy(update={"url": "https://recal.kr/ko/e/42"})
    package.event_start, package.event_end = "2026-11-12", "2026-12-03"
    capture = _fact("capture", "source_page_capture")
    capture.statement = ("행사 일정2026 회차 · 22일\n11.12시작 / 22일12.03\n"
                         "장소 · 가는 길수원점37.2660,127.0000\n이 행사 일정1건")
    package.facts = [capture]
    assert invitation_dateline(package) == ("수원점 · 11.12–12.03", ["capture"])
    capture.statement = capture.statement.replace("1건", "2건")
    assert "수원점" not in invitation_dateline(package)[0]

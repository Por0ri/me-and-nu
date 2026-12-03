"""Publication and sale dates on a manufacturer's listing and a product detail page."""

import json

import httpx
import pytest
from typer.testing import CliRunner

from ani_menu_agent import cli, storage
from ani_menu_agent.discovery import DiscoveryItem
from ani_menu_agent.models import ContentPackage, Fact, SourceEvidence, StructuredWorkReference
from ani_menu_agent.sources.page_collector import SourcePageCapture


SOURCE_ID = "src_tamashiiweb_com"
PRODUCT_URL = "https://tamashiiweb.com/item/16148/"
PRODUCT_TITLE = "S.H.Figuarts 甘露寺蜜璃 | 商品一覧 | 魂ウェブ"
LISTING_TITLE = "【鬼滅の刃】「S.H.Figuarts 甘露寺蜜璃」が登場！一般店頭にて12/1より予約受付開始！"
DETAIL_TEXT = "テレビアニメ『鬼滅の刃』より、甘露寺蜜璃が登場。予約開始日：2026年12月1日。発売日：2027年6月。"
FETCHED_AT = "2026-11-27T03:00:00+00:00"
TOPIC_LISTING = "tamashii_topic_listing"


@pytest.mark.parametrize(
    "listing_url,listing_source,listing_date,basis,detail_publication,expected_publication",
    [
        pytest.param(PRODUCT_URL.rstrip("/"), SOURCE_ID, "2026-11-26", TOPIC_LISTING, None, "2026-11-26",
                     id="matching-news-card"),
        pytest.param(PRODUCT_URL, SOURCE_ID, "2026-11-26", TOPIC_LISTING, "2026-11-24", "2026-11-24",
                     id="dated-detail-takes-precedence"),
        pytest.param("https://tamashiiweb.com/item/16000/", SOURCE_ID, "2026-11-26", TOPIC_LISTING, None, None,
                     id="another-product"),
        pytest.param(PRODUCT_URL, SOURCE_ID, "2026-12-01", None, None, None, id="legacy-preorder-date"),
        pytest.param(PRODUCT_URL, SOURCE_ID, "2026-11-26", None, None, None, id="unproven-listing-date"),
        pytest.param(PRODUCT_URL, "eeo_events", "2026-11-26", TOPIC_LISTING, None, None,
                     id="editorial-source-link-to-manufacturer"),
    ],
)
def test_product_publication_written_by_crawler(
    monkeypatch, tmp_path, offline_two_card_curator, listing_url, listing_source, listing_date, basis,
    detail_publication, expected_publication
):
    repo = cli.AgentRepository(path=tmp_path / "period.sqlite3")
    item = DiscoveryItem(
        id="mitsuri-figure", source_id=listing_source, content_types=["goods"],
        title=LISTING_TITLE, url=listing_url, published_at=listing_date, publication_basis=basis,
    )
    capture = SourcePageCapture(
        source_id=SOURCE_ID, title=PRODUCT_TITLE, url=PRODUCT_URL,
        text=DETAIL_TEXT, published_at=detail_publication, fetched_at=FETCHED_AT, image_urls=[],
        structured_work_references=[StructuredWorkReference(relation="about", name="鬼滅の刃")],
    )
    repo.persist_discovery([item.model_dump(mode="json", exclude_none=True)], "mixed")
    monkeypatch.setattr(cli, "AgentRepository", lambda: repo)
    monkeypatch.setattr(storage.get_settings(), "duplicate_baseline_path", None)
    monkeypatch.setattr(cli, "collect_official_page", lambda *a, **kw: capture)
    monkeypatch.setattr(cli, "_candidate_menu_work_ids", lambda *a, **kw: [])
    monkeypatch.setattr(cli, "_add_same_work_catalog_images", lambda *a, **kw: 0)
    monkeypatch.setattr(cli, "image_curator", offline_two_card_curator)

    def unexpected_call(*args, **kwargs):
        pytest.fail("Unexpected external call in an offline date test")

    monkeypatch.setattr(httpx.Client, "send", unexpected_call)
    monkeypatch.setattr(cli, "resolve_unmatched_work_with_llm", unexpected_call)
    output = tmp_path / "result.json"
    run = CliRunner().invoke(cli.app, ["crawl-generate", "--candidate-id", item.id,
                                      "--content-type", "goods", "--prepare-only", "--output", str(output)])
    assert run.exit_code == 0, (run.output, run.exception)
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "generation_pending", result
    with repo.connect() as conn:
        raw = conn.execute(
            "SELECT published_at, fetched_at, raw_payload FROM raw_document WHERE url=?", (PRODUCT_URL,),
        ).fetchone()
        assert raw is not None
        assert raw["published_at"] == expected_publication
        assert raw["fetched_at"] == capture.fetched_at
        evidence = json.loads(raw["raw_payload"])["publication_evidence"]
        assert evidence["published_at"] == expected_publication
        if expected_publication and detail_publication is None:
            assert evidence["publication_basis"] == TOPIC_LISTING
        schedule = conn.execute(
            "SELECT payload_json FROM agent_records WHERE request_id=? AND record_kind='fact' "
            "AND json_extract(payload_json, '$.fact_type')='source_schedule'", (result["request_id"],),
        ).fetchone()
        assert json.loads(schedule[0])["details"] == {"reservation_start": "2026-12-01", "release_date": "2027-06"}
        dates = conn.execute(
            "SELECT schedule_kind, starts_at, ends_at FROM raw_document_schedule "
            "JOIN raw_document USING (raw_document_id) WHERE url=? ORDER BY schedule_kind", (PRODUCT_URL,),
        ).fetchall()
        assert [tuple(row) for row in dates] == [("release", "2027-06", None), ("reservation", "2026-12-01", None)]


@pytest.mark.parametrize(
    "evidence_fields,previous_publication,expected_publication",
    [
        pytest.param({"official_goods_listing": {
            "published_at": "2026-11-26", "publication_basis": TOPIC_LISTING,
        }}, "2026-12-01", "2026-11-26", id="news-listing-corrects-preorder-date"),
        pytest.param({"official_goods_listing": {"published_at": "2026-12-01"}},
                     "2026-12-01", None, id="legacy-listing-preorder-date"),
        pytest.param({"official_goods_listing": {"published_at": "2026-11-26"}},
                     "2026-11-26", None, id="legacy-listing-unproven-date"),
        pytest.param({}, "2026-12-01", None, id="no-article-publication"),
        pytest.param({"publication_evidence": {"basis": "detail", "published_at": "2026-11-24"}},
                     "2026-11-24", "2026-11-24", id="previous-detail-date-preserved"),
        pytest.param({"publication_evidence": {"basis": "listing", "published_at": "2026-12-01"}},
                     "2026-12-01", None, id="unmarked-previous-listing-basis"),
        pytest.param({
            "publication_evidence": {"basis": "listing", "published_at": "2026-12-01"},
            "official_goods_listing": {"publication_basis": TOPIC_LISTING, "published_at": "2026-11-26"},
        }, "2026-12-01", "2026-11-26", id="verified-news-listing-overrides-legacy-date"),
        pytest.param({"publication_evidence": {
            "basis": "listing", "publication_basis": TOPIC_LISTING, "published_at": "2026-11-26",
        }}, "2026-11-26", "2026-11-26", id="previous-verified-news-date-preserved"),
    ],
)
def test_recollection_uses_stored_publication_provenance(
    monkeypatch, tmp_path, evidence_fields, previous_publication, expected_publication
):
    repo = cli.AgentRepository(path=tmp_path / "period.sqlite3")
    capture = SourcePageCapture(
        source_id=SOURCE_ID, title=PRODUCT_TITLE, url=PRODUCT_URL, text=DETAIL_TEXT,
        published_at=None, fetched_at=FETCHED_AT, image_urls=[],
    )
    old_details = {"published_at": previous_publication, "fetched_at": FETCHED_AT}
    for key, fields in evidence_fields.items():
        old_details[key] = {
            "source_id": SOURCE_ID, "title": LISTING_TITLE, "url": PRODUCT_URL, **fields,
        }
    primary = SourceEvidence(
        id=SOURCE_ID, publisher="魂ウェブ", url=PRODUCT_URL, title=PRODUCT_TITLE,
        published_at=previous_publication, checked_at=FETCHED_AT,
    )
    package = ContentPackage(
        request_id="mitsuri-repair", topic=PRODUCT_TITLE, content_type="goods", content_kind="information",
        sources=[primary], facts=[Fact(id="source-page", fact_type="source_page_capture", statement=DETAIL_TEXT,
                                      source_ids=[SOURCE_ID], details=old_details)],
    )
    original = capture.model_dump(mode="json")
    original.update(content_type="goods", published_at=previous_publication)
    repo.persist_page_capture(original, "JP")
    monkeypatch.setattr(cli, "collect_official_page", lambda *a, **kw: capture)
    monkeypatch.setattr(cli, "curate_source_images", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_supplement_goods_art_after_download", lambda *a, **kw: None)
    refreshed, payload = cli.recollect_period_evidence(repo, package)
    assert refreshed.sources[0].published_at == expected_publication
    assert payload["published_at"] == expected_publication
    assert payload["source_schedule"]["reservation_start"] == "2026-12-01"
    repo.persist_page_capture(payload, "JP", package=refreshed)
    with repo.connect() as conn:
        rows = conn.execute("SELECT published_at FROM raw_document WHERE url=?", (PRODUCT_URL,)).fetchall()
    assert [row[0] for row in rows] == [expected_publication]


@pytest.mark.parametrize(
    "listing_changes,detail_changes,expected_id",
    [
        pytest.param({}, {}, 2, id="notice-and-product-agree-on-kimetsu"),
        pytest.param({"url": "https://tamashiiweb.com/item/16000/"}, {}, None, id="other-product-url"),
        pytest.param({"source_id": "eeo_events"}, {}, None, id="another-publisher"),
        pytest.param({"publication_basis": None}, {}, None, id="unverified-product-listing"),
        pytest.param({"title": LISTING_TITLE.replace("甘露寺蜜璃", "竈門炭治郎")}, {}, None, id="different-figure"),
        pytest.param({"title": LISTING_TITLE.replace("甘露寺蜜璃", "甘露寺蜜璃 DXセット")}, {}, None,
                     id="other-product-with-same-name-prefix"),
        pytest.param({"title": LISTING_TITLE.replace("鬼滅の刃", "NARUTO")}, {}, None, id="different-work"),
        pytest.param({"title": LISTING_TITLE.replace("【鬼滅の刃】", "")}, {}, None, id="no-work-label"),
        pytest.param({}, {"main_text": "S.H.Figuarts 甘露寺蜜璃。予約開始日：2026年12月1日。"},
                     None, id="work-only-in-attached-text"),
        pytest.param({"title": LISTING_TITLE.replace("鬼滅の刃", "試験用未登録タイトル")},
                     {"main_text": DETAIL_TEXT.replace("鬼滅の刃", "試験用未登録タイトル")},
                     None, id="unregistered-work-label"),
    ],
)
def test_product_work_link_requires_notice_and_own_description(
    monkeypatch, tmp_path, offline_two_card_curator, listing_changes, detail_changes, expected_id
):
    repo = cli.AgentRepository(path=tmp_path / "period.sqlite3")
    item = DiscoveryItem.model_validate({
        "id": "mitsuri-figure", "source_id": SOURCE_ID, "content_types": ["goods"], "title": LISTING_TITLE,
        "url": PRODUCT_URL, "published_at": "2026-11-26", "publication_basis": TOPIC_LISTING, **listing_changes,
    })
    capture = SourcePageCapture.model_validate({
        "source_id": SOURCE_ID, "url": PRODUCT_URL, "title": PRODUCT_TITLE,
        "main_text": DETAIL_TEXT, "text": DETAIL_TEXT, "fetched_at": FETCHED_AT, "image_urls": [], **detail_changes,
    })
    repo.persist_discovery([item.model_dump(mode="json")], "mixed")
    monkeypatch.setattr(cli, "AgentRepository", lambda: repo)
    monkeypatch.setattr(storage.get_settings(), "duplicate_baseline_path", None)
    monkeypatch.setattr(cli, "collect_official_page", lambda *a, **kw: capture)
    monkeypatch.setattr(cli, "image_curator", offline_two_card_curator)
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **kw: pytest.fail("Unexpected network access"))
    model_calls = []

    def unresolved_model(**kwargs):
        model_calls.append(kwargs["titles"])
        return []

    monkeypatch.setattr(cli, "resolve_unmatched_work_with_llm", unresolved_model)
    output = tmp_path / "result.json"
    run = CliRunner().invoke(cli.app, [
        "crawl-generate", "--candidate-id", item.id, "--content-type", "goods", "--prepare-only", "--output", str(output),
    ])
    assert run.exit_code == 0, (run.output, run.exception)
    result = json.loads(output.read_text(encoding="utf-8"))
    with repo.connect() as conn:
        jobs = conn.execute("SELECT request_id FROM pipeline_jobs WHERE stage='generate'").fetchall()
        if expected_id is None:
            assert result["status"] == "work_id_unresolved_skipped"
            assert model_calls and all(titles == [PRODUCT_TITLE] for titles in model_calls)
            assert jobs == []
        else:
            assert result["status"] == "generation_pending", result
            assert result["menu_work_ids"] == [expected_id]
            assert model_calls == []
            assert [job[0] for job in jobs] == [result["request_id"]]
            raw = conn.execute("SELECT raw_payload FROM raw_document WHERE url=?", (PRODUCT_URL,)).fetchone()
            capture_record = json.loads(raw[0])
            assert capture_record["work_match_audit"]["status"] == "matched_official_goods_listing"
            assert capture_record["work_match_audit"]["listing_title"] == LISTING_TITLE
            assert capture_record["work_match_audit"]["detail_title"] == PRODUCT_TITLE
            assert [(match["menu_work_id"], match["basis"]) for match in capture_record["work_match_evidence"]] == [
                (expected_id, "official_listing_title"),
            ]

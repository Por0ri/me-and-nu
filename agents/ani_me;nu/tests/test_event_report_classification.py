import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from ani_menu_agent import cli, generation, source_freshness, storage
from ani_menu_agent.classification import (
    infer_period_content_type,
    infer_strong_content_type,
    is_completed_event_report,
)
from ani_menu_agent.models import ContentPackage, Fact, SourceEvidence, StructuredWorkReference
from ani_menu_agent.source_policy import supported_content_types_for_sources, validate_content_type_source_support
from ani_menu_agent.sources.page_collector import SourcePageCapture


TITLE = "劇場版『遊☆戯☆王』公開記念舞台挨拶が開催！ 風間俊介、津田健次郎が作品への想いを語る"
REPORT = (
    "原画展は12月に開催されます。11月20日の上映初日には公開記念舞台挨拶が実施。"
    "二人が登壇して思い出を語りました。舞台挨拶のオフィシャルレポートを紹介します。"
)


@pytest.fixture
def report_package():
    source = SourceEvidence(
        id="eeo_events", role="editorial", publisher="eeo Media", title=TITLE,
        url="https://eeo.today/media/2026/11/26/416178/", published_at="2026-11-26",
    )
    return ContentPackage(
        request_id="report", topic=TITLE, content_kind="information", content_type="event",
        event_start="2026-12-12", sources=[source],
        facts=[Fact(id="capture", source_ids=[source.id], fact_type="source_page_capture",
                    statement=REPORT, details={"captured_url": str(source.url)})],
    )


def test_completed_report_recovers_news_even_with_an_unrelated_stored_schedule(report_package):
    package = report_package
    assert infer_period_content_type(package) == "news"
    assert infer_strong_content_type(package) == "news"

    package.facts[0].details["captured_url"] = "https://eeo.today/other/"
    assert infer_period_content_type(package) == "event"
    package.facts[0].details.clear()
    package.facts[0].source_ids = ["linked_page"]
    assert infer_strong_content_type(package) == "event"


@pytest.mark.parametrize(("title", "text"), [
    ("来週、舞台挨拶を開催！", REPORT),
    ("劇場版 舞台挨拶のチケット抽選受付が開始", REPORT),
    ("劇場版 舞台挨拶が開催！", "今年も舞台挨拶を開催します。昨年は" + REPORT),
    ("劇場版 舞台挨拶が開催！", "舞台挨拶が開催予定。前回の舞台挨拶の公式レポートを公開。"),
    ("劇場版 舞台挨拶が開催！", "舞台挨拶の公式レポートを後日公開します。"),
    ("劇場版 舞台挨拶が開催！", "舞台挨拶が実施。舞台挨拶の公式レポートも後日公開。"),
    ("劇場版 舞台挨拶が開催！", "原画展が開催されました。原画展の公式レポートを紹介します。"),
    ("劇場版 原画展が開催！", REPORT),
    (TITLE, ""),
])
def test_upcoming_events_and_off_topic_reports_are_not_rerouted(title, text):
    assert not is_completed_event_report(title, text)


def test_korean_stage_greeting_report():
    assert is_completed_event_report("개봉 무대인사 후기", "극장에서 무대인사가 열렸어.")


@pytest.mark.parametrize("age_days,expected_status", [
    (0, "generation_pending"), (365, "stale_candidate_skipped"),
])
def test_crawler_queues_recaps_as_news_by_publication_date(
    tmp_path, monkeypatch, report_package, offline_two_card_curator, age_days, expected_status,
):
    primary = report_package.sources[0]
    today = datetime.now(source_freshness.KST).date()
    stamp = (today - timedelta(days=age_days)).isoformat()
    capture = SourcePageCapture(
        source_id=primary.id, url=primary.url, title=TITLE.replace("遊☆戯☆王", "鬼滅の刃"),
        text=REPORT, main_text=REPORT, fetched_at=f"{today}T01:00:00Z", published_at=stamp,
        event_start="2020-01-01", event_end="2020-01-02", image_urls=[],
        structured_work_references=[StructuredWorkReference(relation="about", name="鬼滅の刃")],
    )
    repo = cli.AgentRepository(path=tmp_path / "period.sqlite3")
    monkeypatch.setattr(cli, "AgentRepository", lambda: repo)
    monkeypatch.setattr(storage.get_settings(), "duplicate_baseline_path", None)
    monkeypatch.setattr(cli, "collect_official_page", lambda *a, **kw: capture)
    monkeypatch.setattr(cli, "_add_same_work_catalog_images", lambda *a, **kw: 0)
    monkeypatch.setattr(cli, "image_curator", offline_two_card_curator)
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **kw: pytest.fail("Unexpected HTTP call"))
    monkeypatch.setattr(cli, "resolve_unmatched_work_with_llm", lambda **kw: pytest.fail("Unexpected LLM call"))
    output = tmp_path / "result.json"
    run = CliRunner().invoke(cli.app, [
        "crawl-generate", "--source", primary.id, "--url", str(primary.url),
        "--content-type", "event", "--prepare-only", "--output", str(output),
    ])
    assert run.exit_code == 0, (run.output, run.exception)
    result = json.loads(output.read_text(encoding="utf-8"))
    assert (result["status"], result["content_type"]) == (expected_status, "news")
    with repo.connect() as conn:
        queued = conn.execute(
            "SELECT request_id, json_extract(payload_json, '$.content_type') FROM pipeline_jobs WHERE stage='generate'"
        ).fetchall()
    if age_days:
        assert queued == []
    else:
        assert [tuple(row) for row in queued] == [(result["request_id"], "news")]
        package = repo.load_content_package(result["request_id"], "information", content_type=queued[0][1])
        assert package.event_start is None and package.event_end is None
        assert package.sources[0].published_at == stamp


def test_news_permission_is_specific_to_the_article_and_approved_primary_source(report_package):
    validate_content_type_source_support("news", report_package)
    assert "news" not in supported_content_types_for_sources({"eeo_events"})
    report_package.sources[0].title = "劇場版 舞台挨拶の開催が決定！"
    with pytest.raises(ValueError):
        validate_content_type_source_support("news", report_package)
    report_package.sources[0].title = TITLE
    report_package.sources[0] = report_package.sources[0].model_copy(update={"id": "src_tamashiiweb_com"})
    report_package.facts[0].source_ids = ["src_tamashiiweb_com"]
    with pytest.raises(ValueError):
        validate_content_type_source_support("news", report_package)


def test_news_permission_checks_registry_domain(report_package):
    foreign_url = "https://unrelated.example/report"
    report_package.sources[0] = SourceEvidence.model_validate(
        {**report_package.sources[0].model_dump(), "url": foreign_url}
    )
    report_package.facts[0].details["captured_url"] = foreign_url
    with pytest.raises(ValueError):
        validate_content_type_source_support("news", report_package)


def test_real_copy_writer_offers_only_news_for_the_routed_report(report_package, monkeypatch):
    def inspect(messages):
        payload = json.loads(messages[-1][1].rsplit("\n", 1)[-1])
        assert payload["available_content_types"] == [{"code": "news"}]
        raise RuntimeError("inspected offline")

    model = SimpleNamespace(with_structured_output=lambda *a, **kw: SimpleNamespace(invoke=inspect))
    repo = SimpleNamespace(
        prior_cover_image_fingerprints=lambda **kw: [], recent_copy_examples=lambda **kw: [],
        active_content_types=lambda: [{"code": "event"}, {"code": "news"}],
    )
    monkeypatch.setattr(generation, "AgentRepository", lambda: repo)
    monkeypatch.setattr(generation, "get_settings", lambda: SimpleNamespace(openai_api_key="test", model_name="test"))
    monkeypatch.setattr(generation, "attach_menu_work_ids", lambda pkg: None)
    monkeypatch.setattr(generation, "copy_image_pool", lambda pkg, *, limit: [])
    monkeypatch.setattr(generation, "load_work_catalog", lambda: [])
    monkeypatch.setattr(generation, "ChatOpenAI", lambda **kw: model)
    with pytest.raises(RuntimeError, match="inspected offline"):
        generation.generate_copy_deck(report_package, requested_content_type="news")

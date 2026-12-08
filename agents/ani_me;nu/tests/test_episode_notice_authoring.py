import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ani_menu_agent import cli, generation
from ani_menu_agent.agents.content_generation import detail_writer, graph
from ani_menu_agent.agents.reviewer import agent as reviewer
from ani_menu_agent.models import ContentPackage
from ani_menu_agent.period_copy import episode_evidence_missing, reported_terms
from ani_menu_agent.nodes import rights_preflight
from ani_menu_agent.period_repair import evidence_snapshot
from ani_menu_agent.sources.page_collector import SourcePageCapture
from ani_menu_agent.sources import episode_evidence as recovery
from ani_menu_agent.sources.models import Source
from ani_menu_agent.storage import AgentRepository

SERIES = "Tensei Kizoku, Kantei Skill de Nariagaru 3rd Season"
TITLE = f"Episode 9 of {SERIES} is out!"
SUMMARY = f"Episode 9 of {SERIES} has been released natively!"
URL = "https://animeschedule.net/anime/tensei-kizoku-kantei-skill-de-nariagaru-3rd-season"
POSTED = "2026-11-22T15:00:00+00:00"


@pytest.fixture
def episode():
    raw = json.loads(
        (Path(__file__).resolve().parents[1] / "examples" / "sample_content.json").read_text(
            encoding="utf-8"
        )
    )
    raw.update(
        topic=TITLE,
        content_type="news",
        content_kind="information",
        menu_work_ids=[667],
        detail_body="",
        sources=[
            dict(
                id="anime_schedule_rss",
                title=TITLE,
                publisher="AnimeSchedule RAW RSS",
                url=URL,
                is_official=False,
                role="reference",
                discovered_via_source_id="anime_schedule_rss",
                published_at=POSTED,
                discovery_title=TITLE,
                feed_entry_guid=f"{SERIES} Episode 9",
            )
        ],
        facts=[
            dict(
                id="episode-item",
                fact_type="source_page_capture",
                statement=TITLE + "\n" + SUMMARY,
                source_ids=["anime_schedule_rss"],
                verified=False,
                details={
                    "captured_title": TITLE,
                    "captured_url": URL,
                    "published_at": POSTED,
                    "verification_status": "not_performed",
                },
            )
        ],
    )
    return ContentPackage.model_validate(raw)


@pytest.mark.parametrize("module", [generation, detail_writer])
def test_actual_writer_messages_carry_the_item_quotes_and_feed_post_time(
    episode, monkeypatch, module
):
    # Richer packages still go through both ordinary writers.
    episode.facts.append(
        episode.facts[0].model_copy(
            update={
                "id": "extra",
                "fact_type": "creator_comment",
                "statement": "The director discussed the score.",
                "verified": True,
                "details": {"feed_entry_guid": episode.sources[0].feed_entry_guid},
            }
        )
    )
    messages = []

    def invoke(request):
        messages.extend(request)
        raise RuntimeError("fixture captured")

    monkeypatch.setattr(
        module,
        "ChatOpenAI",
        lambda **_: SimpleNamespace(
            with_structured_output=lambda *a, **kw: SimpleNamespace(invoke=invoke)
        ),
    )
    monkeypatch.setattr(
        module,
        "get_settings",
        lambda: SimpleNamespace(openai_api_key="fixture", model_name="fixture"),
    )
    monkeypatch.setattr(module, "load_work_catalog", lambda: [])
    if module is generation:
        monkeypatch.setattr(generation, "copy_image_pool", lambda pkg, **_: pkg.images[:2])
        monkeypatch.setattr(generation, "attach_menu_work_ids", lambda _: None)
        monkeypatch.setattr(generation, "supported_content_types_for_sources", lambda _: {"news"})
        monkeypatch.setattr(
            generation,
            "AgentRepository",
            lambda: SimpleNamespace(
                prior_cover_image_fingerprints=lambda **_: [],
                recent_copy_examples=lambda **_: [],
                active_content_types=lambda: [{"code": "news"}],
            ),
        )
    with pytest.raises(RuntimeError, match="fixture captured"):
        if module is generation:
            generation.generate_copy_deck(episode, requested_content_type="news")
        else:
            detail_writer.write_detail_body(
                {"package": episode.model_dump(mode="json"), "allow_llm": True}
            )
    data = json.loads(messages[-1][1].rsplit("\n", 1)[-1])
    notice, edition, detail = data["reported_terms"]
    assert detail["fact_id"] == "extra" and detail["term"] == "episode_detail"
    assert notice["excerpt"] == TITLE and edition["excerpt"] == SUMMARY
    assert edition["edition"] == "original_language" and notice["fact_id"] == "episode-item"
    assert notice["feed_posted_at"] == POSTED
    assert notice["feed_posted_at_kst"] == "2026-11-23T00:00:00+09:00"
    assert not notice["verified"] and not edition["verified"]
    assert "streaming service" in messages[0][1]
    if module is detail_writer:
        assert data["facts"][0]["source_excerpt"] == TITLE + "\n" + SUMMARY
    assert not episode_evidence_missing(episode)


@pytest.mark.parametrize("revision", [False, True])
def test_title_only_returns_to_crawler_before_either_paid_writer(episode, revision, monkeypatch):
    episode.facts[0].statement = TITLE

    def paid(*args, **kwargs):
        pytest.fail("A title-only item must return to the crawler before the writers")

    monkeypatch.setattr(graph, "copy_writer", paid)
    monkeypatch.setattr(graph, "write_detail_body", paid)
    result = graph.build_content_generation_agent().invoke(
        {
            "package": episode.model_dump(mode="json"),
            "allow_llm": True,
            "needs_revision": revision,
            "revision_owners": ["detail_writer"] if revision else [],
        }
    )
    assert result["status"] == "needs_crawler_update"
    assert result["qa_report"][0]["code"] == "EPISODE_NOTICE_EVIDENCE_MISSING"


def test_profile_date_or_another_item_cannot_supply_episode_evidence(episode):
    episode.facts[0].details["published_at"] = "2026-01-05T12:00:00+09:00"
    assert "feed_posted_at" not in reported_terms(episode)[0]
    episode.sources[0].feed_entry_guid = f"{SERIES} Episode 8"
    assert reported_terms(episode) == []
    assert episode_evidence_missing(episode)
    episode.sources[0].id = "other_editorial_news"
    assert not episode_evidence_missing(episode)


@pytest.mark.parametrize("same_item", [True, False])
def test_recollection_reads_the_exact_episode_from_a_refreshed_listing(
    episode, monkeypatch, same_item
):
    source = episode.sources[0]
    episode.facts[0].statement = TITLE
    profile = SourcePageCapture(
        source_id=source.id,
        url=URL,
        title=SERIES,
        text="Series premiere 2025-01-03.",
        published_at="2025-01-03",
        fetched_at="2026-11-23T17:00:00Z",
        image_urls=[],
    )
    item = dict(
        source_id=source.id,
        url=URL,
        title=TITLE,
        summary=SUMMARY + "\nSynopsis: The scouts meet their missing captain.",
        published_at=POSTED,
        feed_entry_guid=source.feed_entry_guid if same_item else f"{SERIES} Episode 10",
    )
    repo = SimpleNamespace(
        stored_episode_capture=lambda *_: {},
        indexed_episode_page=lambda *_: ("0" * 64, {}),
        episode_source_records=lambda *_: [],
        load_discovery_candidate=lambda _: item,
        _supplement_same_work_official_images=lambda pkg, **_: pkg.images,
        prior_cover_image_fingerprints=lambda **_: [],
    )
    monkeypatch.setattr(cli, "collect_official_page", lambda *_a, **_kw: profile)
    monkeypatch.setattr(cli, "immediate_news_action_expiry", lambda _: {"status": "not_applicable"})
    monkeypatch.setattr(cli, "_add_same_work_catalog_images", lambda *_a: 0)
    result, _ = cli.recollect_period_evidence(repo, episode)
    assert episode_evidence_missing(result) == (not same_item)
    assert "Series premiere" not in result.facts[0].statement
    assert result.sources[0].published_at == POSTED


def test_real_reader_note_and_repeated_title_are_returned_but_missing_platform_is_allowed(
    episode, monkeypatch
):
    episode.cards = episode.cards[:2]
    for card in episode.cards:
        card.title_lines = ["3기 9화 공개"]
        card.body_sentences = ["AnimeSchedule 페이지 제목에 3기 9화 공개 소식이 올라왔어."]
    episode.detail_body = (
        "출처 발췌문이나 공개 시점, 시청 경로, 회차 내용은 확인할 수 없어. "
        "그러니 실제 공개가 검증됐다고 단정하거나 어디서 볼 수 있는지 덧붙이진 않을게."
    )
    monkeypatch.setattr(
        reviewer,
        "AgentRepository",
        lambda: SimpleNamespace(persist_generated_content=lambda *a, **kw: None),
    )
    monkeypatch.setattr(
        reviewer,
        "ChatOpenAI",
        lambda **_: pytest.fail("Deterministic return should precede paid review"),
    )
    result = reviewer.review_content(
        {"package": episode.model_dump(mode="json"), "minimal_review": True}
    )
    reasons = {(i["code"], i["page"]) for i in result["qa_report"]}
    assert {("EDITORIAL_NOTE_IN_READER_COPY", None), ("CARD_REDUNDANT", 2)} <= reasons
    episode.detail_body = (
        "3기 9화 원어판 공개 알림이 올라왔어. 국내 방영 일정은 아직 발표되지 않았어."
    )
    episode.cards[1].body_sentences = ["이번에 공개 소식이 올라온 건 9화 원어판이야."]
    assert [issue.code for issue in reviewer._reported_term_issues(episode)] == ["EPISODE_NOTICE_EVIDENCE_MISSING"]


def test_release_and_edition_are_held_before_images_or_authoring(episode, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A sparse notice should be returned before image selection or paid writing")

    monkeypatch.setattr(graph, "copy_writer", unexpected)
    monkeypatch.setattr(graph, "write_detail_body", unexpected)
    monkeypatch.setattr("ani_menu_agent.nodes.copy_image_pool", unexpected)
    state = {"package": episode.model_dump(mode="json"), "allow_llm": True}
    for result in (rights_preflight(state), graph.build_content_generation_agent().invoke(state)):
        assert result["status"] == "needs_crawler_update"
        assert result["qa_report"][0]["code"] == "EPISODE_NOTICE_EVIDENCE_MISSING"
    assert evidence_snapshot(episode)["episode_claims"] == []


def test_release_metadata_and_other_episodes_do_not_reopen_a_held_notice(episode):
    source = episode.sources[0]
    episode.sources.insert(0, source.model_copy(update={"id": "art-source", "title": "Poster"}))
    extra = episode.facts[0].model_copy(update={
        "id": "preview", "verified": True, "fact_type": "episode_preview",
        "statement": "The captain confronts the scouts.", "details": {"feed_entry_guid": "Episode 8"},
    })
    episode.facts.append(extra)
    assert episode_evidence_missing(episode)
    extra.details["feed_entry_guid"] = source.feed_entry_guid
    assert not episode_evidence_missing(episode)
    assert evidence_snapshot(episode)["episode_claims"] == [extra.statement]
    extra.fact_type = "release_date"
    assert episode_evidence_missing(episode)


def test_second_card_must_actually_use_the_episode_detail(episode):
    episode.facts[0].statement += "\nSynopsis: The scouts meet their missing captain."
    episode.cards = episode.cards[:2]
    card = episode.cards[1]
    card.title_lines = ["이번에 나온 건 원어판이야"]
    card.body_sentences = []
    card.fact_ids = [episode.facts[0].id]
    assert any(issue.code == "CARD_REDUNDANT" for issue in reviewer._reported_term_issues(episode))
    card.title_lines = ["정찰대 앞에 다시 나타난 대장"]
    assert not reviewer._reported_term_issues(episode)


def test_reviewer_catches_repeated_attribution_missing_content_inventory_and_inferred_language(
    episode,
):
    episode.cards[0].body_sentences = ["AnimeSchedule RSS가 3기 9화 공개 소식을 전했어."]
    episode.cards[1].body_sentences = ["이번에 나온 건 일본어판이야."]
    episode.detail_body = (
        "장면이나 줄거리, 한국에서 볼 수 있는 플랫폼 정보는 "
        "이 알림에 담겨 있지 않으니 덧붙이지 않을게."
    )
    issues = {(i.code, i.page) for i in reviewer._reported_term_issues(episode)}
    assert {
        ("EDITORIAL_NOTE_IN_READER_COPY", 1),
        ("EDITORIAL_NOTE_IN_READER_COPY", None),
        ("COPY_UNGROUNDED", 2),
    } <= issues


@pytest.fixture
def official_episode(episode):
    source = Source(id="studio_news", name="Studio", url="https://studio.example/news/", category="official_news",
                    role="primary", collection="html", status="active", region="JP", content_types=["news"],
                    work_title_original="転生貴族、鑑定スキルで成り上がる")
    page = dict(source_id=source.id, url="https://studio.example/news/ep9", title=f"{SERIES} Episode 9 preview",
                menu_work_ids=[667], fetched_at=POSTED, text="Synopsis: The returning scouts find the bridge deserted.",
                image_urls=["https://studio.example/ep9.jpg"],
                image_alt_text={"https://studio.example/ep9.jpg": "Episode 9 preview still"},
                image_asset_kinds={"https://studio.example/ep9.jpg": "scene_still"})
    return source, page


def test_cached_official_episode_reenters_generation_with_citations_and_matching_still(episode, official_episode, monkeypatch):
    source, page = official_episode
    repo = AgentRepository()
    repo.persist_page_capture(page, source.region)
    from ani_menu_agent.sources.registry import load_source_registry
    episode_feed = next(s for s in load_source_registry().sources if s.id == "anime_schedule_rss")
    monkeypatch.setattr(cli, "load_source_registry", lambda: SimpleNamespace(sources=[episode_feed, source]))
    monkeypatch.setattr(cli, "immediate_news_action_expiry", lambda _: {"status": "not_applicable"})
    monkeypatch.setattr(cli, "_add_same_work_catalog_images", lambda *_: 0)
    monkeypatch.setattr(repo, "_supplement_same_work_official_images", lambda pkg, **_: pkg.images)
    monkeypatch.setattr(cli, "curate_source_images", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "collect_official_page", lambda *_a, **_kw: pytest.fail("Unnecessary profile refetch"))
    result, capture = cli.recollect_period_evidence(repo, episode)
    assert capture["episode_lookup"]["outcome"] == "stored_page"
    assert capture["episode_lookup"]["official_page_reads"] == 0
    assert not episode_evidence_missing(result)
    fact = result.facts[-1]
    assert fact.source_ids == [source.id] and not fact.verified
    assert fact.details["source_url"] == page["url"] and fact.details["anilist_id"] == 185756
    assert result.images[-1].related_fact_ids == [fact.id] and result.images[-1].menu_work_ids == [667]
    assert reported_terms(result)[-1]["publisher"] == source.name


@pytest.mark.parametrize("change", [
    {"title": f"{SERIES} Episode 8 preview"},
    {"title": SERIES.replace("3rd", "2nd") + " Episode 9 preview"},
    {"title": f"{SERIES} Episodes 9–10 preview"},
    {"title": f"{SERIES} 通算 第9話"},
    {"url": "https://wrong.example/news/ep9"},
    {"menu_work_ids": [19]},
    {"text": "The official episode preview has been released."},
    {"text": "Episode 8\nSynopsis: The returning scouts find the bridge deserted."},
])
def test_unrelated_or_unusable_pages_keep_notice_held(episode, official_episode, change):
    source, page = official_episode
    repo = SimpleNamespace(indexed_episode_page=lambda _: ("0"*64, {}),
                           episode_source_records=lambda *_: [dict(page, **change)])
    result = recovery.enrich_episode_notice(episode, repo, [source], stop_requested=lambda: False, allow_fetch=False)
    assert result["outcome"] == "no_matching_evidence" and episode_evidence_missing(episode)


def test_listing_link_is_only_a_lead_and_fetches_are_bounded(episode, official_episode, monkeypatch):
    source, page = official_episode
    repo = AgentRepository()
    second_run = episode.model_copy(deep=True)
    monkeypatch.setattr(recovery.page_collector, "_get_html", lambda *_: (
        '<a href="https://other.example/ep9">Episode 9</a><a href="/news/ep9">Episode 9 preview</a>',
        str(source.url)))
    def get_page(_source, url, **kwargs):
        assert url == page["url"] and not kwargs["expand_related_pages"]
        return SourcePageCapture.model_validate(page)
    monkeypatch.setattr(recovery.page_collector, "collect_official_page", get_page)
    stats = recovery.enrich_episode_notice(episode, repo, [source], stop_requested=lambda: False)
    assert stats["official_page_reads"] == 2 and stats["outcome"] == "fetched_page"
    cached = recovery.enrich_episode_notice(second_run, repo, [source], stop_requested=lambda: False)
    assert cached["official_page_reads"] == 0 and cached["outcome"] == "stored_page"


def test_new_official_capture_wakes_only_matching_parked_job_once():
    repo = AgentRepository()
    page = dict(source_id="frieren_official", url="https://frieren-anime.jp/news/test/",
                title="葬送のフリーレン 第2期 第9話", text="あらすじ：旅の途中、フリーレンたちは見覚えのある村に立ち寄る。",
                menu_work_ids=[43], fetched_at=POSTED, image_urls=[])
    key = "official-episode:182255:9"
    wait = f"{key}:{'0'*64}"
    job = repo.enqueue_pipeline_job(lane="time_sensitive", stage="crawl", idempotency_key="period-repair:test",
                                    request_id="test", payload={"content_type": "news"})
    def park(reason):
        claimed = repo.claim_pipeline_job(stage="crawl", worker_id="worker")
        assert claimed and claimed.job_id == job.job_id
        repo.finish_pipeline_job(job.job_id, worker_id="worker", status="cancelled", error=reason)
    park(wait)
    repo.persist_page_capture(dict(page, title=page["title"].replace("9", "8")), "JP")
    repo.schedule_period_repair("news")
    assert repo.claim_pipeline_job(stage="crawl", worker_id="worker") is None
    repo.persist_page_capture(page, "JP")
    repo.schedule_period_repair("news")
    version, saved = repo.indexed_episode_page(key)
    assert saved["url"] == page["url"] and version != "0"*64
    park(f"{key}:{version}")
    repo.persist_page_capture(page, "JP")
    repo.schedule_period_repair("news")
    assert repo.claim_pipeline_job(stage="crawl", worker_id="worker") is None


def test_numbering_and_season_aliases_are_unambiguous():
    assert recovery._key("Ao no Hako 2nd Season") == recovery._key("Ao no Hako Season 2")
    assert recovery._key("Ranma ½ (2024) 3rd Season") != recovery._key("Ranma ½")
    from decimal import Decimal
    headline = "#09 断頭台のアウラ - STORY｜アニメ『葬送のフリーレン』公式サイト"
    assert recovery._matching_page(headline, ["葬送のフリーレン"], {1}, Decimal(9),
                                   url="https://frieren-anime.jp/story/1st/ep09/", first_season=True)
    assert not recovery._matching_page(headline, ["葬送のフリーレン"], {1}, Decimal(9),
                                       url="https://frieren-anime.jp/story/2nd/ep09/", first_season=True)

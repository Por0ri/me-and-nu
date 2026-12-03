import pytest
from bs4 import BeautifulSoup

from ani_menu_agent.cli import _captured_image_assets
from ani_menu_agent.image_selection import InsufficientCardImages, assign_distinct_images, copy_image_pool, image_visual_keys
from ani_menu_agent.layout_engine import build_cards
from ani_menu_agent.models import ContentPackage, CopyCard, ImageAsset, RightsStatus, SourceEvidence
from ani_menu_agent.period_cover import plan_period_cover
from ani_menu_agent.period_story_panels import is_episode_article_still, news_cover_priority, story_cover_panels
from ani_menu_agent.policy import POLICY
from ani_menu_agent.quality import check_images
from ani_menu_agent.sources.page_collector import _image_candidates


def package(content_type, title):
    source = SourceEvidence(
        id="article", title=title, publisher="Official", is_official=True,
        url="https://example.com/articles/42",
    )
    return ContentPackage(
        request_id="design", topic=title, content_type=content_type,
        content_kind="information", sources=[source],
    )


def photo(group, name, caption, kind="unknown"):
    return ImageAsset(
        id=name, source_url=group.sources[0].url, url=f"https://example.com/media/{name}.jpg",
        source_caption=caption, width=1280, height=720, asset_kind=kind,
    )


def test_eeo_keeps_photo_labels_with_their_own_figure():
    article = "https://eeo.today/media/2026/11/16/411934/"
    soup = BeautifulSoup("""
    <article><div class="article_content">
      <h2>A賞：アクリルスタンド（全5種）</h2>
      <figure><img src="data:image/jpeg;base64,AA" data-src-img="/photos/a.jpg"></figure>
      <p>▼木製スプーン</p><figure><img src="/photos/b.jpg"></figure>
      <h3>イベント概要</h3><figure><img src="/photos/c.jpg"></figure>
      <figure><img src="/photos/d.jpg"><img src="/photos/e.jpg"><figcaption>セット全体</figcaption></figure>
      <a href="/media/2026/11/17/411945/"><img src="/photos/related.jpg"></a>
    </div></article>""", "html.parser")
    urls, captions = _image_candidates(soup, article)
    prefix = "https://eeo.today/photos/"
    assert set(urls) == {prefix + name + ".jpg" for name in "abcde"}
    assert captions == {prefix + "a.jpg": "A賞：アクリルスタンド（全5種）", prefix + "b.jpg": "木製スプーン"}
    source = package("goods", "A賞とB賞 発売決定").sources[0]
    items = [{"url": url, "id": url.split("/")[-1], "alt_text": captions.get(url, ""),
              "source_page_title": source.title} for url in urls]
    stored = {i.id: i for i in _captured_image_assets({"images": items}, source, [42])}
    assert stored["a.jpg"].source_caption == captions[prefix + "a.jpg"]
    assert stored["c.jpg"].source_caption == ""


def test_news_pair_requires_same_article_stills_and_consistent_episode():
    group = package("news", "第2話PV公開")
    cover = photo(group, "cover", "第2話 先行カット")
    next_episode = photo(group, "other-episode", "第３話 場面写真")
    merch = photo(group, "merch", "第2話 場面写真", "goods_product")
    other_article = photo(group, "unrelated", "第2話 場面写真").model_copy(
        update={"source_url": "https://example.com/articles/99"}
    )
    same = photo(group, "same", "第２話 場面写真").model_copy(
        update={"source_url": "https://example.com/articles/42/"}
    )
    assert news_cover_priority(group, cover) == 3
    assert story_cover_panels(group, cover, [next_episode, merch, other_article]) is None
    assert story_cover_panels(group, cover, [next_episode, merch, other_article, same]) == (
        "news_episode_pair", [same]
    )


def test_pv_attached_to_japanese_title_and_new_release_key_visual():
    group = package("news", "放送直前特別PVが解禁")
    still = photo(group, "still", "先行カット")
    assert news_cover_priority(group, still) == 3
    group = package("news", "劇場版の制作決定")
    key = photo(group, "poster", "キービジュアル", "official_key_visual")
    assert news_cover_priority(group, key) > news_cover_priority(group, still)
    assert story_cover_panels(group, key, [still]) is None
    group = package("news", "第3期放送決定")
    assert news_cover_priority(group, photo(group, "teaser", "ティザービジュアル")) == 2


def test_cafe_cover_needs_separate_menu_and_bonus_photographs():
    group = package("event", "공식 컬래버 카페 행사")
    key = photo(group, "cover", "공식 행사 키비주얼")
    menu = photo(group, "latte", "딸기 라테")
    bonus = photo(group, "bonus", "주문 특전 코스터")
    guide = photo(group, "guide", "라테 메뉴판")
    ambiguous = photo(group, "both", "라테와 주문 특전 코스터")
    assert story_cover_panels(group, key, [guide, ambiguous, bonus]) is None
    assert story_cover_panels(group, key, [menu, bonus]) == ("event_collab_triptych", [menu, bonus])


def _published_photos(group, *photos):
    group.images = [im.model_copy(update={
        "official": True, "download_status": "downloaded", "attribution_text": "Official",
        "rights_status": RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED,
        "rights_checked_at": "2026-11-24T00:00:00Z", "rights_evidence_url": im.source_url,
    }) for im in photos]


def _assign_deck(group, *requested):
    cards = [CopyCard(page=n, role="cover" if n == 1 else "ending" if n == len(requested) else "detail",
                      title_lines=["9화 소식"], image_id=image_id)
             for n, image_id in enumerate(requested, 1)]
    assigned = assign_distinct_images(cards, group)
    group.cards = build_cards(assigned, group.images, package=group)
    return [card.image_id for card in group.cards]


@pytest.mark.parametrize("size", [(1280, 720), (960, 1280)])
def test_single_episode_still_follows_poster_in_preflight_and_real_cards(size):
    group = package("news", "3기 9화 예고편")
    poster = photo(group, "poster", "메인 포스터", "official_key_visual")
    still = photo(group, "s", "3기 9화 선행 컷").model_copy(update={"width": size[0], "height": size[1]})
    unconnected = photo(group, "other", "무관한 기사")
    _published_photos(group, unconnected, still, poster)
    assert [im.id for im in copy_image_pool(group, limit=2)] == ["poster", "s"]
    assert _assign_deck(group, "s", "poster") == ["poster", "s"]
    assert plan_period_cover(group) is None


def test_stacked_stills_leave_art_for_every_inside_card():
    group = package("news", "第３期 第９話PV")
    one = photo(group, "s1", "第9話 先行カット")
    two = photo(group, "s2", "第9話 場面写真")
    poster = photo(group, "poster", "キービジュアル", "official_key_visual")
    _published_photos(group, one, two, poster)
    assert _assign_deck(group, "poster", "s1")[1] == "poster"
    template, extras = plan_period_cover(group)
    assert template == "news_episode_pair"
    assert {group.cards[0].image_id, extras[0].id} == {"s1", "s2"}
    assert set(_assign_deck(group, "poster", "s1", "s2")) == {"poster", "s1", "s2"}
    assert group.cards[0].image_id == "poster"
    assert plan_period_cover(group) is None


def test_prior_cover_and_still_renditions_do_not_unlock_a_pair():
    group = package("news", "第9話PV")
    one = photo(group, "s1", "第9話 先行カット")
    rendition = photo(group, "rendition", "第9話 場面写真").model_copy(update={"derived_from_image_id": "s1"})
    poster = photo(group, "poster", "キービジュアル", "official_key_visual")
    _published_photos(group, one, rendition, poster)
    assert _assign_deck(group, "s1", "poster")[0] == "poster"
    assert plan_period_cover(group) is None
    group.prior_image_fingerprints = list(image_visual_keys(poster))
    assert _assign_deck(group, "poster", "s1")[1] == "poster"
    assert plan_period_cover(group) is None


@pytest.mark.parametrize("caption", ["3기 9.5화 선행 컷", "２기 9화 선행 컷"])
def test_mismatched_episode_or_season_never_fills_an_inside_slot(caption):
    group = package("news", "3기 9화 예고편")
    wrong = photo(group, "wrong", caption)
    good = photo(group, "good", "3기 9화 스틸")
    poster = photo(group, "poster", "키비주얼", "official_key_visual")
    _published_photos(group, wrong, good, poster)
    assert not is_episode_article_still(group, wrong)
    assert [im.id for im in copy_image_pool(group, limit=3)] == ["poster", "good"]


def test_episode_season_cover_and_small_work_poster_share_selection_and_final_layout():
    group = package("news", "Episode 8 of Sample Season 2 is out!")
    group.menu_work_ids = [714]
    source = SourceEvidence(
        id="anime_schedule_rss", title=group.topic, url="https://animeschedule.net/anime/sample-season-2",
        publisher="AnimeSchedule", is_official=False, role="reference",
    )
    catalog = SourceEvidence(
        id="kitsu_anime_catalog", title="Sample", url="https://kitsu.io/api/edge/anime/22",
        publisher="Kitsu", is_official=False, role="reference", allowed_asset_hosts=["media.kitsu.app"],
    )
    group.sources = [source]
    group.images = [
        ImageAsset(
            id=name, source_url=provenance.url, url=url, provenance_source=provenance,
            asset_kind=kind, menu_work_ids=[714], width=460, height=height, download_status="downloaded",
            rights_status=RightsStatus.PUBLIC_EDITORIAL_RISK_ACCEPTED, attribution_text=provenance.publisher,
            rights_evidence_url=provenance.url, rights_checked_at="2026-11-26T00:00:00Z",
        ) for name, provenance, url, kind, height in (
            ("season", source, "https://img.animeschedule.net/production/assets/public/img/anime/jpg/default/sample-season-2.jpg", "unknown", 648),
            ("work", catalog, "https://media.kitsu.app/anime/poster_images/22/original.jpg", "catalog_poster", 651),
        )
    ]
    assert [im.id for im in copy_image_pool(group, limit=2)] == ["season", "work"]
    assert _assign_deck(group, "work", "season") == ["season", "work"]
    cover, inside = group.cards
    assert cover.layout.template == "cover_immersive" and cover.layout.image_box.width == .97
    assert inside.image_label == "작품 이미지" and inside.layout.background_style == "blur"
    box = inside.layout.image_box
    assert box.x + box.width / 2 == pytest.approx(.5)
    assert box.bottom <= inside.layout.text_overlay_box.y
    assert box.width * POLICY.logical_card_width * POLICY.image_quality_target_dpr <= 460 * POLICY.max_image_upscale
    assert not any(issue.page == 2 and issue.code == "IMAGE_LOW_RESOLUTION" for issue in check_images(group))

    generic = group.images[1]
    for invalid in (
        generic.model_copy(update={"menu_work_ids": [99]}),
        generic.model_copy(update={"derived_from_image_id": "season"}),
    ):
        group.images[1] = invalid
        with pytest.raises(InsufficientCardImages):
            copy_image_pool(group, limit=2)
    group.images[1] = generic
    group.content_type = "event"
    with pytest.raises(InsufficientCardImages):
        copy_image_pool(group, limit=2)

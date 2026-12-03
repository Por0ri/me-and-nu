from bs4 import BeautifulSoup

from ani_menu_agent.sources.models import Source
from ani_menu_agent.sources.page_collector import (
    _article_outbound_links,
    _extract_article_text,
    _image_candidates,
    _is_decorative_image_url,
    _published_date_from_html,
    _recal_event_dates_from_html,
    _secure_redirect_target,
    _structured_work_references,
    collect_official_page,
)


def test_recal_dates_skip_malformed_event_and_match_page_heading() -> None:
    html = '''<html><main><h1>진격의 거인 팝업스토어</h1></main>
    <script type="application/ld+json">{"@graph":[
      {"@type":"Event","name":"진격의 거인 팝업스토어","startDate":"bad","endDate":"bad"},
      {"@type":"Event","name":"진격의 거인 팝업스토어",
        "startDate":"2026-11-12T17:00+09:00","endDate":"2026-11-12T07:59Z"},
      {"@type":"Event","name":"진격의 거인 팝업스토어",
        "startDate":"2026-11-12","endDate":"2026-12-03"}
    ]}</script></html>'''
    soup = BeautifulSoup(html, "html.parser")

    start, end, evidence = _recal_event_dates_from_html(soup, "recal_kr")

    assert (start, end) == ("2026-11-12", "2026-12-03")
    assert evidence and "startDate=2026-11-12" in evidence


def test_recal_detail_prefers_body_art_over_shared_og_image() -> None:
    html = '''<html><head>
    <meta property="og:image" content="/images/shared-placeholder.webp">
    </head><body><main><article><h1>Anime popup</h1>
      <img src="/images/event-key-visual.webp" width="1200" height="800" alt="행사 비주얼">
    </article></main></body></html>'''
    soup = BeautifulSoup(html, "html.parser")

    urls, _ = _image_candidates(
        soup, "https://recal.kr/ko/e/offline/anime-popup"
    )

    assert "https://recal.kr/images/event-key-visual.webp" in urls
    assert "https://recal.kr/images/shared-placeholder.webp" not in urls


def test_tamashii_item_prefers_own_full_gallery_to_og_and_recommendations():
    root = "https://tamashiiweb.com"
    html = """<meta property="og:image" content="/storage/images/products/thumbnail/og.webp">
    <main><div class="productMainSummary"><div class="productMainImg">
      <a data-fancybox="images" href="/storage/images/products/main/cover.webp" data-caption="cover"></a>
      <a data-fancybox="images" href="/storage/images/products/sub/pose.webp" data-caption="pose"></a>
      <a data-fancybox="images" href="/storage/images/products/sub/pose.webp"></a>
      <a data-fancybox="images" href="/assets/img/noimg/1920_1080.png"></a>
      <a data-fancybox="images" href="https://other.example/storage/images/products/main/other.webp"></a>
    </div></div><aside><img src="/storage/images/products/thumbnail/other.webp"></aside></main>"""
    soup = BeautifulSoup(html, "html.parser")
    urls, captions = _image_candidates(soup, root + "/item/16148/")
    assert urls == [root + "/storage/images/products/main/cover.webp", root + "/storage/images/products/sub/pose.webp"]
    assert [captions[url] for url in urls] == ["cover", "pose"]
    soup.select_one(".productMainSummary").decompose()
    assert _image_candidates(soup, root + "/item/16148/")[0] == [root + "/storage/images/products/thumbnail/og.webp"]
    soup.select_one("meta")["content"] = "/assets/img/noimg/1920_1080.png"
    assert _image_candidates(soup, root + "/item/16148/")[0] == []


def test_recal_event_text_keeps_schedule_and_venue_but_skips_related_events() -> None:
    html = '''<html><body><main>
      <section><h1>진격의 거인 팝업스토어</h1></section>
      <div class="concert-module__LuVtza__grid2">
        <div class="concert-module__bx">행사 일정 2026 회차 · 22일 11.12 시작 12.03 종료</div>
        <div class="concert-module__bx">장소 · 메모 AK PLAZA 수원 5F</div>
        <div class="concert-module__LuVtza__side2">
          <div class="concert-module__LuVtza__sameBox">같은 달 행사 다른 애니 행사</div>
        </div>
      </div>
    </main></body></html>'''
    soup = BeautifulSoup(html, "html.parser")

    text = _extract_article_text(
        html, "https://recal.kr/ko/e/offline/attack-on-titan", soup
    )

    assert "11.12 시작" in text
    assert "12.03 종료" in text
    assert "AK PLAZA 수원 5F" in text
    assert "다른 애니 행사" not in text


def test_recal_keeps_published_start_without_inventing_a_close_from_duration() -> None:
    html = """<main><h1>필름콘서트 울산</h1>
      <script type="application/ld+json">{"@type":"Event","name":"필름콘서트 울산",
         "startDate":"2026-11-28T17:00:00+09:00"}</script>
      <div style="grid-area:sched"><div><b>공연 일시</b><span>1회</span></div>
         <button><em>11월 28일 · 1회차</em><strong>17:00</strong></button></div>
      <div style="grid-area:info"><div><span>러닝타임</span><b>2시간</b></div></div>
    </main>"""
    def parse(markup):
        return _recal_event_dates_from_html(BeautifulSoup(markup, "html.parser"), "recal_music")

    start, end, quote = parse(html)
    assert (start, end) == ("2026-11-28T17:00:00+09:00", None)
    assert "startDate=" in quote and "endDate=" not in quote
    assert parse(html.replace("2시간", "미정"))[:2] == (start, None)
    assert parse(html.replace('"name":"필름콘서트 울산"', '"name":"다른 공연"')) == (None, None, None)


def test_character_index_keeps_structured_facts_from_profile_links() -> None:
    html = (
        "<html><body><main><h1>Character search</h1><p>Official profile index.</p>"
        '<a href="/character/luffy/index.html">Monkey D. Luffy 懸賞金 30億ベリー '
        "組織 麦わらの一味 誕生日 5月5日</a>"
        '<a href="/character/zoro/index.html">Roronoa Zoro 懸賞金 11億1100万ベリー '
        "組織 麦わらの一味 誕生日 11月11日</a>"
        '<a href="/news/other/">Related news item</a></main></body></html>'
    )
    soup = BeautifulSoup(html, "html.parser")

    text = _extract_article_text(html, "https://one-piece.com/character/index.html", soup)

    assert "Monkey D. Luffy" in text
    assert "30億ベリー" in text
    assert "Roronoa Zoro" in text
    assert "Related news item" not in text


def test_external_original_links_are_extracted_only_from_article_body() -> None:
    soup = BeautifulSoup(
        '<html><body><nav><a href="https://official.example/nav">Official</a></nav>'
        '<article><h1>Anime announcement</h1>'
        '<a href="https://official.example/news/123">公式発表</a>'
        '<a href="https://other.example/?session=secret">session</a>'
        '<a href="https://other.example/article">related article</a></article>'
        '<aside><a href="https://other.example/sidebar">sidebar</a></aside></body></html>',
        "html.parser",
    )

    links = _article_outbound_links(soup, "https://aggregator.example/story/1")

    assert [(str(link.url), link.text) for link in links] == [
        ("https://official.example/news/123", "公式発表"),
        ("https://other.example/article", "related article"),
    ]


def test_jsonld_collects_only_about_and_mentions_work_references() -> None:
    html = '''<html><head><script type="application/ld+json">
    {"@context":"https://schema.org","@graph":[
      {"@type":"NewsArticle","headline":"Collaboration cafe announced",
       "author":{"@type":"Person","name":"A. Writer"},
       "about":{"@type":"CreativeWork","name":"Naruto",
                "url":"https://example.com/naruto"},
       "mentions":[{"@type":"CreativeWork","name":"Frieren"}]}
    ]}
    </script></head><body><article>Text mentions One Piece too.</article></body></html>'''
    soup = BeautifulSoup(html, "html.parser")

    references = _structured_work_references(soup)

    assert [(item.relation, item.name) for item in references] == [
        ("about", "Naruto"),
        ("mention", "Frieren"),
    ]
    assert str(references[0].url) == "https://example.com/naruto"


def test_animeanime_goods_work_requires_tag_lead_and_verified_product_agreement() -> None:
    article = "https://animeanime.jp/article/2026/11/08/104583.html"
    product = "https://mayla.jp/SHOP/aca0409.html"
    html = f"""<main class="thm-main"><article class="arti-body">
      <p>アニメ『葬送のフリーレン』より、イヤオブジェが登場。</p><p>別作品『他の物語』もある。</p></article>
      <section class="main-relation-link"><ul class="relation-link-list">
      <li><a href="{product}">葬送のフリーレン アイコニック イヤオブジェ</a></li></ul></section>
      <section class="main-feature"><div class="feature-group">
      <h3 class="feature-title"><a href="/special/2067/recent/葬送のフリーレン">葬送のフリーレン</a></h3>
      <h3 class="feature-title"><a href="/special/123/recent/他の物語">他の物語</a></h3>
      </div></section></main>"""

    def references(markup, product_url=product):
        return _structured_work_references(
            BeautifulSoup(markup, "html.parser"), article_url=article, verified_product_url=product_url,
        )

    assert [(item.relation, item.name) for item in references(html)] == [("about", "葬送のフリーレン")]
    assert not references(html, "")
    assert not references(html.replace("葬送のフリーレン アイコニック", "他の物語 アイコニック"))
    assert not references(html.replace("『葬送のフリーレン』より", "『葬送のフリーレン』と『他の物語』より"))
    assert not references(html.replace("より、", "よりも人気の別作品"))
    assert not references(html.replace('class="main-feature"', 'class="recommendations"'))


def test_one_piece_story_index_keeps_arc_episode_ranges() -> None:
    html = (
        "<html><body><main><p>Current story: Elbaf arc.</p>"
        '<a href="/story/egghead/index.html">エッグヘッド編 原作 105巻1058話～111巻1126話 '
        "アニメ 1089話〜1155話</a>"
        '<a href="/story/land_of_wano2/index.html">ワノ国編 原作 90巻909話～105巻1057話 '
        "アニメ 892話～1088話</a>"
        '<a href="/news/related/">Related news</a></main></body></html>'
    )
    soup = BeautifulSoup(html, "html.parser")

    text = _extract_article_text(html, "https://one-piece.com/story/index.html", soup)

    assert "エッグヘッド編" in text
    assert "105巻1058話" in text
    assert "ワノ国編" in text
    assert "Related news" not in text


def test_decorative_site_assets_are_excluded_from_image_candidates() -> None:
    assert _is_decorative_image_url("https://orb-cafe.com/assets/images/common/logo.svg")
    assert _is_decorative_image_url("https://orb-cafe.com/assets/icon_search.png")
    assert not _is_decorative_image_url(
        "https://orb-cafe.com/wp-content/uploads/frieren_main_info_kv.webp"
    )


def test_same_host_http_canonical_redirect_is_rewritten_to_https() -> None:
    assert _secure_redirect_target(
        "https://heroaca.com/news/28707",
        "http://heroaca.com/news/28707/",
    ) == "https://heroaca.com/news/28707/"


def test_cross_host_or_nonstandard_http_redirect_is_not_upgraded() -> None:
    assert _secure_redirect_target(
        "https://heroaca.com/news/28707",
        "http://other.example/news/28707/",
    ) == "http://other.example/news/28707/"
    assert _secure_redirect_target(
        "https://heroaca.com/news/28707",
        "http://heroaca.com:8080/news/28707/",
    ) == "http://heroaca.com:8080/news/28707/"


def test_image_candidates_ignore_sidebar_and_related_article_images() -> None:
    soup = BeautifulSoup(
        '<html><head><meta property="og:image" content="/assets/ogp.jpg"></head>'
        "<body><main><article><h1>Official event</h1>"
        '<img src="/uploads/event-main.jpg" alt="Event visual"></article></main>'
        '<aside><img src="/uploads/unrelated-recommendation.jpg" alt="Related"></aside>'
        "</body></html>",
        "html.parser",
    )

    image_urls, _ = _image_candidates(soup, "https://anime.example/news/123/")

    assert "https://anime.example/uploads/event-main.jpg" in image_urls
    assert "https://anime.example/assets/ogp.jpg" in image_urls
    assert "https://anime.example/uploads/unrelated-recommendation.jpg" not in image_urls


def test_one_piece_character_profile_excludes_other_character_recommendations() -> None:
    soup = BeautifulSoup(
        '<main><div class="el-pic-block__pic__inner">'
        '<img src="/img/character/luffy/luffy_02.jpg"></div>'
        '<div class="el-card-block__pic__inner">'
        '<img src="/o/assets/images/anime/character/data/zoro/face.jpg"></div></main>',
        "html.parser",
    )

    image_urls, _ = _image_candidates(soup, "https://one-piece.com/character/luffy/index.html")

    assert image_urls == ["https://one-piece.com/img/character/luffy/luffy_02.jpg"]


def test_specific_article_body_wins_over_broad_main_container() -> None:
    soup = BeautifulSoup(
        '<main><div class="news_detail_cont">'
        '<img src="/uploads/story-image.jpg" alt="Story">'
        '<a href="/news/related/">related story</a></div>'
        '<aside><img src="/uploads/recommended.jpg" alt="Recommendation">'
        '<a href="/news/unrelated/">recommendation</a></aside></main>',
        "html.parser",
    )

    image_urls, _ = _image_candidates(soup, "https://anime.example/news/123/")

    assert image_urls == ["https://anime.example/uploads/story-image.jpg"]


def test_image_candidates_ignore_linked_related_news_cards_inside_article_scope() -> None:
    soup = BeautifulSoup(
        "<html><body><article><h1>Current story</h1>"
        '<img src="/uploads/current-story.jpg" alt="Current story">'
        '<ul><li class="el-card-block__item">'
        '<a href="/news/other-story/"><img src="/uploads/other-story.jpg" '
        'alt="Unrelated story"></a></li></ul></article></body></html>',
        "html.parser",
    )

    image_urls, _ = _image_candidates(soup, "https://anime.example/news/current-story/")

    assert "https://anime.example/uploads/current-story.jpg" in image_urls
    assert "https://anime.example/uploads/other-story.jpg" not in image_urls


def test_image_candidates_prefer_larger_official_cms_rendition() -> None:
    soup = BeautifulSoup(
        '<article><img src="/news/SYS/CONTENTS/abc123/w707" alt="Official visual"></article>',
        "html.parser",
    )

    image_urls, descriptions = _image_candidates(soup, "https://anime.example/news/123/")

    assert image_urls[0] == "https://anime.example/news/SYS/CONTENTS/abc123/w1200"
    assert "https://anime.example/news/SYS/CONTENTS/abc123/w707" not in image_urls
    assert descriptions[image_urls[0]] == "Official visual"


def test_publication_date_uses_json_ld_when_open_graph_date_is_missing() -> None:
    soup = BeautifulSoup(
        '<script type="application/ld+json">'
        '{"@type":"NewsArticle","datePublished":"2026-10-19T10:00:00+09:00"}'
        "</script>",
        "html.parser",
    )

    assert _published_date_from_html(soup) == "2026-10-19T10:00:00+09:00"


def test_publication_date_does_not_guess_from_event_date_in_article_body() -> None:
    soup = BeautifulSoup("<article>開催日: 2026年10月30日</article>", "html.parser")

    assert _published_date_from_html(soup) is None


def test_episode_schedule_profile_has_no_article_date_even_with_absolute_airtimes():
    soup = BeautifulSoup(
        '<time class="countdown-time" datetime="6d 2h 26m">6d 2h 26m</time>'
        '<time class="release-time" datetime="2026-11-30T00:00+09:00">Episode 10 Raw</time>'
        '<p>Season premiere <time datetime="2026-09-28">September 28</time></p>', "html.parser",
    )
    assert _published_date_from_html(soup, "https://animeschedule.net/anime/series") is None
    article = BeautifulSoup(
        '<time datetime="6d 2h 26m"></time><time datetime="2026-11-23T00:01:00+09:00"></time>', "html.parser",
    )
    assert _published_date_from_html(article) == "2026-11-23T00:01:00+09:00"


def test_publication_date_reads_exact_date_near_article_headline() -> None:
    soup = BeautifulSoup(
        "<main><p class='generated-class'>2026/09/29</p><h1>Official news</h1>"
        "<p>Event begins 2026/10/08</p></main>",
        "html.parser",
    )

    assert _published_date_from_html(soup) == "2026-09-29"


def test_page_capture_follows_trusted_article_links_for_additional_official_images(
    monkeypatch,
) -> None:
    from ani_menu_agent.sources import page_collector

    source = Source(
        id="anime_official",
        name="공식 사이트",
        url="https://anime.example/news/",
        category="anime",
        role="primary",
        collection="html",
        status="active",
        region="JP",
        allowed_asset_hosts=["anime.example"],
    )
    seed_html = """
    <html><head><title>공식 소식</title>
    <meta property="article:published_time" content="2026-10-14T09:00:00+09:00">
    <meta property="og:image" content="/media/main-visual.jpg"></head><body>
    <a href="/news/2026/12345/">특집 상세 보기</a>
    <a href="https://untrusted.example/news/999/">외부 링크</a>
    <img src="/assets/icon-small.png" width="32" height="32" alt="아이콘">
    </body></html>
    """
    detail_html = """
    <html><head><title>Anime Pop-up Event</title>
    <meta property="og:title" content="Anime Pop-up Event">
    <meta property="og:image" content="/media/original-event-visual.webp"></head>
    <body><img src="/media/thumbnail-event.jpg" width="120" height="80" alt="행사 사진">
    </body></html>
    """
    requested: list[str] = []

    def fake_get_html(url, _source, _timeout):
        requested.append(url)
        return (seed_html if url.endswith("/news/") else detail_html), url

    monkeypatch.setattr(page_collector, "_get_html", fake_get_html)

    capture = collect_official_page(source, "https://anime.example/news/")

    assert "https://anime.example/news/2026/12345/" in requested
    assert capture.published_at == "2026-10-14T09:00:00+09:00"
    assert not any("untrusted.example" in url for url in requested)
    assert "https://anime.example/media/original-event-visual.webp" in {
        str(url) for url in capture.image_urls
    }
    assert (
        capture.image_source_pages["https://anime.example/media/original-event-visual.webp"]
        == "https://anime.example/news/2026/12345/"
    )
    event_image_url = "https://anime.example/media/original-event-visual.webp"
    assert capture.image_source_titles[event_image_url] == "Anime Pop-up Event"


def test_page_capture_can_disable_related_images_for_content_generation(monkeypatch) -> None:
    from ani_menu_agent.sources import page_collector

    source = Source(
        id="anime_official",
        name="Official site",
        url="https://anime.example/news/",
        category="anime",
        role="primary",
        collection="html",
        status="active",
        region="JP",
        allowed_asset_hosts=["anime.example"],
    )
    html = """
    <html><head><title>Specific article</title></head><body>
      <a href="/news/other-story/">Related story with unrelated image</a>
      <img src="/media/current-story.jpg" alt="Current story visual">
    </body></html>
    """
    requested: list[str] = []

    def fake_get_html(url, _source, _timeout):
        requested.append(url)
        return html, url

    monkeypatch.setattr(page_collector, "_get_html", fake_get_html)
    capture = collect_official_page(
        source,
        "https://anime.example/news/current-story/",
        expand_related_pages=False,
    )

    assert requested == ["https://anime.example/news/current-story/"]
    assert [str(url) for url in capture.image_urls] == [
        "https://anime.example/media/current-story.jpg"
    ]


def test_event_capture_keeps_campaign_dates_and_images_with_their_named_sections(
    monkeypatch, tmp_path
):
    from ani_menu_agent.sources import page_collector
    from ani_menu_agent.storage import AgentRepository

    url = "https://anime.example/news/campaign/"
    source = Source(
        id="campaign", name="Campaign", url=url, category="anime", role="primary",
        collection="html", status="active", region="JP", content_types=["event", "news"],
    )
    html = """<title>横浜市との大型タイアップ</title><article>
        <p>1.【詳細】限定ステッカー</p><p>【配布期間】令和８年12月4日(金)〜12月20日(日)</p>
        <p><img src="/media/sticker.jpg" alt="ステッカー"></p>
        <p>2.【詳細】スタンプラリー</p><p>【実施期間】令和８年12月４日(金)〜12月20日(日)</p>
        <p><img src="/media/stamp.jpg" alt="スタンプ"></p>
        <p>3.京急電鉄コラボ</p><p>【開催期間】令和８年12月４日(金)〜令和９年２月14日(金)</p>
        <p><img src="/media/train.jpg" alt="列車"></p></article>"""
    monkeypatch.setattr(page_collector, "_get_html", lambda *_args: (html, url))
    capture = collect_official_page(source, url, content_type="event")
    assert capture.event_scope == "【詳細】限定ステッカー / 【詳細】スタンプラリー"
    assert (capture.event_start, capture.event_end) == ("2026-12-04", "2026-12-20")
    assert capture.event_date_evidence in capture.text
    assert "京急電鉄" in capture.source_article_text
    assert "京急電鉄" not in capture.text
    assert {str(u).rsplit("/", 1)[-1] for u in capture.image_urls} == {"sticker.jpg", "stamp.jpg"}
    repository = AgentRepository(tmp_path / "scoped-event.sqlite3")
    repository.initialize()
    repository.persist_page_capture(capture.model_dump(mode="json"), "JP")
    with repository.connect() as connection:
        row = connection.execute("SELECT raw_text FROM raw_document").fetchone()
        assert row["raw_text"] == capture.source_article_text

    unscoped = collect_official_page(source, url, content_type="news", expand_related_pages=False)
    assert unscoped.event_scope is None
    assert unscoped.event_end is None
    assert "京急電鉄" in unscoped.text


def test_page_capture_falls_back_to_specific_article_body_when_precision_parser_is_empty(
    monkeypatch,
) -> None:
    from ani_menu_agent.sources import page_collector

    source = Source(
        id="anime_official",
        name="Official site",
        url="https://anime.example/news/",
        category="anime",
        role="primary",
        collection="html",
        status="active",
        region="JP",
        allowed_asset_hosts=["anime.example"],
    )
    html = """
    <html><body>
      <nav>Global navigation must not become article content</nav>
      <div class="news_detail_cont">
        <img src="/media/calendar.jpg" alt="Calendar">
        <p>新作カレンダーは12月発売予定です。</p>
        <p>価格は1,760円です。</p>
      </div>
      <footer>Footer noise must not become article content</footer>
    </body></html>
    """

    monkeypatch.setattr(page_collector, "_get_html", lambda *_args: (html, html_url))
    monkeypatch.setattr(page_collector.trafilatura, "extract", lambda *_args, **_kwargs: None)
    html_url = "https://anime.example/news/calendar/"

    capture = collect_official_page(
        source,
        html_url,
        expand_related_pages=False,
    )

    assert "新作カレンダーは12月発売予定です。" in capture.text
    assert "価格は1,760円です。" in capture.text
    assert "Global navigation" not in capture.text
    assert "Footer noise" not in capture.text

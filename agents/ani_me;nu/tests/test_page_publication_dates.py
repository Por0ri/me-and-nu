import json

import pytest
from bs4 import BeautifulSoup

from ani_menu_agent.sources.page_collector import _published_date_from_html


ITEM = "https://tamashiiweb.com/item/16148/"
SHOP = "https://shop.example/catalog/figure"
SCHEDULE = (
    '<div class="productInfoList"><time datetime="2026-12-01">2026年12月1日</time>～'
    '<time datetime="2027-06">2027年6月</time>発売予定</div>'
)


def schema(data):
    return '<script type="application/ld+json">' + json.dumps(data) + '</script>'


def published(markup, url, *, content_type=None):
    return _published_date_from_html(
        BeautifulSoup(markup, "html.parser"), url, content_type=content_type
    )


@pytest.mark.parametrize("url,detail", [
    (ITEM, ""),
    (SHOP, '<meta property="og:type" content="product">'),
    (SHOP, schema({"@type": "Product", "dateCreated": "2024-05-02",
                   "review": {"@type": "Review", "datePublished": "2026-11-25"}})),
    (SHOP, schema({"@type": "WebPage", "mainEntity": {"@type": "ProductGroup"}})),
    (SHOP, '<main itemscope itemtype="https://schema.org/Product"></main>'),
    (SHOP, schema({"@type": "ExhibitionEvent", "startDate": "2026-12-01"})),
])
def test_item_or_event_calendar_is_not_publication(url, detail):
    assert published(detail + SCHEDULE, url) is None


def test_related_items_and_other_articles_cannot_supply_the_item_publication_date():
    graph = {"@graph": [
        {"@type": "WebPage", "@id": ITEM, "dateCreated": "2026-08-01"},
        {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "dateCreated": "2026-08-02"}]},
        {"@type": "NewsArticle", "url": "https://tamashiiweb.com/news/123/",
         "datePublished": "2026-08-03"},
        {"@type": "Article", "url": "https://[invalid", "datePublished": "2026-08-03"},
    ]}
    related = ('<section itemscope itemtype="https://schema.org/Review">'
               '<meta itemprop="datePublished" content="2026-08-04"></section>')
    assert published(schema(graph) + related + SCHEDULE, ITEM) is None


@pytest.mark.parametrize("explicit", [
    '<meta property="article:published_time" content="2026-12-01">',
    '<time itemprop="datePublished" datetime="2026-12-01"></time>',
    schema({"@type": "WebPage", "@id": ITEM, "datePublished": "2026-12-01"}),
    schema({"@type": "Article", "mainEntityOfPage": {"@id": ITEM}, "datePublished": "2026-12-01"}),
])
def test_explicit_document_publication_can_equal_reservation_date(explicit):
    assert published(SCHEDULE + explicit, ITEM) == "2026-12-01"


def test_goods_news_keeps_own_timestamp_with_related_product():
    graph = {"@graph": [
        {"@type": "Product", "url": SHOP, "dateCreated": "2024-12-01"},
        {"@type": "NewsArticle", "datePublished": "2026-10-19T10:00:00+09:00",
         "about": {"@type": "Product", "releaseDate": "2026-12-01"}},
    ]}
    assert published(schema(graph), "https://publisher.example/news/new-figure") == (
        "2026-10-19T10:00:00+09:00"
    )


GOODS_WITHOUT_PAGE_METADATA = """
    <main><h1>フィギュア</h1>
    <dl><dt>予約開始日</dt><dd><time datetime="2026-12-01">2026年12月1日</time></dd></dl>
    <table><tr><th>発売日</th><td><time datetime="2027-06-10">2027年6月10日</time></td></tr></table>
    <aside><article><header><h2>おすすめ</h2>
       <time itemprop="datePublished" datetime="2026-07-05"></time></header></article></aside>
    <div class="related-products"><p class="article-date">2026/07/08</p></div></main>
"""


def test_unmarked_goods_calendar_and_recommended_articles_have_no_publication():
    markup = GOODS_WITHOUT_PAGE_METADATA + "<aside>" + schema({
        "@type": "NewsArticle", "datePublished": "2026-03-01",
    }) + "</aside>"
    assert published(markup, SHOP, content_type="goods") is None


@pytest.mark.parametrize("main_date", [
    '<meta property="article:published_time" content="2026-11-25">',
    '<article><header><h1>新作紹介</h1><time datetime="2026-11-25"></time></header></article>',
    '<p class="entry-date">2026/11/25</p>',
])
def test_goods_news_reads_its_own_date_not_sidebar_or_goods_schedule(main_date):
    assert published(GOODS_WITHOUT_PAGE_METADATA + main_date, SHOP, content_type="goods") == "2026-11-25"


def test_goods_header_reservation_label_is_not_an_editorial_byline():
    markup = '<article><header><h1>商品案内</h1><p>予約開始日: <time datetime="2026-12-01"></time></p></header></article>'
    assert published(markup, SHOP, content_type="goods") is None

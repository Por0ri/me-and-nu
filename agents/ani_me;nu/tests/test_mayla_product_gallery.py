import json

import pytest

from ani_menu_agent.models import RightsBasis, RightsStatus
from ani_menu_agent.sources import page_collector
from ani_menu_agent.sources.period_images import CC0, compact_image_exclusions, maker_photo_fields
from ani_menu_agent.sources.registry import load_source_registry

SOURCE = next(s for s in load_source_registry().sources if s.id == "anime_anime_goods")
ARTICLE = "https://animeanime.jp/article/2026/11/08/104583.html"
PRODUCT = "https://mayla.jp/SHOP/aca0409.html"
GALLERY = "https://mayla.jp/mainItem/item/aca0409/main.html?v=1.1"
IMG = "https://maylaclassic.com/mainItem/item/aca0409/images/"
TITLE = "葬送のフリーレン アイコニック イヤオブジェ"
SEED = f"""<main><article class="arti-body">{TITLE} フリーレンとヒンメルの2モデル。</article>
<section class="main-relation-link"><a href="{PRODUCT}">{TITLE} - MAYLA</a></section></main>
<footer>掲載画像の無断転載を禁じます。</footer>"""
DETAIL = f"""<h1>{TITLE}</h1><script>
loadhtml2("#mainItemTop","/mainItem/item/aca0409/main.html?v=1.1");
</script>"""
MODELS = [
    {"name": "フリーレン", "main": IMG + "wh.jpg", "details": [IMG + "wh_detail.jpg"]},
    {"name": "ヒンメル", "main": IMG + "bl.jpg",
     "details": [IMG + "bl.jpg", "https://unrelated.example/ad.jpg"]},
]
FRAGMENT = f"<script data-gallery-models>{json.dumps(MODELS)}</script>"


def capture(monkeypatch, seed=SEED, detail=DETAIL, fragment=FRAGMENT):
    documents = {ARTICLE: seed, PRODUCT: detail, GALLERY: fragment}
    visited = []

    def get_html(url, _source, _timeout):
        visited.append(url)
        return documents[url], url

    monkeypatch.setattr(page_collector, "_get_html", get_html)
    captured = page_collector.collect_official_page(SOURCE, ARTICLE, content_type="goods")
    return captured, visited


def test_maker_gallery_without_notice_supplies_scoped_photos_without_claiming_license(monkeypatch):
    result, visited = capture(monkeypatch)
    assert visited == [ARTICLE, PRODUCT, GALLERY]
    assert str(result.verified_product_url) == PRODUCT
    assert result.goods_model_names == ["フリーレン", "ヒンメル"]
    compact = compact_image_exclusions(result.model_dump(mode="json"))
    assert compact["verified_product_url"] == PRODUCT
    assert compact["goods_model_names"] == result.goods_model_names
    assert [str(url) for url in result.image_urls] == [
        IMG + "wh.jpg", IMG + "bl.jpg", IMG + "wh_detail.jpg",
    ]
    assert [(str(row.page_url), row.reason) for row in result.image_exclusions] == [
        (ARTICLE, "explicit_no_redistribution_notice")
    ]
    for url in result.image_urls:
        fields = maker_photo_fields(result.product_photo_permissions, str(url))
        assert fields["rights_status"] == RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED
        assert fields.get("rights_basis") is None
        assert str(fields["source_url"]) == PRODUCT
        assert fields["rights_evidence_url"] and fields["rights_checked_at"]
        assert "CC0" not in fields["attribution_text"]


def test_grants_and_restrictions_are_bound_to_each_product_photo(monkeypatch):
    grant = json.dumps({"@type": "ImageObject", "contentUrl": IMG + "bl.jpg", "license": CC0})
    restricted = IMG + "wh_detail.jpg"
    restriction = json.dumps({
        "@type": "ImageObject", "contentUrl": restricted,
        "license": "https://creativecommons.org/licenses/by-nd/4.0/",
    })
    fragment = FRAGMENT + f'<script type="application/ld+json">{grant}</script>'
    detail = DETAIL + f'<script type="application/ld+json">{restriction}</script>'
    result, _ = capture(monkeypatch, fragment=fragment, detail=detail)
    photo = IMG + "bl.jpg"
    assert [str(url) for url in result.image_urls] == [IMG + "wh.jpg", photo]
    assert restricted not in result.product_photo_permissions
    assert [str(url) for url in result.image_exclusions[-1].image_urls] == [restricted]
    fields = maker_photo_fields(result.product_photo_permissions, photo)
    assert fields["rights_status"] == RightsStatus.ALLOWED
    assert fields["rights_basis"] == RightsBasis.LICENSE
    assert "CC0" in fields["attribution_text"]
    regular = maker_photo_fields(result.product_photo_permissions, IMG + "wh.jpg")
    assert regular["rights_status"] == RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED
    assert regular.get("rights_basis") is None
    assert fields["asset_kind"] == "goods_product"
    assert str(fields["rights_evidence_url"]) == GALLERY
    assert fields["provenance_source"].publisher == "MAYLA"
    assert fields["depicted_entities"] == ["ヒンメル"]
    assert result.image_depicted_entities[photo] == ["ヒンメル"]
    assert "ヒンメル" in result.image_alt_text[photo]
    assert str(fields["provenance_source"].url) == PRODUCT
    copied = {photo.replace("aca0409", "another"): result.product_photo_permissions[photo]}
    assert not maker_photo_fields(copied, next(iter(copied)))


@pytest.mark.parametrize("notice_page", ["product", "gallery"])
def test_manufacturer_prohibition_overrides_individual_grant(monkeypatch, notice_page):
    notice = "<footer>無断転載を禁じます。</footer>"
    grant = json.dumps({"@type": "ImageObject", "contentUrl": IMG + "bl.jpg", "license": CC0})
    fragment = FRAGMENT + f'<script type="application/ld+json">{grant}</script>'
    blocked, _ = capture(
        monkeypatch, detail=DETAIL + (notice if notice_page == "product" else ""),
        fragment=fragment + (notice if notice_page == "gallery" else ""),
    )
    assert not blocked.image_urls and not blocked.product_photo_permissions
    assert blocked.image_exclusions[-1].reason == "manufacturer_no_redistribution"


@pytest.mark.parametrize(("seed", "detail", "expected"), [
    (SEED, DETAIL.replace(TITLE, "別の作品のイヤオブジェ"), [ARTICLE, PRODUCT]),
    (SEED.replace("main-relation-link", "sidebar-related-products"), DETAIL, [ARTICLE]),
    (SEED.replace("</section>", '<a href="https://mayla.jp/SHOP/aaa0001.html">別の商品</a></section>'),
     DETAIL, [ARTICLE]),
])
def test_wrong_or_ambiguous_goods_are_not_linked(monkeypatch, seed, detail, expected):
    result, visited = capture(monkeypatch, seed=seed, detail=detail)
    assert visited == expected
    assert not result.verified_product_url and not result.goods_model_names


def test_gallery_loader_cannot_fetch_a_different_sku(monkeypatch):
    result, visited = capture(monkeypatch, detail=DETAIL.replace("aca0409/main", "abc0001/main"))
    assert visited == [ARTICLE, PRODUCT]
    assert str(result.verified_product_url) == PRODUCT
    assert not result.product_photo_permissions and not result.goods_model_names


@pytest.mark.parametrize(("summary", "named", "photos"), [
    ("『葬送のフリーレン』からヒンメルモデルを紹介。",
     ["ヒンメル"], ["bl.jpg"]),
    ("全2モデルのうちヒンメルのみ紹介。", ["ヒンメル"], ["bl.jpg"]),
    ("キャラクターをイメージした全2モデルが登場。",
     [], ["wh.jpg", "bl.jpg", "wh_detail.jpg"]),
    ("全3モデルが登場。", [], []),
    ("予約の受付を開始。", [], []),
])
def test_public_photos_follow_article_model_scope(monkeypatch, summary, named, photos):
    result, _ = capture(
        monkeypatch,
        seed=SEED.replace("フリーレンとヒンメルの2モデル。", summary),
    )
    assert result.goods_model_names == named
    assert [str(url) for url in result.image_urls] == [IMG + photo for photo in photos]
    assert str(result.verified_product_url) == PRODUCT


def test_shared_gallery_photo_is_excluded_for_single_named_model(monkeypatch):
    shared = IMG + "display.jpg"
    models = [dict(model, details=[shared]) for model in MODELS]
    grants = [{"@type": "ImageObject", "contentUrl": url, "license": CC0}
              for url in (shared, IMG + "bl.jpg")]
    result, _ = capture(
        monkeypatch, seed=SEED.replace("フリーレンとヒンメルの2モデル。", "ヒンメルモデル。"),
        fragment=(f"<script data-gallery-models>{json.dumps(models)}</script>"
                  f'<script type="application/ld+json">{json.dumps(grants)}</script>'),
    )
    assert [str(url) for url in result.image_urls] == [IMG + "bl.jpg"]

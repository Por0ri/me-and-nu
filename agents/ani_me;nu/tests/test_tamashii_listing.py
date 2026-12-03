import pytest

from ani_menu_agent.discovery import parse_html_listing
from ani_menu_agent.sources.models import Source
from ani_menu_agent.storage import AgentRepository


def source(source_id="src_tamashiiweb_com", host="tamashiiweb.com"):
    return Source(
        id=source_id, name="Goods", url=f"https://{host}/", category="goods",
        content_types=["goods"], role="primary", collection="html", status="active", region="JP",
    )


PRODUCT = """
<li class="kvSlide__item"><article><a href="/item/16148/">
  <p class="kvSlide__brand">S.H.Figuarts</p><p class="kvSlide__name">甘露寺蜜璃</p>
  <p class="kvSlide__date"><time datetime="2026-12-01">2026年12月1日</time>予約開始
    <time datetime="2027-06">2027年6月</time>発売予定</p>
</a></article></li>"""
HEADLINE = "【鬼滅の刃】「S.H.Figuarts 甘露寺蜜璃」が登場！"
NOTICE = f"""
<li class="topicList__item itemList__item"><article><a href="/item/16148">
  <h3 class="itemList__title">{HEADLINE}</h3>
  <p class="itemList__date"><time datetime="2026-11-26">2026年11月26日</time></p>
</a></article></li>"""


@pytest.mark.parametrize("html", [PRODUCT + NOTICE, NOTICE + PRODUCT])
def test_tamashii_product_announcement_wins_in_either_dom_order(html):
    items = parse_html_listing(html, source())
    assert [(item.title, item.published_at) for item in items] == [(HEADLINE, "2026-11-26")]
    assert items[0].publication_basis == "tamashii_topic_listing"


def test_tamashii_schedule_only_product_has_no_publication_date():
    tile = """<li class="productList__item"><a href="/item/12345/">
        <p class="productList__name">ベジータ</p>
        <p class="productList__date"><time datetime="2027-06-01">2027年6月1日</time>発送予定</p>
        </a></li>"""
    items = parse_html_listing(PRODUCT + tile, source())
    assert [(item.title, item.published_at) for item in items] == [
        ("S.H.Figuarts 甘露寺蜜璃", None), ("ベジータ", None),
    ]
    assert all(item.publication_basis is None for item in items)


def test_tamashii_undated_announcement_never_inherits_reservation_date():
    notice = NOTICE.replace('class="itemList__date"', 'class="kvSlide__date"')
    items = parse_html_listing(PRODUCT + notice, source())
    assert [(item.title, item.published_at) for item in items] == [(HEADLINE, None)]
    assert items[0].publication_basis is None


@pytest.mark.parametrize("source_id,host", [
    ("src_tamashiiweb_com", "other.example"), ("other_source", "tamashiiweb.com"),
])
def test_other_sources_keep_their_own_listing_date_and_duplicate_order(source_id, host):
    html = """<li><article><a href="/item/16148/">
        <h3>First article headline</h3><time datetime="2026-11-20">20 November</time>
    </a></article></li>""" + NOTICE
    items = parse_html_listing(html, source(source_id, host))
    assert [(item.title, item.published_at) for item in items] == [("First article headline", "2026-11-20")]
    assert items[0].publication_basis is None


@pytest.mark.parametrize("recrawl,date,basis", [
    (NOTICE, "2026-11-26", "tamashii_topic_listing"), (PRODUCT, None, None),
])
def test_recrawl_updates_legacy_product_date_in_place(tmp_path, recrawl, date, basis):
    repo = AgentRepository(path=tmp_path / "discovery.sqlite3")
    legacy = parse_html_listing(PRODUCT, source())[0].model_dump(mode="json")
    legacy.pop("publication_basis")
    legacy["published_at"] = "2026-12-01"
    repo.persist_discovery([legacy], "mixed")

    updated = parse_html_listing(recrawl, source())[0]
    assert updated.id == legacy["id"]
    repo.persist_discovery([updated.model_dump(mode="json")], "mixed")

    assert [item["id"] for item in repo.list_discovery_candidates("goods")] == [legacy["id"]]
    stored = repo.load_discovery_candidate(legacy["id"])
    assert (stored["published_at"], stored["publication_basis"]) == (date, basis)
    with repo.connect() as connection:
        row = connection.execute(
            "SELECT event_start FROM agent_records WHERE record_id=?", ("discovery:" + updated.id,)
        ).fetchone()
    assert row["event_start"] == date


def test_verified_notice_survives_an_undated_tile_and_accepts_a_later_notice(tmp_path):
    repo = AgentRepository(path=tmp_path / "discovery.sqlite3")
    revised_title = HEADLINE + " 商品情報更新"
    revised_notice = NOTICE.replace("2026-11-26", "2026-11-27").replace(HEADLINE, revised_title)
    for html, expected_title, expected_date in (
        (NOTICE, HEADLINE, "2026-11-26"),
        (PRODUCT, HEADLINE, "2026-11-26"),
        (revised_notice, revised_title, "2026-11-27"),
        (PRODUCT, revised_title, "2026-11-27"),
    ):
        item = parse_html_listing(html, source())[0]
        repo.persist_discovery([item.model_dump(mode="json")], "mixed")
        stored = repo.load_discovery_candidate(item.id)
        assert (stored["title"], stored["published_at"], stored["publication_basis"]) == (
            expected_title, expected_date, "tamashii_topic_listing",
        )
        with repo.connect() as connection:
            row = connection.execute(
                "SELECT topic, event_start FROM agent_records WHERE record_id=?", ("discovery:" + item.id,)
            ).fetchone()
        assert (row["topic"], row["event_start"]) == (expected_title, expected_date)

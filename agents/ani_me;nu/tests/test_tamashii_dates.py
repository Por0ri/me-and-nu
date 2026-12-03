import pytest
from bs4 import BeautifulSoup

from ani_menu_agent.sources.tamashii_dates import tamashii_product_schedule


URL = "https://tamashiiweb.com/item/16148/"
START = '<time datetime="2026-12-01">2026年12月1日</time>'
END = '<time datetime="2026-12-25">2026年12月25日</time>'


def product(rows):
    return BeautifulSoup(
        f'<main><div class="productMainSummary"><dl class="productInfoList">{rows}</dl></div>'
        '<aside><dl class="productInfoList"><dt>発売月</dt><dd>'
        '<time datetime="2020-02">2020年2月</time></dd></dl></aside></main>', "html.parser",
    )


def test_reservation_and_release_on_mitsuri_product_detail():
    soup = product(f'<dt>予約期間</dt><dd>{START}～ </dd>'
                   '<dt> 発売月 </dt><dd><time datetime="2027-06">2027年6月</time>発売予定</dd>')
    assert tamashii_product_schedule(soup, URL) == {
        "reservation_start": "2026-12-01", "release_date": "2027-06",
    }
    assert tamashii_product_schedule(soup, "https://tamashiiweb.com/news/16148/") == {}
    assert tamashii_product_schedule(soup, "https://other.example/item/16148/") == {}


@pytest.mark.parametrize(("row", "expected"), [
    ("～" + END, {"reservation_end": "2026-12-25"}),
    (END + "まで", {"reservation_end": "2026-12-25"}),
    (START + "～" + END, {"reservation_start": "2026-12-01", "reservation_end": "2026-12-25"}),
    (END, {}), (END + "から" + START, {}),
])
def test_reservation_bounds_require_range_evidence(row, expected):
    assert tamashii_product_schedule(product(f"<dt>予約期間</dt><dd>{row}</dd>"), URL) == expected


def test_conflicting_release_months_and_unrelated_rows_are_omitted():
    soup = product('<dt>発売月</dt><dd><time datetime="2027-06">6月</time></dd>'
                   '<dt>発売月</dt><dd><time datetime="2027-07">7月</time></dd>'
                   f'<dt>予約開始日</dt><dt>商品更新日</dt><dd>{START}</dd>')
    assert tamashii_product_schedule(soup, URL) == {}

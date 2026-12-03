import pytest

from ani_menu_agent.agents.content_generation.renderer import _photo_cells
from ani_menu_agent.models import ImageAsset
from ani_menu_agent.period_cover import _goods_lineup


@pytest.mark.parametrize(
    ("captions", "template", "count"),
    [
        (
            ["アクリルカード（全１０種）", "키링 총 5종", "缶バッジ", "ポーチ"],
            "goods_lineup_2_stacked",
            2,
        ),
        (["머그", "스푼", "그릇", "파우치 (총 5종)"], "goods_lineup_4", 4),
        (["그릇", "도시락", "ジッパーバッグ（3枚セット）"], "goods_lineup_3", 3),
        (["키링 총 2종", "アクリルスタンド（全2種）"], "goods_lineup_2", 2),
    ],
)
def test_multi_variant_product_sheets_remain_legible(captions, template, count):
    images = [
        ImageAsset(
            id=str(i),
            url=f"https://example.com/{i}.jpg",
            source_url="https://example.com/lottery",
            width=1754,
            height=1240,
            source_caption=caption,
        )
        for i, caption in enumerate(captions)
    ]
    design, extras = _goods_lineup(images[0], images[1:])
    assert design == template and extras == images[1:count]
    if design == "goods_lineup_2_stacked":
        top, bottom = _photo_cells(design, 2, 1240, 1000)
        assert top[0] == bottom[0] == 0 and top[2] == bottom[2] == 1240
        assert bottom[1] > top[3]

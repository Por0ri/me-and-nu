"""Select photographs for a period-news cover after the inside cards have their art."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

from ani_menu_agent.models import CardSpec, ContentPackage, ImageAsset
from ani_menu_agent.period_story_panels import article_key, image_caption, story_cover_panels

# A product type is deliberately coarser than a SKU. A pouch in four colours or
# a figure photographed from four angles must never suggest four different goods.
_PRODUCT_TYPES = {
    "mug": r"머그|マグカップ|マグ(?:グラス)?|\bmugs?\b",
    "pouch": r"파우치|ポーチ|\bpouch(?:es)?\b",
    "keyring": r"키링|키홀더|キーホルダー|キーリング|\bkey[ -]?(?:chains?|rings?)\b",
    "stand": r"아크릴\s*스탠드|アクリルスタンド|アクスタ|\bacrylic stands?\b",
    "badge": r"배지|뱃지|缶バッジ|缶バッチ|\bbadges?\b",
    "figure": r"피규어|フィギュア|\bfigur(?:es?|ines?)\b",
    "plush": r"봉제\s*인형|ぬいぐるみ|\bplush(?:ies|es)?\b",
    "coaster": r"코스터|コースター|\bcoasters?\b",
    "poster": r"포스터|ポスター|\bposters?\b",
    "shirt": r"티셔츠|[tＴ]シャツ|\bt[ -]?shirts?\b",
    "zipbag": r"지퍼\s*백|ジッ(?:プ|パー)バッ[グク]|\bzip(?:per)?[ -]?bags?\b",
    "bowl": r"그릇|보울|ボウル|お椀|\bbowls?\b|(?<![가-힣])볼(?=$|[\s,·:()/]|[을과이에은])",
    "spoon": r"스푼|숟가락|スプーン|\bspoons?\b",
    "towel": r"타[월올]|수건|タオル|\btowels?\b",
    "clearfile": r"클리어\s*파일|クリアファイル|\bclear files?\b",
    "canvas_board": r"캔버스\s*보드|キャンバスボード|\bcanvas boards?\b",
    "acrylic_card": r"아크릴\s*카드|アクリルカード|\bacrylic cards?\b",
}
_PRODUCT_PATTERNS = {key: re.compile(pattern, re.I) for key, pattern in _PRODUCT_TYPES.items()}
_PRODUCT_SHEET = re.compile(
    r"一覧|ライン(?:ナッ?|アッ)プ|価格表|注意事項|이용\s*안내|가격표|일정표|제품\s*목록|price list",
    re.I,
)
_VARIANT_COUNT = re.compile(r"(?:全\s*(\d+)\s*種|총\s*(\d+)\s*종)")


def _product_types(text: str) -> set[str]:
    text = unicodedata.normalize("NFKC", text)
    return {kind for kind, pattern in _PRODUCT_PATTERNS.items() if pattern.search(text)}


def _variant_count(image: ImageAsset) -> int:
    caption = unicodedata.normalize("NFKC", image.source_caption)
    return max((int(jp or ko) for jp, ko in _VARIANT_COUNT.findall(caption)), default=0)


def _goods_lineup(cover: ImageAsset, extras: list[ImageAsset]) -> tuple[str, list[ImageAsset]]:
    panels = [cover, *extras]
    sheets = [image for image in panels if _variant_count(image) >= 3]
    if len(panels) >= 3 and len(sheets) * 2 >= len(panels):
        extras = extras[:1]
    if len(extras) == 1 and all(
        _variant_count(image) >= 3 and image.width > image.height for image in (cover, extras[0])
    ):
        return "goods_lineup_2_stacked", extras
    return f"goods_lineup_{len(extras) + 1}", extras


def composite_photo_sources(card: CardSpec, images: list[ImageAsset]) -> list[dict]:
    """Preserve cell order and the URL and credit for each original in a published montage."""
    if not card.layout.supplemental_image_ids:
        return []
    by_id = {image.id: image for image in images}
    return [
        {
            "image_id": image.id,
            "source_image_url": str(image.url) if image.url else None,
            "source_page_url": str(image.source_url),
            "image_credit": image.attribution_text,
            "image_rights_status": image.rights_status.value,
        }
        for image_id in card.source_image_ids
        if (image := by_id.get(image_id))
    ]


def goods_photo_types(package: ContentPackage) -> dict[str, str]:
    """Accept individual photo captions and corroborate legacy descriptions in the article."""
    pages = {}
    for source in package.sources:
        if source.role not in {"primary", "editorial"}:
            continue
        evidence = [source.title]
        for fact in package.facts:
            if source.id in fact.source_ids:
                evidence.append(str(fact.details.get("source_quote") or ""))
                if fact.verified:
                    evidence.append(fact.statement)
        pages[article_key(source.url)] = _product_types(" ".join(evidence))
    matches = {}
    for image in package.images:
        mentioned = pages.get(article_key(image.source_url))
        if mentioned is None:
            continue
        if image.asset_kind not in {"goods_product", "unknown"}:
            # A page-wide collaboration label can tag all its product photos as event visuals.
            if not image.source_caption or image.asset_kind not in {
                "event_visual",
                "editorial_photo",
            }:
                continue
        caption = image_caption(package, image)
        if _PRODUCT_SHEET.search(caption):
            continue
        kinds = _product_types(caption)
        if len(kinds) == 1 and (image.source_caption or kinds <= mentioned):
            matches[image.id] = kinds.pop()
    return matches


def plan_period_cover(
    package: ContentPackage,
    *,
    usable_photo: Callable[[ImageAsset], bool] | None = None,
) -> tuple[str, list[ImageAsset]] | None:
    from ani_menu_agent.image_selection import cover_usable_editorial_images, image_visual_keys

    if package.content_type not in {"goods", "news", "event"} or len(package.cards) < 2:
        return None
    cards = sorted(package.cards, key=lambda card: card.page)
    if cards[0].page != 1 or cards[0].role != "cover":
        return None
    if cards[0].layout.text_overlay_box.y < 0.45:
        # Older, top-captioned cards do not leave a safe upper photo area.
        return None
    images = {image.id: image for image in package.images}
    reserved = set()
    for card in cards:
        assigned = images.get(card.image_id)
        if not assigned:
            return None
        reserved.update(image_visual_keys(assigned))
        reserved.add(assigned.derived_from_image_id or assigned.id)
    cover = images[cards[0].image_id]
    eligible = cover_usable_editorial_images(package.images, package.sources, package)
    if cover.id not in {image.id for image in eligible}:
        return None
    candidates = [
        image
        for image in eligible
        if article_key(image.source_url) == article_key(cover.source_url)
        and not reserved.intersection(image_visual_keys(image))
        and (image.derived_from_image_id or image.id) not in reserved
    ]
    if package.content_type == "news":
        # A syndicated still can have the same pixels under a different URL.
        # Try each qualifying still until the renderer has a distinct original.
        return story_cover_panels(package, cover, candidates, usable_news_still=usable_photo)
    if package.content_type == "event":
        story = story_cover_panels(package, cover, candidates)
        if story and usable_photo and not all(usable_photo(image) for image in story[1]):
            return None
        return story
    if cover.asset_kind == "goods_product" and cover.depicted_entities:
        from ani_menu_agent.image_selection import verified_goods_model_names
        from ani_menu_agent.sources.period_images import verified_goods_product_url

        if str(cover.source_url) == verified_goods_product_url(package):
            model_names = verified_goods_model_names(package)

            def depicted_models(image: ImageAsset) -> set[str]:
                return model_names.intersection(
                    unicodedata.normalize("NFKC", name).strip().casefold()
                    for name in image.depicted_entities
                )

            main_models = depicted_models(cover)
            if len(main_models) == 1:
                for image in candidates:
                    if image.asset_kind != "goods_product":
                        continue
                    other = depicted_models(image)
                    if len(other) == 1 and main_models.isdisjoint(other):
                        if usable_photo is None or usable_photo(image):
                            return _goods_lineup(cover, [image])
    photo_types = goods_photo_types(package)
    if cover.id not in photo_types:
        return None
    used_types = {photo_types[cover.id]}
    extra = []
    for image in candidates:
        kind = photo_types.get(image.id)
        if kind and kind not in used_types and (usable_photo is None or usable_photo(image)):
            extra.append(image)
            used_types.add(kind)
            if len(extra) == 3:
                break
    return _goods_lineup(cover, extra) if extra else None

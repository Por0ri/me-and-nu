"""Reader-facing labels and copy checks for artwork used to illustrate goods news."""

import re

from ani_menu_agent.image_selection import (
    event_image_explanation, event_image_label, image_belongs_to_package_sources,
    assign_distinct_images,
    distinct_editorial_images,
    goods_reference_image_label,
    is_official_goods_collaboration,
)
from ani_menu_agent.period_story_panels import episode_representative_rank, is_episode_article_still, is_episode_or_preview_news
from ani_menu_agent.models import CardSpec, ContentPackage, CopyCard, ImageAsset, QualityIssue
from ani_menu_agent.review_rules import make_issue
from ani_menu_agent.sources import period_images


def goods_reference_labels(package: ContentPackage) -> dict[int, str]:
    if package.content_type != "goods":
        return {}
    images = {image.id: image for image in package.images}
    labels = {}
    for card in package.cards:
        image = images.get(card.image_id)
        if image and (label := goods_reference_image_label(image, package)):
            labels[card.page] = label
    return labels


def set_goods_image_labels(package: ContentPackage) -> None:
    labels = goods_reference_labels(package)
    for card in package.cards:
        card.image_label = labels.get(card.page, "")


_WORK_ART_LABEL = "작품 이미지"
_WORK_ART_EXPLANATION = "같은 작품의 참고 이미지"


def set_episode_image_labels(
    package: ContentPackage, cards: list[CardSpec], images: dict[str, ImageAsset],
) -> None:
    """The app draws the eyebrow in HTML; leave the artwork and cover copy intact."""
    episode_news = is_episode_or_preview_news(package)
    for card in cards:
        if (not episode_news or card.page == 1) and card.image_label != _WORK_ART_LABEL:
            continue
        image = images.get(card.image_id)
        reference = (
            episode_news and card.page > 1 and image is not None
            and not is_episode_article_still(package, image)
            and episode_representative_rank(package, image) > 0
            and image_belongs_to_package_sources(image, package.sources, package)
        )
        # Cards can pass through layout and publication several times, and a
        # replacement still can inherit the previous copy's composed eyebrow.
        eyebrow = card.eyebrow.removesuffix(" · " + _WORK_ART_LABEL)
        if eyebrow == _WORK_ART_LABEL:
            eyebrow = ""
        card.image_label = _WORK_ART_LABEL if reference else ""
        card.eyebrow = " · ".join(filter(None, [eyebrow, card.image_label]))
        if reference:
            card.image_explanation = _WORK_ART_EXPLANATION
        elif card.image_explanation == _WORK_ART_EXPLANATION:
            card.image_explanation = ""


def set_card_image_labels(package: ContentPackage) -> None:
    if package.content_type == "news":
        set_episode_image_labels(package, package.cards, {image.id: image for image in package.images})
        return
    if package.content_type != "event":
        set_goods_image_labels(package)
        return
    images = {image.id: image for image in package.images}
    for card in package.cards:
        image = images.get(card.image_id)
        card.image_label = event_image_label(image, package) if image else ""
        if card.image_label:
            card.image_explanation = event_image_explanation(card.image_label)


def is_generic_goods_art(image: ImageAsset, package: ContentPackage) -> bool:
    if image.asset_kind in {"catalog_poster", "catalog_cover", "scene_still", "manga_panel"}:
        return True
    if image.asset_kind == "official_key_visual":
        return not is_official_goods_collaboration(image, package)
    if image.asset_kind == "character_art":
        return goods_reference_image_label(image, package) != "작품 일러스트"
    return False


def goods_visual_issues(package: ContentPackage) -> list[QualityIssue]:
    """A goods deck needs at least one visual specific to its story, including cover panels."""
    if package.content_type != "goods" or not package.cards:
        return []
    images = {image.id: image for image in package.images}
    shown_on = {key: card.page for card in package.cards for key in card.source_image_ids}
    generic = {image.id for image in package.images if is_generic_goods_art(image, package)}
    # Check each assigned asset separately so a rejected secondary panel cannot
    # hide behind a valid primary photo (or be mistaken for a duplicate rendition).
    usable_shown = {
        key for key in shown_on if key in images
        and distinct_editorial_images([images[key]], package.sources, package)
    }
    unavailable = next((key for key in shown_on if key not in usable_shown), None)
    if unavailable is None and usable_shown - generic:
        return []

    # Preview the same constrained assignment used by visual repair. A file in
    # the pool may be ineligible due to rights, resolution or cover reuse.
    if images.keys() - generic:
        copies = [CopyCard.model_validate(card.model_dump(exclude={"layout"})) for card in package.cards]
        repaired = assign_distinct_images(copies, package)
        if all(card.image_id in images for card in repaired):
            replacement = next((card for card in repaired if card.image_id not in generic), None)
            if replacement:
                if unavailable is not None:
                    return [make_issue(
                        code="IMAGE_SOURCE_PAGE_MISMATCH", page=shown_on[unavailable],
                        message="사용 조건이나 출처 검사를 통과하지 못한 사진이 배정됐습니다. 사용 가능한 사진으로 카드를 다시 구성하세요.",
                    )]
                return [make_issue(
                    code="IMAGE_FACT_MISMATCH", page=replacement.page,
                    message="작품 대표 이미지만 배정됐습니다. 확보된 상품 사진이나 해당 상품의 캐릭터 일러스트로 교체하세요.",
                )]
    if unavailable is not None and usable_shown - generic:
        return [make_issue(
            code="SOURCE_IMAGE_MISSING", page=shown_on[unavailable],
            message="사용할 수 없는 카드 사진을 대체할 이미지가 부족합니다. 상품과 관련된 사용 가능한 자료를 보완하세요.",
        )]
    return [make_issue(
        code="GOODS_SUBJECT_IMAGE_MISSING",
        message="사용 가능한 상품·협업 사진이나 상품의 캐릭터가 확인되는 일러스트가 없습니다. 해당 자료를 보완하세요.",
    )]


def illustrated_product_url(package: ContentPackage) -> str | None:
    return (
        period_images.verified_goods_product_url(package)
        if goods_reference_labels(package)
        else None
    )


def reader_detail_body(package: ContentPackage, *, markdown: bool) -> str:
    url = illustrated_product_url(package)
    if url and package.detail_body.strip() and url not in package.detail_body:
        label = "더 궁금하면 제조사 상품 페이지를 봐!"
        link = f"[{label}]({url})" if markdown else f"{label}\n{url}"
        return f"{package.detail_body.rstrip()}\n\n{link}"
    return package.detail_body


# Only explicit claims about what the displayed picture shows. An article may still
# describe a genuine product feature or tell the reader where product photos are.
_PRESENTED_AS_PRODUCT = re.compile(
    r"(?:이|지금\s*보이는|위|아래|표지의?)\s*(?:사진|이미지|일러스트|그림|포스터)(?:이|가|은|는|야|에\s*보이는\s*건)"
    r"\s*(?:바로\s*)?(?:실물(?:\s*(?:컷|사진))?|(?:실제\s*)?(?:제품|피규어)\s*(?:컷|사진|실물))"
    r"(?:이야|이래|야|이다|이에요|입니다|!)"
    r"|(?:이|사진\s*속|그림\s*속|일러스트\s*속)\s*(?:포즈|의상|복장)(?:가|이|를|을)?\s*그대로"
    r"\s*(?:피규어|제품|굿즈)(?:로|에)\s*(?:나왔|옮겨|재현|구현)"
)


def goods_illustration_copy_issues(package: ContentPackage) -> list[QualityIssue]:
    pages = goods_reference_labels(package)
    if not pages:
        return []
    sections = [
        (card.page, " ".join([card.eyebrow, card.plain_title, *card.body_sentences]))
        for card in package.cards
        if card.page in pages
    ]
    if len(pages) == len(package.cards):
        sections.append((None, package.detail_body))
    return [
        make_issue(
            code="COPY_UNGROUNDED" if page else "DETAIL_BODY_FACTUAL_SUPPORT",
            page=page,
            message=(
                "작품 이미지를 제품 실물로 소개한 문구를 고쳐 주세요. "
                "제품 특징은 상품 원문으로 설명하세요."
            ),
        )
        for page, text in sections
        if _PRESENTED_AS_PRODUCT.search(text)
    ]

"""Distinct, production-usable source image selection for carousel cards."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from ani_menu_agent.models import ContentPackage, CopyCard, ImageAsset, SourceEvidence
from ani_menu_agent.period_story_panels import (
    episode_art_options,
    is_episode_or_preview_news,
    mismatched_episode_art,
    news_cover_priority,
    season_numbers,
)
from ani_menu_agent.policy import POLICY
from ani_menu_agent.sources import anime_schedule
from ani_menu_agent.sources.period_images import is_placeholder_image_url, eligible_product_image, restricted_product_article, verified_goods_product_url
from ani_menu_agent.work_aliases import named_subject_contexts, work_character_alias_groups

# Modest sources may still be usable in the existing low-res spotlight layout.
# Keep a separate cover floor so the broader detail-page pool cannot weaken covers.
MIN_SOURCE_EDGE = 160
MIN_SOURCE_PIXELS = 40_000
MIN_COVER_SOURCE_EDGE = 320
MIN_ALPHA_COVERAGE = 0.10
MIN_EDITORIAL_ASPECT_RATIO = 0.42
MAX_EDITORIAL_ASPECT_RATIO = 3.2
_CONTEXT_SPECIFIC_IMAGE_DESCRIPTION_RE = re.compile(
    r"\b(?:goods?|merch(?:andise)?|product|figure|plush|popup|pop-up|event|"
    r"campaign|collab(?:oration)?|bonus|benefit|exhibition|expo|festival|festa|fair|"
    r"anniversary|ticket|screening|convention|premiere|stage event|live event)\b|"
    r"\u7279\u5178|\u30b0\u30c3\u30ba|\u5546\u54c1|\u8cfc\u5165|"
    r"\u8ca9\u58f2|\u30dd\u30c3\u30d7\u30a2\u30c3\u30d7|"
    r"\u30b3\u30e9\u30dc|\u30a4\u30d9\u30f3\u30c8|"
    r"\u5c55\u793a|\u5c55\u89a7\u4f1a|\u535a\u89a7\u4f1a|\u7279\u5225\u5c55|"
    r"\u4e0a\u6620\u4f1a|\u4e0a\u6620|\u821e\u53f0\u6328\u62f6|"
    r"\u958b\u50ac|\u50ac\u4e8b|\u50ac\u5834|\u51fa\u5c55|\u30d5\u30a7\u30a2|\u30d5\u30a7\u30b9\u30bf|\u30e9\u30a4\u30d6|"
    r"\u4e88\u7d04|\u914d\u5e03|\u30e1\u30cb\u30e5\u30fc|"
    r"\u30b0\u30c3\u30ba|\u30ad\u30fc\u30db\u30eb\u30c0\u30fc|"
    r"\u30b3\u30fc\u30b9\u30bf\u30fc|\u30ad\u30c3\u30c1\u30f3\u30ab\u30fc|"
    r"\u30ef\u30fc\u30c9\u30e9\u30ea\u30fc|\u30b9\u30bf\u30f3\u30d7\u30e9\u30ea\u30fc|"
    r"\u76e3\u7763\u30b3\u30e1\u30f3\u30c8|\u5468\u5e74|\u8a18\u5ff5|\u30d5\u30a7\u30b9|\u30c1\u30fc\u30ba|"
    r"\u30dd\u30c6\u30c8|\u30e9\u30fc\u30e1\u30f3|\u9ebb\u5a46\u8c46\u8150|"
    r"\u30b7\u30c1\u30e5\u30fc|\u30c1\u30e5\u30ed\u30b9|\u3064\u304f\u308d\u3046",
    re.IGNORECASE,
)
_VENUE_PROJECT_RE = re.compile(
    r"\b(?:theme|amusement)[\s_-]*parks?\b|\b(?:flagship|pop[\s_-]*up)[\s_-]*(?:store|shop)\b|"
    r"テーマ[・\s]*パーク|遊園地|アトラクション|常設店|旗艦店|"
    r"테마\s*파크|놀이\s*공원|어트랙션|플래그십\s*(?:스토어|매장)|"
    r"(?:store|shop|店舗|ストア|ショップ|매장|스토어).{0,55}"
    r"(?:grand opening|opens?\b|オープン|開店|개점|오픈)", re.I,
)


def _normalized_source_url(url: str) -> str:
    """Collapse known renditions without erasing API parameters that identify files."""
    parts = urlsplit(url)
    path = re.sub(r"-\d{2,4}x\d{2,4}(?=\.[^.]+$)", "", parts.path)
    path = re.sub(r"-(?:l|large|full)(?=\.[^.]+$)", "", path, flags=re.IGNORECASE)
    path = re.sub(r"/w\d+/?$", "", path, flags=re.IGNORECASE)
    path = re.sub(r"_(?:on|off)(?=\.[^.]+$)", "", path, flags=re.IGNORECASE)
    rendition_params = {
        "auto",
        "fit",
        "format",
        "h",
        "height",
        "q",
        "quality",
        "w",
        "width",
    }
    tracking_params = {"fbclid", "gclid", "ref", "source"}
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in rendition_params | tracking_params
            and not key.lower().startswith("utm_")
        )
    )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def _source_page_key(url: str) -> tuple[str, str, str]:
    """Canonical identity of the page that actually hosted an image."""
    parts = urlsplit(url)
    path = re.sub(r"/+", "/", parts.path).rstrip("/") or "/"
    # Official sites sometimes serve the same article under a locale-prefixed
    # route (e.g. /news/123 and /de/news/123). Keep the article slug strict while
    # normalizing only this known localization layer.
    path = re.sub(r"^/(?:en|ja|de|fr|es|it|ko|zh)/(?=news/)", "/", path, flags=re.I)
    query = urlencode(sorted(
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"gclid", "fbclid"}
    ))
    return parts.netloc.lower(), path, query


_EVENT_KEY_ART = re.compile(
    r"key[\s_-]*visual|main[\s_-]*(?:visual|poster)|(?:^|[\W_])kv(?:[\W_]|$)|"
    r"메인\s*(?:비주얼|포스터)|키\s*비[주쥬]얼|행사\s*포스터|キービジュアル|メインビジュアル", re.I
)
_EVENT_INFO_BOARD = re.compile(
    r"timetable|time[\s_-]*table|schedule|calendar|access[\s_-]*map|price[\s_-]*list|"
    r"menu[\s_-]*(?:board|list)|screenshot|시간표|일정표|이용\s*안내|입장\s*안내|메뉴판|가격표|약도|"
    r"タイムテーブル|スケジュール表|アクセスマップ|会場マップ|利用案内|料金表|メニュー表", re.I
)


def _is_event_article_image(image: ImageAsset, package: ContentPackage) -> bool:
    # Query parameters can identify entirely different announcements on one path.
    return any(source.role in {"primary", "editorial"} and source.url == image.source_url
               for source in package.sources)


def _event_cover_rank(image: ImageAsset, package: ContentPackage) -> int:
    from ani_menu_agent.period_story_panels import image_caption

    asset_url = urlsplit(str(image.url or ""))
    asset_text = f"{image_caption(package, image)} {unquote(asset_url.path.rsplit('/', 1)[-1])}"
    if ((asset_url.hostname == "recal.kr" and asset_url.path.startswith("/api/og/"))
            or _EVENT_INFO_BOARD.search(asset_text)):
        return -1
    article = _is_event_article_image(image, package)
    if article and _EVENT_KEY_ART.search(asset_text):
        return 4
    if image.asset_kind in {"catalog_poster", "official_key_visual"}:
        return 3
    if image.asset_kind in {"catalog_cover", "character_art", "scene_still"}:
        return 2
    return int(article)


def is_event_key_visual(image: ImageAsset, package: ContentPackage) -> bool:
    return package.content_type == "event" and _event_cover_rank(image, package) == 4


def event_image_label(image: ImageAsset, package: ContentPackage) -> str:
    """Describe the assigned asset's provenance without guessing what a photo depicts."""
    if package.content_type != "event":
        return ""
    if _is_event_article_image(image, package):
        return "행사 키비주얼" if is_event_key_visual(image, package) else "행사 원문 이미지"
    return {
        "catalog_poster": "작품 포스터", "official_key_visual": "작품 일러스트",
        "catalog_cover": "작품 일러스트", "character_art": "작품 일러스트", "scene_still": "작품 장면",
    }.get(image.asset_kind, "작품 참고 이미지")


def event_image_explanation(label: str) -> str:
    if label.startswith("작품"):
        return "행사 현장 사진이나 행사 전용 이미지 대신 같은 작품의 참고 이미지를 실었어."
    return label


def mismatched_schedule_art(image: ImageAsset, sources: list[SourceEvidence]) -> bool:
    slug = anime_schedule.profile_slug(str(image.source_url))
    asset_url = str(image.url or "")
    if not slug or urlsplit(asset_url).hostname != "img.animeschedule.net":
        return False
    # Old captures assigned the work ID to every image on the profile page.
    if not anime_schedule.is_profile_poster(asset_url, slug):
        return True
    profile_slugs = {
        value for source in sources if (value := anime_schedule.profile_slug(str(source.url)))
    }
    return bool(profile_slugs and slug not in profile_slugs)


def _excluded_goods_image(image: ImageAsset, package: ContentPackage) -> bool:
    return any(
        str(image.url) in (row.get("image_urls") or [])
        or (
            row.get("reason") != "manufacturer_photo_restricted"
            and _source_page_key(str(image.source_url)) == _source_page_key(str(row["page_url"]))
        )
        for fact in package.facts
        for row in (fact.details.get("image_exclusions") or [])
        if isinstance(row, dict) and row.get("page_url")
    )


def _official_goods_art_source(image: ImageAsset, package: ContentPackage) -> SourceEvidence | None:
    source = image.provenance_source
    if (
        package.content_type != "goods"
        or not image.official
        or not source
        or not source.is_official
        or source.role != "primary"
        or not package.menu_work_ids
        or not image.menu_work_ids
        or not set(image.menu_work_ids).issubset(package.menu_work_ids)
        or source.url != image.source_url
        or not image.public_official_source_matches([source])
    ):
        return None
    if _excluded_goods_image(image, package):
        return None
    return source


_PRODUCT_NOUN = (
    r"(?:フィギュア|ぬいぐるみ|アクリルスタンド|キーホルダー|グッズ|"
    r"피규어|인형|아크릴\s*스탠드|키링|굿즈|\b(?:figures?|figurines?|plush(?:ies)?|keychains?|merch)\b)"
)
_PRODUCT_AFTER_NAME = re.compile(
    r"""^[\s'"’”」』】)]*(?:(?:の|が|を|의|가|이|'s|’s)\s*)?"""
    r"(?:(?:新作|限定|新|신작|한정|new|limited|scale|完成品|1/\d+\s*(?:スケール|scale)?)\s*)*"
    + _PRODUCT_NOUN,
    re.I,
)
_PRODUCT_BEFORE_NAME = re.compile(_PRODUCT_NOUN + r"""(?:\s+of\s+|\s*['"“‘「『【(]\s*)$""", re.I)
_GOODS_IN_HEADLINE = re.compile(_PRODUCT_NOUN + r"|オンラインくじ|ROBOT魂", re.I)


def verified_goods_model_names(package: ContentPackage) -> set[str]:
    """Model labels observed on the matched maker page and its source article."""
    product_url = verified_goods_product_url(package)
    if not product_url:
        return set()
    source_ids = {s.id for s in package.sources if s.role in {"primary", "editorial"}}
    models = set()
    for fact in package.facts:
        if (str(fact.details.get("verified_product_url")) != product_url
                or source_ids.isdisjoint(fact.source_ids)):
            continue
        values = fact.details.get("goods_model_names")
        if isinstance(values, list):
            models.update(unicodedata.normalize("NFKC", value).strip().casefold()
                          for value in values if isinstance(value, str) and value.strip())
    return models


def goods_model_character_groups(package: ContentPackage) -> list[set[str]]:
    """Resolve each confirmed product variant separately against this work's cast."""
    if package.content_type != "goods" or len(package.menu_work_ids) != 1:
        return []
    models = verified_goods_model_names(package)
    if not models:
        return []
    groups = work_character_alias_groups(package.menu_work_ids[0])
    matched = []
    for model in sorted(models):
        candidates = [group for group in groups if any(
            unicodedata.normalize("NFKC", alias).strip().casefold() == model for alias in group
        )]
        if len(candidates) == 1 and candidates[0] not in matched:
            matched.append(candidates[0])
    return matched


def goods_subject_names_match(package: ContentPackage, names: set[str]) -> bool:
    """Use the matched product name or an original headline that names the character's product."""
    # The official character profile supplies its reviewed aliases.
    # Generated translations cannot establish which character the product depicts.
    # Prefer the matched product sheet over a headline that may mention other characters.
    original_sources = [
        s
        for s in package.sources
        if s.role in {"primary", "editorial"} and s.link_relationship_type != "character"
    ]
    source_ids = {s.id for s in original_sources}
    model_groups = goods_model_character_groups(package)
    if model_groups:
        return any(not group.isdisjoint(names) for group in model_groups)
    products = {
        subject.strip()
        for fact in package.facts
        if source_ids.intersection(fact.source_ids)
        if isinstance(subject := fact.details.get("goods_subject"), str) and subject.strip()
    }
    if products:
        return len(products) == 1 and bool(named_subject_contexts(next(iter(products)), names))
    if not original_sources:
        return False
    # A second character in "Roxy figure – display it with Sylphy" is not the product.
    headline = original_sources[0].title
    for before, after in named_subject_contexts(headline, names):
        if re.search(r"(?:[&×＆]|と|와|과)\s*$", before):
            continue
        if _PRODUCT_BEFORE_NAME.search(before) or _PRODUCT_AFTER_NAME.match(after):
            return True
        # Some goods headlines name the subject first, then describe the
        # birthday lottery or the mecha's pose before naming the merchandise.
        if (not before.strip() or before.rstrip().endswith(("」", "』", ":", "："))) and (
            re.match(r"(?:の(?:お)?誕生日|のバースデー|(?:의)?\s*생일)", after)
            or after.startswith("が") and "ROBOT魂" in headline
        ) and _GOODS_IN_HEADLINE.search(headline):
            return True
    return False


def _exact_kitsu_goods_art(image: ImageAsset, package: ContentPackage) -> bool:
    """Require the work-specific Kitsu record and its own image provenance."""
    source = image.provenance_source
    if (
        package.content_type != "goods"
        or len(set(package.menu_work_ids)) != 1
        or set(image.menu_work_ids) != set(package.menu_work_ids)
        or not source
        or source.id != "kitsu_anime_catalog"
        or source.role != "reference"
        or source.url != image.source_url
        or not image.public_editorial_source_matches([source])
        or _excluded_goods_image(image, package)
    ):
        return False
    endpoint = urlsplit(str(source.url))
    endpoint_path = r"/api/edge/anime/([0-9]+)"
    if image.asset_kind == "character_art":
        endpoint_path += "/characters"
    record = re.fullmatch(endpoint_path, endpoint.path.rstrip("/"))
    if endpoint.scheme != "https" or endpoint.hostname not in {"kitsu.io", "kitsu.app"} or not record:
        return False
    # Older stored data can contain a CDN URL for a different anime. Kitsu
    # embeds the anime record number in its original poster and cover URLs.
    asset_record = re.search(r"/anime/(?:poster|cover)_images/([0-9]+)/", urlsplit(str(image.url)).path)
    return not asset_record or asset_record[1] == record[1]


def is_goods_character_illustration(image: ImageAsset, package: ContentPackage) -> bool:
    """Match the product's named subject to art on the exact work's character record."""
    if (
        image.asset_kind != "character_art"
        or not image.depicted_entities
        or len(set(package.menu_work_ids)) != 1
    ):
        return False
    source = _official_goods_art_source(image, package)
    official_character = bool(
        source
        and source.target_work_match
        and source.link_relationship_type == "character"
    )
    return (official_character or _exact_kitsu_goods_art(image, package)) and goods_subject_names_match(
        package, set(image.depicted_entities)
    )


def goods_reference_image_label(image: ImageAsset, package: ContentPackage) -> str:
    """Label artwork that illustrates the work independently of the product photo."""
    if package.content_type != "goods":
        return ""
    if is_goods_character_illustration(image, package):
        return "작품 일러스트"
    if image.asset_kind not in {"catalog_poster", "catalog_cover", "official_key_visual"}:
        return ""
    if image.asset_kind in {"catalog_poster", "catalog_cover"} and _exact_kitsu_goods_art(image, package):
        return "작품 포스터"
    source = _official_goods_art_source(image, package)
    if (
        source and source.target_work_match and source.link_relationship_type == "official_site"
        and len(set(package.menu_work_ids)) == 1
        and not _CONTEXT_SPECIFIC_IMAGE_DESCRIPTION_RE.search(
            " ".join((source.title, image.source_description, unquote(urlsplit(str(source.url)).path)))
        )
    ):
        return "작품 포스터"
    return ""


def is_official_goods_collaboration(image: ImageAsset, package: ContentPackage) -> bool:
    if image.asset_kind not in {"official_key_visual", "event_visual"}:
        return False
    source = _official_goods_art_source(image, package)
    return bool(
        source
        and source.target_work_match
        and source.link_relationship_type == "product"
        and any(
            s.url in (source.linked_from_url, source.discovery_url)
            for s in package.sources
            if s.role in {"primary", "editorial"}
        )
    )


def image_belongs_to_package_sources(
    image: ImageAsset,
    sources: list[SourceEvidence],
    package: ContentPackage | None = None,
    *,
    card_role: str | None = None,
) -> bool:
    """Accept source-page images or provenance-checked official art for the same work."""
    if mismatched_schedule_art(image, sources):
        return False
    image_page = _source_page_key(str(image.source_url))
    same_source_page = any(_source_page_key(str(source.url)) == image_page for source in sources)
    if (
        package is not None
        and image.menu_work_ids
        and not set(image.menu_work_ids).intersection(package.menu_work_ids)
    ):
        # Page co-location is not evidence that an explicitly different-work
        # asset belongs to this package (e.g. a multi-franchise article page).
        return False
    if package is not None and package.content_type == "goods":
        article_pages = {
            _source_page_key(str(s.url)) for s in sources
            if s.role in {"primary", "editorial"} and s.link_relationship_type not in {"character", "official_site"}
        }
        same_source_page = image_page in article_pages
        article_url = restricted_product_article(package)
        excluded = _excluded_goods_image(image, package)
        if article_url and eligible_product_image(
            image, package, article_url,
            allow_public_official=POLICY.allow_public_official_image_risk and not excluded,
        ):
            return True
        if excluded:
            return False
        if (not article_url and not same_source_page and image.asset_kind == "goods_product"
                and any(
                    eligible_product_image(
                        image, package, str(s.url),
                        allow_public_official=POLICY.allow_public_official_image_risk,
                    )
                    for s in sources if s.role in {"primary", "editorial"}
                )):
            return True
        if goods_reference_image_label(image, package) or is_official_goods_collaboration(
            image, package
        ):
            return True
        if not same_source_page or article_url:
            return False
    provenance = image.provenance_source
    provenance_title = provenance.title if provenance else ""
    source_path = unquote(urlsplit(str(image.source_url)).path)
    image_context = " ".join((image.source_caption, image.source_description, provenance_title, source_path))
    catalog_art = provenance and provenance.id == "kitsu_anime_catalog" and provenance.role == "reference"
    if not same_source_page and (
        _CONTEXT_SPECIFIC_IMAGE_DESCRIPTION_RE.search(image_context)
        or (not catalog_art and _VENUE_PROJECT_RE.search(image_context))
    ):
        # A product/campaign visual from another official story is not generic
        # anime artwork, even if legacy metadata mislabeled it as a key visual.
        return False
    content_type = package.content_type if package is not None else None
    if (
        image.asset_kind == "goods_product"
        and content_type != "goods"
        and not same_source_page
    ):
        return False
    if (
        image.asset_kind == "event_visual"
        and content_type != "event"
        and not same_source_page
    ):
        return False
    if image.asset_kind == "fan_meme" and (
        package is None or package.content_kind.value != "humor"
    ):
        return False
    if same_source_page:
        return True
    # A source-page event/product image wins when available. If the article has
    # no usable visual, exact-work catalog art is still a valid fallback for
    # the cover and supporting cards. Context-specific assets from another
    # article were rejected above, so a different product/event cannot leak in.
    if (
        package is not None
        and provenance is not None
        and provenance.role == "reference"
        and image.asset_kind
        in {"catalog_poster", "catalog_cover", "character_art", "scene_still"}
        and set(image.menu_work_ids).intersection(package.menu_work_ids)
        and image.public_editorial_source_matches([provenance])
    ):
        return True
    if (
        package is None
        or provenance is None
        or not provenance.is_official
        or provenance.role != "primary"
        or not set(image.menu_work_ids).intersection(package.menu_work_ids)
        or image.asset_kind
        not in {
            "official_key_visual",
            "character_art",
            "scene_still",
            "manga_panel",
        }
    ):
        return False
    return image.public_official_source_matches([provenance])


def image_visual_key(image: ImageAsset) -> str:
    """Treat duplicate URLs/files as one visual, even when the scraper gave new IDs."""
    if image.url:
        return _normalized_source_url(str(image.url))
    return image.fingerprint or image.storage_key or image.id


def image_visual_keys(image: ImageAsset) -> set[str]:
    """Return URL and byte-identity keys so CDN aliases cannot bypass reuse checks."""
    keys = {image_visual_key(image)}
    if image.fingerprint:
        keys.add(f"sha256:{image.fingerprint.lower()}")
    if image.storage_key:
        keys.add(f"storage:{image.storage_key.lower()}")
    return keys


def is_editorially_composable(image: ImageAsset) -> bool:
    """Reject decorative labels and banner strips that collapse in a portrait card."""
    ratio = image.width / image.height if image.height else 0
    path = urlsplit(str(image.url or "")).path.lower()
    filename = path.rsplit("/", 1)[-1]
    return (
        MIN_EDITORIAL_ASPECT_RATIO <= ratio <= MAX_EDITORIAL_ASPECT_RATIO
        and not is_placeholder_image_url(str(image.url or ""))
        and "/deco/" not in path
        and not filename.startswith(("ttl_", "title_"))
        and not filename.startswith("shot-")
        and len(image.source_description.strip()) < 240
    )


def _fits_card_resolution(
    image: ImageAsset,
    card: CopyCard,
    *,
    maximum_upscale: float | None = None,
    package: ContentPackage | None = None,
) -> bool:
    """Reject small assets for large placements; blur cannot make an upscaled hero sharp."""
    if image.width < 1 or image.height < 1:
        return False
    from ani_menu_agent.layout_engine import build_cards

    layout_card = card.model_copy(update={"image_id": image.id, "visual_mode": "source_image"})
    episode_context = package if card.page > 1 and package and package.content_type == "news" else None
    layout = build_cards([layout_card], [image], package=episode_context)[0].layout
    target_width = (
        POLICY.logical_card_width * layout.image_box.width * POLICY.image_quality_target_dpr
    )
    target_height = (
        POLICY.logical_card_height * layout.image_box.height * POLICY.image_quality_target_dpr
    )
    upscale = min(target_width / image.width, target_height / image.height)
    allowed_upscale = maximum_upscale or (
        POLICY.max_low_res_spotlight_upscale
        if layout.template == "low_res_spotlight"
        else 2.5
        if card.role == "cover"
        else POLICY.max_image_upscale
    )
    return upscale <= allowed_upscale


def _image_context_mismatch(image: ImageAsset, package: ContentPackage) -> bool:
    """Reject explicitly season/movie-specific artwork that contradicts the story topic."""
    topic = package.topic.casefold()
    path = unquote(urlsplit(str(image.url)).path).casefold()
    if (package.content_type in {"news", "goods", "event"} and image.provenance_source
            and all(image.source_url != source.url for source in package.sources)):
        article_title = package.sources[0].title if package.sources else ""
        target = season_numbers(f"{topic} {article_title}")
        caption = f"{image.provenance_source.title} {image.source_description} {image.source_caption}"
        if len(target) == 1 and season_numbers(caption) - target:
            return True
    asset_season = re.search(r"(?:season|visual_season)[_-]?(\d+)", path)
    target_season = re.search(r"(?:season|시즌)\s*(\d+)|第\s*(\d+)\s*期", topic)
    target_number = (
        next((group for group in target_season.groups() if group), None)
        if target_season
        else None
    )
    has_movie_asset = bool(re.search(r"movie|film|劇場版", path))
    has_movie_topic = bool(re.search(r"movie|film|극장판|劇場版", topic))
    if target_number:
        if asset_season and asset_season.group(1) != target_number:
            return True
        return has_movie_asset and not has_movie_topic
    if has_movie_asset and not has_movie_topic:
        return True
    if has_movie_topic and asset_season:
        return True
    return False


def distinct_editorial_images(
    images: list[ImageAsset],
    sources: list[SourceEvidence],
    package: ContentPackage | None = None,
    *,
    card_role: str | None = None,
) -> list[ImageAsset]:
    """Return unique eligible public images that can support a readable card."""
    result: list[ImageAsset] = []
    seen: set[str] = set()
    # Crawl retries may leave both thumbnail and full-size renditions in storage.
    # Consider the largest rendition first so URL-level deduplication keeps the
    # usable source rather than discarding it after seeing a low-res duplicate.
    for image in sorted(images, key=lambda item: item.width * item.height, reverse=True):
        if (
            (
                card_role == "cover"
                and (
                    package
                    and bool(
                        image_visual_keys(image).intersection(package.prior_image_fingerprints)
                    )
                )
            )
            or image.vision_review_rejected
            or image.download_status not in {"downloaded", "available"}
            or image.width < 1
            or image.height < 1
            or max(image.width, image.height) < MIN_SOURCE_EDGE
            or image.width * image.height < MIN_SOURCE_PIXELS
            or not is_editorially_composable(image)
            or not image_belongs_to_package_sources(
                image, sources, package, card_role=card_role
            )
            or (package is not None and (
                _image_context_mismatch(image, package) or mismatched_episode_art(package, image)
            ))
            or (
                image.has_alpha
                and (image.alpha_coverage is None or image.alpha_coverage < MIN_ALPHA_COVERAGE)
            )
            or not image.eligible_for_editorial_use(
                [*sources, *([image.provenance_source] if image.provenance_source else [])],
                allow_risk_accepted=(
                    POLICY.allow_public_official_image_risk
                    or POLICY.allow_public_editorial_image_risk
                ),
            )
        ):
            continue
        keys = image_visual_keys(image)
        if seen.intersection(keys):
            continue
        seen.update(keys)
        result.append(image)
    return result


def cover_usable_editorial_images(
    images: list[ImageAsset],
    sources: list[SourceEvidence],
    package: ContentPackage | None = None,
) -> list[ImageAsset]:
    """Keep relevant cover art available so layout/upscaling can try to use it."""
    return [
        image
        for image in distinct_editorial_images(
            images, sources, package, card_role="cover"
        )
        if max(image.width, image.height) >= MIN_COVER_SOURCE_EDGE
        # A 3:1 Kitsu header can be just the work's wordmark. It may
        # illustrate an inside card but is too shallow for a period cover.
        and not (package is not None and package.content_type in {"news", "goods", "event"}
                 and image.asset_kind == "catalog_cover" and image.provenance_source
                 and image.provenance_source.id == "kitsu_anime_catalog"
                 and image.width >= 3 * image.height)
    ]


class InsufficientCardImages(ValueError):
    def __init__(self, page: int, minimum_cards: int):
        self.page = page
        super().__init__(
            f"{page}번 카드에 배정할 수 있는 고유 이미지가 없습니다. "
            f"표지를 포함해 최소 {minimum_cards}장에 맞는 작품 이미지를 보완하세요."
        )


def _slot(page: int, role: str) -> CopyCard:
    # Copy affects ranking but not eligibility. No placeholder is ever rendered.
    return CopyCard(page=page, role=role, title_lines=[""], image_id="")


def copy_image_pool(package: ContentPackage, *, limit: int) -> list[ImageAsset]:
    """Find a feasible deck with the same matching rules used after writing."""
    count = min(len(package.images), limit)
    slots = [
        _slot(page, "cover" if page == 1 else "ending" if page == count else "detail")
        for page in range(1, count + 1)
    ]
    assigned = assign_distinct_images(slots, package)
    images_by_id = {image.id: image for image in package.images}
    selected = [
        images_by_id[card.image_id] for card in assigned
        if card.image_reuse_mode != "missing_source_image"
    ]
    minimum = POLICY.minimum_cards_for(package.content_type)
    if not assigned or assigned[0].image_reuse_mode == "missing_source_image":
        raise InsufficientCardImages(1, minimum)
    if len(selected) < minimum:
        raise InsufficientCardImages(len(selected) + 1, minimum)
    return selected


def assign_distinct_images(
    cards: list[CopyCard],
    package: ContentPackage,
) -> list[CopyCard]:
    """Preflight every card, then assign distinct relevant images by constrained match.

    Cards with fewer eligible assets get first claim. An augmenting-path pass can
    move a flexible card to another asset when that preserves a unique assignment
    for a more constrained card. Visual fingerprints and normalized URLs share a
    single capacity, so alternate CDN renditions cannot be reused across cards.
    """
    if not cards:
        return []

    target_source_pages = {_source_page_key(str(source.url)) for source in package.sources}

    goods_priority: dict[str, int] = {}
    goods_labels: dict[str, str] = {}
    event_cover_priority = (
        {image.id: _event_cover_rank(image, package) for image in package.images}
        if package.content_type == "event" else {}
    )
    news_priority = (
        {image.id: news_cover_priority(package, image) for image in package.images}
        if package.content_type == "news" else {}
    )
    if package.content_type == "goods":
        from ani_menu_agent.period_cover import goods_photo_types

        identified_products = goods_photo_types(package)
        original_pages = {
            _source_page_key(str(source.url))
            for source in package.sources if source.role in {"editorial", "primary"}
        }
        for image in package.images:
            if image.id in identified_products:
                goods_priority[image.id] = 5
            elif image.asset_kind == "goods_product":
                goods_priority[image.id] = 4
            elif is_official_goods_collaboration(image, package):
                goods_priority[image.id] = 3
            elif label := goods_reference_image_label(image, package):
                goods_priority[image.id] = 2 if label == "작품 일러스트" else 1
                goods_labels[image.id] = label
            elif _source_page_key(str(image.source_url)) in original_pages:
                goods_priority[image.id] = 3

    def card_score(card: CopyCard, image: ImageAsset) -> tuple[int, ...]:
        fact_ids = set(card.fact_ids)
        target_text = " ".join(
            [
                package.topic,
                *card.title_lines,
                *card.body_sentences,
                *(
                    alias
                    for term in package.term_glossary
                    if term.category == "character"
                    for alias in (term.korean, term.original)
                    if alias
                ),
            ]
        ).casefold()
        image_context = " ".join(
            (
                image.source_description,
                unquote(urlsplit(str(image.url or "")).path),
                image.provenance_source.title if image.provenance_source else "",
                *image.depicted_entities,
            )
        ).casefold()
        entity_matches = sum(
            1 for entity in image.depicted_entities if entity.casefold() in target_text
        )
        for term in package.term_glossary:
            if term.category != "character" or not term.korean.strip():
                continue
            if term.korean.casefold() not in target_text:
                continue
            if any(
                alias and alias.casefold() in image_context
                for alias in (term.korean, term.original)
            ):
                entity_matches += 1
        source_page_match = int(
            _source_page_key(str(image.source_url)) in target_source_pages
        )
        return (
            event_cover_priority.get(image.id, 0) if card.role == "cover" else 0,
            news_priority.get(image.id, 0) if card.role == "cover" else 0,
            goods_priority.get(image.id, 0),
            len(fact_ids.intersection(image.related_fact_ids)),
            entity_matches,
            source_page_match,
            int(image.visual_match == "exact"),
            int(image.visual_match in {"exact", "strong"}),
            int(image.id == card.image_id),
        )

    # Merge assets that share any source URL, byte fingerprint, or storage key.
    assets = list(package.images)
    parents = list(range(len(assets)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parents[right_root] = left_root

    episode_news = is_episode_or_preview_news(package)
    token_owner: dict[str, int] = {}
    asset_index = {id(image): index for index, image in enumerate(assets)}
    for index, image in enumerate(assets):
        keys = image_visual_keys(image)
        if episode_news:
            keys.add(f"lineage:{image.id}")
            if image.derived_from_image_id:
                keys.add(f"lineage:{image.derived_from_image_id}")
        for token in keys:
            previous = token_owner.setdefault(token, index)
            union(index, previous)

    # For each card, retain its best rendition for each unique visual and order
    # choices by semantic relevance. Nothing here relaxes eligibility or reuse.
    choices: dict[int, list[tuple[int, ImageAsset]]] = {}
    for card_index, card in enumerate(cards):
        best_by_visual: dict[int, ImageAsset] = {}
        candidates = (
            cover_usable_editorial_images(package.images, package.sources, package)
            if card.role == "cover"
            else distinct_editorial_images(
                package.images, package.sources, package, card_role=card.role
            )
        )
        for image in candidates:
            reference_label = goods_labels.get(image.id, "")
            layout_card = (
                card.model_copy(update={"image_explanation": reference_label})
                if reference_label else card
            )
            if not _fits_card_resolution(
                image, layout_card,
                maximum_upscale=POLICY.max_image_upscale if reference_label else None,
                package=package,
            ):
                continue
            index = asset_index.get(id(image))
            if index is None:
                # Defensive fallback for model copies returned by a future filter.
                index = next(
                    (i for i, asset in enumerate(assets) if asset.id == image.id),
                    None,
                )
            if index is None:
                continue
            visual = find(index)
            current = best_by_visual.get(visual)
            if current is None or card_score(card, image) > card_score(card, current):
                best_by_visual[visual] = image
        choices[card_index] = [
            (visual, image)
            for visual, image in sorted(
                best_by_visual.items(),
                key=lambda pair: (card_score(card, pair[1]), pair[1].width * pair[1].height),
                reverse=True,
            )
        ]

    # Kuhn-style augmenting paths maximize the number of cards with a distinct
    # eligible image. Resolve the most constrained cards first for deterministic
    # tie-breaking; cover gets priority only when candidate counts are equal.
    owner_by_visual: dict[int, int] = {}
    assignment: dict[int, tuple[int, ImageAsset]] = {}

    def place(card_index: int, visited_visuals: set[int]) -> bool:
        for visual, image in choices[card_index]:
            if visual in visited_visuals:
                continue
            visited_visuals.add(visual)
            previous_card = owner_by_visual.get(visual)
            if previous_card is None or place(previous_card, visited_visuals):
                owner_by_visual[visual] = card_index
                assignment[card_index] = (visual, image)
                return True
        return False

    card_order = sorted(
        range(len(cards)),
        key=lambda index: (
            len(choices[index]),
            cards[index].role != "cover",
            cards[index].page,
        ),
    )
    for card_index in card_order:
        place(card_index, set())

    # Give the cover its highest-ranked feasible product or event visual. A later detail
    # card may have displaced it during matching even though both can still fit.
    if goods_priority or event_cover_priority:
        cover = next((index for index, card in enumerate(cards) if card.role == "cover"), None)
        if cover is not None and choices[cover]:
            if cover in assignment:
                old_visual, _ = assignment.pop(cover)
                del owner_by_visual[old_visual]
            if not place(cover, set()):
                visual, image = choices[cover][0]
                del assignment[owner_by_visual[visual]]
                owner_by_visual[visual] = cover
                assignment[cover] = (visual, image)

    cover_index = next((i for i, c in enumerate(cards) if c.page == 1 and c.role == "cover"), None)
    inside_index = next((i for i, c in enumerate(cards) if c.page == 2), None)
    if episode_news and cover_index is not None and inside_index is not None:
        # Try to reserve a second landscape still for a two-panel cover. If the deck needs it
        # inside, prefer a poster cover and the confirmed episode still on page two instead.
        baseline = assignment
        visual_count = len({visual for options in choices.values() for visual, _image in options})
        for cover_choice, spare_visual, inside_choice in episode_art_options(
            package, choices[cover_index], choices[inside_index], spare_for_cover=visual_count > len(baseline)
        ):
            fixed = {cover_index: cover_choice}
            if inside_choice is not None:
                fixed[inside_index] = inside_choice
            assignment = fixed.copy()
            owner_by_visual = {visual: index for index, (visual, _image) in fixed.items()}
            locked = set(owner_by_visual)
            if spare_visual is not None:
                locked.add(spare_visual)
            for index in card_order:
                if index not in fixed:
                    place(index, locked.copy())
            if baseline.keys() <= assignment.keys():
                break
        else:
            assignment = baseline

    assigned: list[CopyCard] = []
    for card_index, card in enumerate(cards):
        match = assignment.get(card_index)
        if match is None:
            assigned.append(
                card.model_copy(
                    update={
                        "image_id": f"missing-source-image-{card.page}",
                        "visual_mode": "source_image",
                        "image_reuse_mode": "missing_source_image",
                        "image_explanation": "조건에 맞는 이미지를 찾지 못해 배정을 보류했어.",
                    }
                )
            )
            continue
        _visual, selected = match
        explanation = card.image_explanation.strip()
        selected_source_page_match = (
            _source_page_key(str(selected.source_url)) in target_source_pages
        )
        if package.content_type == "event":
            explanation = event_image_explanation(event_image_label(selected, package))
        elif label := goods_labels.get(selected.id):
            explanation = label
        elif package.content_type == "goods" and selected.asset_kind == "goods_product":
            explanation = selected.korean_explanation or "상품 이미지"
        elif is_official_goods_collaboration(selected, package):
            explanation = selected.korean_explanation or "공식 협업 비주얼"
        elif package.content_type == "goods" and not selected_source_page_match:
            explanation = "동일 작품의 공식 이미지야. 상품 전용 이미지는 아닙니다. 작품 비주얼로 내용을 보완해."
        elif selected.id != card.image_id and selected.korean_explanation:
            explanation = selected.korean_explanation
        assigned.append(
            card.model_copy(
                update={
                    "image_id": selected.id,
                    "visual_mode": "source_image",
                    "image_explanation": explanation,
                    "image_reuse_mode": "unique",
                }
            )
        )
    return assigned

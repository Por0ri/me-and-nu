"""Choose article-specific artwork for news and collaboration covers."""

import re
import unicodedata
from collections.abc import Callable, Iterator
from decimal import Decimal
from urllib.parse import urlsplit

from ani_menu_agent.models import ContentPackage, ImageAsset, SourceEvidence
from ani_menu_agent.sources import anime_schedule


_EPISODE = re.compile(r"(?:第\s*(\d+(?:\.\d+)?)\s*話|(\d+(?:\.\d+)?)\s*화|\bepisode\s*#?\s*(\d+(?:\.\d+)?))", re.I)
_SEASON = re.compile(r"第\s*(\d+)\s*期|(\d+)\s*기|(?:season|시즌)\s*(\d+)|(\d+)(?:st|nd|rd|th)\s+season", re.I)
_PV = re.compile(r"(?<![a-z])PV(?![a-z])|予告(?:映像|編)|예고편|트레일러|\btrailer\b", re.I)
_STILL = re.compile(r"場面(?:写|カット)|本編カット|先行カット|스틸|장면|선행\s*컷|\bstill(?:s)?\b", re.I)
_RELEASE = re.compile(
    r"新作|続編|アニメ化|制作決定|劇場版|第\s*\d+\s*期|신작|속편|극장판|제작\s*결정|"
    r"시즌\s*\d+|\d+\s*기\s*(?:방영|공개|제작)|new season|season\s+\d+|sequel", re.I,
)
_KEY_ART = re.compile(
    r"キービジュアル|ティザービジュアル|(?:메인|티저)\s*(?:포스터|비주얼)|키\s*비주얼|"
    r"(?:key|teaser)[\s_-]+visual|theatrical poster", re.I,
)
_MENU = re.compile(r"ドリンク|フード|パフェ|ケーキ|ラテ|カレー|디저트|음료|파르페|케이크|라테|\b(?:drink|dessert|latte|parfait)\b", re.I)
_BONUS = re.compile(r"特典|コースター|ノベルティ|특전|코스터|\b(?:coaster|bonus|giveaway)\b", re.I)
_GUIDE = re.compile(r"一覧|案内|料金表|メニュー表|ラインナップ|일정표|안내문|가격표|메뉴판|price list", re.I)


def image_caption(package: ContentPackage, image: ImageAsset) -> str:
    """Use photo-level text; old captures joined the alt text to the page title."""
    caption = (image.source_caption or image.source_description).strip()
    titles = [package.topic, *(s.title for s in package.sources)]
    if image.provenance_source:
        titles.append(image.provenance_source.title)
    for title in sorted(filter(None, titles), key=len, reverse=True):
        if title.startswith(caption) and not image.source_caption:
            return ""
        caption = caption.replace(title, "").strip()
    return unicodedata.normalize("NFKC", caption)


def _episode_numbers(text: str) -> set[Decimal]:
    return {Decimal(next(filter(None, match))) for match in _EPISODE.findall(text)}


def season_numbers(text: str) -> set[int]:
    return {int(next(filter(None, match))) for match in _SEASON.findall(unicodedata.normalize("NFKC", text))}


def article_key(url) -> str:
    parts = urlsplit(str(url))
    return parts._replace(path=parts.path.rstrip("/"), fragment="").geturl()


def _article_source(package: ContentPackage, image: ImageAsset) -> SourceEvidence | None:
    page = article_key(image.source_url)
    return next((source for source in package.sources
                 if source.role in {"primary", "editorial"} and article_key(source.url) == page), None)


def mismatched_episode_art(package: ContentPackage, image: ImageAsset) -> bool:
    """A differently numbered scene must not slip into an interior card as generic art."""
    if not is_episode_or_preview_news(package):
        return False
    topic = unicodedata.normalize("NFKC", package.topic)
    article = _article_source(package, image)
    title = unicodedata.normalize("NFKC", article.title) if article else ""
    caption = image_caption(package, image)
    for numbers in (_episode_numbers, season_numbers):
        announced = numbers(topic) or numbers(title)
        if len(announced) == 1 and (numbers(caption) | numbers(title)) - announced:
            return True
    return False


def is_episode_or_preview_news(package: ContentPackage) -> bool:
    if package.content_type != "news":
        return False
    titles = [package.topic, *(source.title for source in package.sources
                               if source.role in {"primary", "editorial"} or source.id == "anime_schedule_rss")]
    for title in titles:
        normalized = unicodedata.normalize("NFKC", title)
        if _EPISODE.search(normalized) or _PV.search(normalized):
            return True
    return False


def is_episode_article_still(package: ContentPackage, image: ImageAsset) -> bool:
    if package.content_type != "news" or image.asset_kind not in {"scene_still", "editorial_photo", "unknown"}:
        return False
    article = _article_source(package, image)
    if article is None:
        return False
    title = unicodedata.normalize("NFKC", article.title)
    if not (_EPISODE.search(title) or _PV.search(title)):
        return False
    article_episodes = _episode_numbers(title)
    topic_episodes = _episode_numbers(unicodedata.normalize("NFKC", package.topic))
    if len(article_episodes | topic_episodes) > 1 or mismatched_episode_art(package, image):
        return False
    caption = image_caption(package, image)
    if not _STILL.search(caption):
        return False
    episodes = _episode_numbers(caption)
    return not episodes or episodes == (article_episodes or topic_episodes)


def episode_representative_rank(package: ContentPackage, image: ImageAsset) -> int:
    """Prefer art for the named season over a general work image in an eligible pool."""
    if not is_episode_or_preview_news(package) or mismatched_episode_art(package, image):
        return 0
    slug = anime_schedule.profile_slug(str(image.source_url))
    if slug and anime_schedule.is_profile_poster(str(image.url), slug) and any(
        anime_schedule.profile_slug(str(s.url)) == slug for s in package.sources
    ):
        return 4
    article = _article_source(package, image)
    if article and (image.asset_kind == "official_key_visual" or (
        image.asset_kind in {"unknown", "editorial_photo"} and _KEY_ART.search(image_caption(package, image))
    )):
        return 3
    return {"catalog_poster": 2, "official_key_visual": 2, "catalog_cover": 1,
            "character_art": 1}.get(image.asset_kind, 0)


def episode_art_options(
    package: ContentPackage,
    covers: list[tuple[int, ImageAsset]],
    inside: list[tuple[int, ImageAsset]],
    *,
    spare_for_cover: bool,
) -> Iterator[tuple[tuple[int, ImageAsset], int | None, tuple[int, ImageAsset] | None]]:
    """Yield cover choices with either a spare visual for the renderer or an explicit second card."""
    if spare_for_cover:
        landscape = [(visual, art) for visual, art in covers
                     if art.width >= art.height * 1.18 and is_episode_article_still(package, art)]
        for cover_visual, cover in landscape:
            for extra_visual, extra in landscape:
                if cover_visual != extra_visual and article_key(cover.source_url) == article_key(extra.source_url):
                    yield (cover_visual, cover), extra_visual, None

    stills = [choice for choice in inside if is_episode_article_still(package, choice[1])]
    if not stills:
        # A dated episode notice can have its own season poster plus a generic work poster.
        # Keep the edition named by the notice on the cover whenever the rest of the deck fits.
        for choice in covers:
            if episode_representative_rank(package, choice[1]) == 4:
                yield choice, None, None
        return
    representatives = [(rank, (visual, art)) for visual, art in covers
                       if (rank := episode_representative_rank(package, art))]
    for _, cover in sorted(representatives, key=lambda item: item[0], reverse=True):
        for still in stills:
            if cover[0] != still[0]:
                yield cover, None, still


def news_cover_priority(package: ContentPackage, image: ImageAsset) -> int:
    if package.content_type != "news":
        return 0
    article = _article_source(package, image)
    subject = unicodedata.normalize("NFKC", package.topic)
    if article:
        subject += " " + unicodedata.normalize("NFKC", article.title)
        if is_episode_article_still(package, image):
            return 3
    if _RELEASE.search(subject):
        if article and (image.asset_kind == "official_key_visual" or (
            image.asset_kind in {"unknown", "editorial_photo"} and _KEY_ART.search(image_caption(package, image))
        )):
            return 2
        if image.asset_kind == "catalog_poster":
            return 1
    return 0


def story_cover_panels(
    package: ContentPackage, cover_image: ImageAsset, candidates: list[ImageAsset], *,
    usable_news_still: Callable[[ImageAsset], bool] | None = None,
) -> tuple[str, list[ImageAsset]] | None:
    # Candidates have already passed rights, identity, resolution and reuse checks.
    article = _article_source(package, cover_image)
    if article is None:
        return None
    page = article_key(article.url)
    others = [asset for asset in candidates if article_key(asset.source_url) == page]
    if package.content_type == "news":
        if is_episode_article_still(package, cover_image) and cover_image.width >= cover_image.height * 1.18:
            for asset in others:
                if (asset.width >= asset.height * 1.18 and is_episode_article_still(package, asset)
                        and (usable_news_still is None or usable_news_still(asset))):
                    return "news_episode_pair", [asset]
    if package.content_type == "event":
        from ani_menu_agent.image_selection import is_event_key_visual

        if not is_event_key_visual(cover_image, package):
            return None
        menu = bonus = None
        for asset in others:
            caption = image_caption(package, asset)
            if _GUIDE.search(caption):
                continue
            food, perk = bool(_MENU.search(caption)), bool(_BONUS.search(caption))
            if food and not perk and menu is None:
                menu = asset
            elif perk and not food and bonus is None:
                bonus = asset
        if menu and bonus:
            return "event_collab_triptych", [menu, bonus]
    return None

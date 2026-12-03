"""Article-bound event photos and use decisions for matched manufacturer photos."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, HttpUrl

from ani_menu_agent.models import (
    ContentPackage,
    ImageAsset,
    RightsBasis,
    RightsStatus,
    SourceEvidence,
)
from ani_menu_agent.sources import mayla_gallery
from ani_menu_agent.sources.models import Source

MAKER = "https://www.kotobukiya.co.jp"
PRODUCT_PATH = r"/product/detail/p[0-9]{13}/?"
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
_RESTRICTED_PHOTO_LICENSE = re.compile(
    r"\bby[- ](?:nc|nd)\b|\bnon[- ]?commercial\b|\bno[- ]?derivatives?\b|"
    r"\bno\s+(?:reproduction|redistribution|reuse|reposting)\b|"
    r"\b(?:reproduction|redistribution|reuse|reposting)\s+(?:is\s+)?(?:prohibited|forbidden)\b|"
    r"(?:無断転載|転載禁止|再配布禁止|再利用禁止)|"
    r"(?:무단\s*전재|재배포\s*금지|재사용\s*금지)",
    re.I,
)


def is_placeholder_image_url(url: str) -> bool:
    path = urlparse(url).path
    return bool(re.search(r"(?:^|/)(?:no[-_]?(?:image|img)|placeholder)(?:[/._-]|$)", path, re.I))


def tamashii_product_photos(soup: BeautifulSoup, page_url: str) -> tuple[list[str], dict[str, str]]:
    """Read this item's full gallery. Recommendation tiles use a separate thumbnail list."""
    def product_asset(raw: str, directories: tuple[str, ...]) -> str | None:
        url = urljoin(page_url, raw)
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "tamashiiweb.com" or is_placeholder_image_url(url):
            return None
        match = re.fullmatch(r"/storage/images/products/(\w+)/[\w.-]+\.(?:webp|jpe?g|png)", parsed.path, re.I)
        return url if match and match[1] in directories else None

    photos: dict[str, str] = {}
    for link in soup.select('.productMainSummary .productMainImg a[data-fancybox][href]'):
        if url := product_asset(str(link["href"]), ("main", "sub")):
            photos.setdefault(url, str(link.get("data-caption") or "").strip()[:300])
    if not photos:
        meta = soup.select_one('meta[property="og:image"][content]')
        if meta and (url := product_asset(str(meta["content"]), ("main", "thumbnail"))):
            photos[url] = ""
    return list(photos), {url: text for url, text in photos.items() if text}


def anime_hack_news(url: str) -> str | None:
    parsed = urlparse(url)
    match = re.fullmatch(r"/news/([0-9]+)/?", parsed.path)
    return match[1] if match and parsed.netloc == "anime.eiga.com" else None


def is_anime_hack_photo(url: str, article_id: str) -> bool:
    parsed = urlparse(url)
    path = rf"/images/anime/news/{article_id}/photo/[\w-]+\.(?:jpe?g|png|webp)"
    return bool(
        parsed.scheme == "https"
        and parsed.netloc == "media.eiga.com"
        and re.fullmatch(path, parsed.path, re.I)
        and not parsed.query
        and not parsed.fragment
    )


def anime_hack_photos(soup: BeautifulSoup, article_id: str) -> tuple[list[str], dict[str, str]]:
    photos: dict[str, str] = {}
    for img in soup.select(
        ".articleContainer .newsDetailBox > [class^='newsDetailPhotoArea'] "
        "> .newsDetailPhoto > img[src]"
    ):
        url = urljoin("https://anime.eiga.com/", str(img["src"]))
        if is_anime_hack_photo(url, article_id):
            photos.setdefault(url, str(img.get("alt") or "")[:300])
    return list(photos), {url: caption for url, caption in photos.items() if caption}


def publisher_goods_article(source_id: str, url: str) -> bool:
    parsed = urlparse(url)
    return (
        (source_id, parsed.netloc)
        in {("anime_anime_goods", "animeanime.jp"), ("inside_goods", "www.inside-games.jp")}
        and parsed.scheme == "https"
        and bool(re.fullmatch(r"/article/\d{4}/\d{2}/\d{2}/\d+\.html", parsed.path))
    )


def _normalize(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def _product_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "www.kotobukiya.co.jp"
        and bool(re.fullmatch(PRODUCT_PATH, parsed.path))
        and not parsed.query
        and not parsed.fragment
    )


def _gallery_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "www.kotobukiya.co.jp"
        and not parsed.query
        and not parsed.fragment
        and bool(
            re.fullmatch(
                r"/(?:sm_files/co|files)/product/(?:[\w-]+/)+[\w.-]+\.(?:jpe?g|png|webp)",
                parsed.path,
                re.I,
            )
        )
    )


class ProductPhotoPermission(BaseModel):
    """Decision for a matched gallery photo. A null license records the public-use policy."""

    product_url: HttpUrl
    product_name: str
    article_url: HttpUrl
    license_url: Literal["https://creativecommons.org/publicdomain/zero/1.0/"] | None
    checked_at: str
    evidence_url: HttpUrl | None = None
    model_names: list[str] = Field(default_factory=list)


def maker_photo_fields(permissions: Mapping, image_url: str) -> dict:
    record = permissions.get(image_url)
    if not record:
        return {}
    permission = ProductPhotoPermission.model_validate(record)
    product_url = str(permission.product_url)
    mayla_code = mayla_gallery.product_code(product_url)
    if mayla_code and mayla_gallery.matches_photo(image_url, mayla_code):
        publisher, source_id = "MAYLA", "mayla_product"
    elif _product_url(product_url) and _gallery_url(image_url):
        publisher, source_id = "Kotobukiya", "kotobukiya_product"
    else:
        return {}
    article_id = next((
        sid for sid in ("anime_anime_goods", "inside_goods")
        if publisher_goods_article(sid, str(permission.article_url))
    ), None)
    if not article_id:
        return {}
    source = SourceEvidence(
        id=source_id,
        title=permission.product_name,
        url=permission.product_url,
        publisher=publisher,
        allowed_asset_hosts=["maylaclassic.com"] if mayla_code else [],
        role="primary",
        is_official=True,
        region="JP",
        checked_at=permission.checked_at,
        discovered_via_source_id=article_id,
        discovery_url=permission.article_url,
        link_relationship_type="product",
        target_work_match=True,
    )
    return {
        "official": True,
        "provenance_source": source,
        "source_url": source.url,
        "asset_kind": "goods_product",
        **({"depicted_entities": permission.model_names} if permission.model_names else {}),
        "rights_status": (
            RightsStatus.ALLOWED if permission.license_url else RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED
        ),
        "rights_basis": RightsBasis.LICENSE if permission.license_url else None,
        "rights_evidence_url": permission.evidence_url or source.url,
        "rights_scope": ["instagram", "app", "commercial", "adapt"] if permission.license_url else [],
        "rights_checked_at": permission.checked_at,
        "attribution_text": f"{publisher} · {source.title}" + (
            f" · CC0 1.0 ({CC0})" if permission.license_url else ""
        ),
    }


def compact_image_exclusions(payload: dict) -> dict:
    exclusions = []
    for row in payload.get("image_exclusions", []):
        exclusion = {key: row[key] for key in ("page_url", "notice_text", "reason") if key in row}
        if row.get("reason") == "manufacturer_photo_restricted":
            exclusion["image_urls"] = [str(url) for url in row.get("image_urls", [])]
        exclusions.append(exclusion)
    details = {"image_exclusions": exclusions} if exclusions else {}
    if name := payload.get("goods_subject"):
        details["goods_subject"] = name
    if names := payload.get("goods_model_names"):
        details["goods_model_names"] = list(names)
    if url := payload.get("verified_product_url"):
        details["verified_product_url"] = str(url)
    return details


def verified_goods_product_url(package: ContentPackage) -> str | None:
    """Return the unique maker detail matched to this article's product sheet."""
    if package.content_type != "goods":
        return None
    urls: set[str] = set()
    for fact in package.facts:
        if not any(
            source.id in fact.source_ids and publisher_goods_article(source.id, str(source.url))
            for source in package.sources
        ):
            continue
        url = fact.details.get("verified_product_url")
        if url and (_product_url(str(url)) or mayla_gallery.product_code(str(url))):
            urls.add(str(url))
        # Earlier captures recorded an exact manufacturer match in the image review.
        for row in fact.details.get("image_exclusions") or []:
            if isinstance(row, dict) and row.get("reason") in {
                "manufacturer_no_redistribution", "manufacturer_permission_unverified"
            } and _product_url(str(row.get("page_url", ""))):
                urls.add(str(row["page_url"]))
    return urls.pop() if len(urls) == 1 else None


def restricted_product_article(package: ContentPackage) -> str | None:
    if package.content_type != "goods":
        return None
    blocked = {
        row.get("page_url")
        for fact in package.facts
        for row in (fact.details.get("image_exclusions") or [])
        if isinstance(row, dict) and row.get("reason") == "explicit_no_redistribution_notice"
    }
    return next(
        (
            str(s.url)
            for s in package.sources
            if str(s.url) in blocked and publisher_goods_article(s.id, str(s.url))
        ),
        None,
    )


def eligible_product_image(
    image: ImageAsset, package: ContentPackage, article_url: str, *, allow_public_official: bool
) -> bool:
    if image.asset_kind != "goods_product":
        return False
    cleared = image.cleared_for_mennu
    if cleared and any(
        isinstance(row, dict)
        and row.get("reason") == "manufacturer_photo_restricted"
        and str(image.url) in (row.get("image_urls") or [])
        for fact in package.facts
        for row in (fact.details.get("image_exclusions") or [])
    ):
        return False
    if not cleared and not (
        image.rights_status == RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED
        and image.eligible_for_editorial_use(package.sources, allow_risk_accepted=allow_public_official)
    ):
        return False
    # Existing explicit permissions remain valid for the package's product
    # source. A separate grant may also name a photo in the editorial article.
    if str(image.source_url) == article_url:
        return (
            cleared and image.rights_basis == RightsBasis.RIGHTS_HOLDER_PERMISSION
            and str(image.rights_evidence_url) != article_url
        )
    if cleared and any(
        source.url == image.source_url and source.is_official and source.role == "primary"
        for source in package.sources
    ):
        return True
    provenance = image.provenance_source
    return bool(
        provenance
        and provenance.is_official
        and provenance.role == "primary"
        and provenance.url == image.source_url
        and image.public_official_source_matches([provenance])
        and (
            str(provenance.discovery_url) == article_url
            or str(provenance.linked_from_url) == article_url
        )
        and provenance.link_relationship_type == "product"
        and provenance.target_work_match
    )


@dataclass
class ProductPhotoReview:
    page_url: str
    subject_name: str = ""
    matched_product_url: str | None = None
    reason: str = "manufacturer_product_unverified"
    notice: str = "The product sheet could not be linked to one exact manufacturer product."
    excluded_urls: list[str] = field(default_factory=list)
    permissions: dict[str, ProductPhotoPermission] = field(default_factory=dict)
    model_names: list[str] = field(default_factory=list)

    def exclude_restricted_photos(self, urls: Collection[str]) -> None:
        if urls:
            self.reason = "manufacturer_photo_restricted"
            self.notice = "The listed gallery photos have individual licenses restricting reuse."
            self.excluded_urls = sorted(urls)


def _gallery_licenses(
    soup: BeautifulSoup, gallery: Collection[str], page_url: str
) -> tuple[set[str], set[str]]:
    """Read per-photo declarations naming an actual file in the matched gallery."""
    licensed: set[str] = set()
    restricted: set[str] = set()
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            pending = [json.loads(tag.string or tag.get_text())]
        except (ValueError, TypeError):
            continue
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
            if isinstance(node, dict):
                pending.extend(node.values())
                types = node.get("@type", [])
                if isinstance(types, str):
                    types = [types]
                if not isinstance(types, list) or not any(
                    kind in ("ImageObject", "https://schema.org/ImageObject", "http://schema.org/ImageObject")
                    for kind in types
                ):
                    continue
                url = urljoin(page_url, str(node.get("contentUrl") or ""))
                if url not in gallery:
                    continue
                licenses = node.get("license")
                for value in licenses if isinstance(licenses, list) else [licenses]:
                    if isinstance(value, dict):
                        value = value.get("@id") or value.get("url") or value.get("name")
                    if not isinstance(value, str):
                        continue
                    if value == CC0:
                        licensed.add(url)
                    elif _RESTRICTED_PHOTO_LICENSE.search(value):
                        restricted.add(url)
    return licensed, restricted


def review_mayla_photos(
    article: BeautifulSoup, article_url: str, target: str, source: Source,
    timeout: float, fetch_html: Callable, notice_text: Callable,
) -> ProductPhotoReview:
    review = ProductPhotoReview(article_url)
    code = mayla_gallery.product_code(target)
    article_body = article.select_one("article.arti-body")
    if not code or not article_body:
        return review
    maker = source.model_copy(update={"url": HttpUrl(target), "allowed_asset_hosts": []})
    try:
        html, final = fetch_html(target, maker, timeout)
        product = BeautifulSoup(html, "html.parser")
        heading = product.select_one("h1")
        name = heading.get_text(" ", strip=True) if heading else ""
        article_text = _normalize(article_body.get_text(" ", strip=True))
        if final != target or not name or _normalize(name) not in article_text:
            return review
        review.page_url = review.matched_product_url = final
        document_url = mayla_gallery.gallery_document_url(product, final, code)
        if document_url:
            gallery_html, actual = fetch_html(document_url, maker, timeout)
            if actual != document_url:
                raise ValueError("Product gallery redirected away from its item.")
            document = BeautifulSoup(gallery_html, "html.parser")
        else:
            document_url, document = final, product
    except (httpx.HTTPError, ValueError) as exc:
        review.reason = "manufacturer_lookup_unavailable"
        review.notice = f"Manufacturer product lookup failed: {str(exc)[:200]}"
        return review
    models = mayla_gallery.model_photos(document, document_url, code)
    review.model_names, scoped = mayla_gallery.article_models(article_text, name, models)
    if not scoped:
        review.reason = "manufacturer_model_unverified"
        review.notice = "The article does not identify a model or the complete product lineup."
        return review
    # Keep cover photos of the different models ahead of a long run of detail shots.
    photos = dict.fromkeys(models[label][0] for label in scoped if models[label])
    for label in scoped:
        photos.update(dict.fromkeys(models[label][1:]))
    # Some galleries use the same generic shot under multiple variants.
    for label, urls in models.items():
        if label not in scoped:
            for url in urls:
                photos.pop(url, None)
    if notice := notice_text(product) or notice_text(document):
        review.reason = "manufacturer_no_redistribution"
        review.notice, review.excluded_urls = notice, list(photos)
        return review
    product_grants, restricted = _gallery_licenses(product, photos, final)
    evidence_urls = dict.fromkeys(product_grants, final)
    if document is not product:
        gallery_grants, gallery_restrictions = _gallery_licenses(document, photos, document_url)
        evidence_urls.update(dict.fromkeys(gallery_grants, document_url))
        restricted.update(gallery_restrictions)
    review.exclude_restricted_photos(restricted)
    checked_at = datetime.now(UTC).isoformat()
    review.permissions = {
        photo: ProductPhotoPermission(
            product_url=final, product_name=name, article_url=article_url,
            license_url=CC0 if photo in evidence_urls else None,
            checked_at=checked_at, evidence_url=evidence_urls.get(photo, document_url),
            model_names=[label for label in scoped if photo in models[label]],
        ) for photo in photos if photo not in restricted
    }
    if not photos:
        review.reason = "manufacturer_gallery_empty"
        review.notice = "No product-specific photos remained for the matched models."
    return review


def review_product_photos(
    article: BeautifulSoup,
    article_url: str,
    source: Source,
    timeout: float,
    fetch_html: Callable,
    notice_text: Callable,
) -> ProductPhotoReview:
    """Follow one named manufacturer's catalogue and independently check its rights."""
    review = ProductPhotoReview(article_url)
    sheets = article.select("article.arti-body .enclosure")
    if len(sheets) != 1:
        return review
    sheet = unicodedata.normalize("NFKC", sheets[0].get_text("\n", strip=True))
    title = re.search(r"「([^「」\n]+)」\s*製品情報", sheet)
    name_scale = (
        re.search(r"(?:^|\s)(\S{2,100})\s+(\d+/\d+)\s*スケール", title[1]) if title else None
    )
    month = re.search(r"発売日\s*:\s*(20\d{2}年\d{1,2}月)", sheet)
    price = re.search(r"参考価格\s*:\s*([\d,]+)円", sheet)
    if not (
        name_scale and month and price and re.search(r"(?m)^ブランド\s*:\s*コトブキヤ\s*$", sheet)
    ):
        return review
    name, scale = name_scale.groups()
    work = title[1][: name_scale.start()].strip()
    if not work:
        return review
    review.subject_name = name
    # Only detail links in the product sheet or results of the manufacturer's own
    # exact-name search may supply the target. Retailer/affiliate links are ignored.
    detail_urls = {
        url
        for a in sheets[0].select("a[href]")
        if _product_url(url := urljoin(article_url, str(a["href"])))
    }
    maker_source = source.model_copy(update={"url": HttpUrl(MAKER), "allowed_asset_hosts": []})
    try:
        if not detail_urls:
            search_url = f"{MAKER}/search/?{urlencode({'fw': name})}"
            html, final = fetch_html(search_url, maker_source, timeout)
            if final != search_url:
                return review
            results = BeautifulSoup(html, "html.parser")
            for link in results.select(
                "article.contents_main .resultList a.resultList_itemInner[href]"
            ):
                label = link.select_one(".resultList_title")
                url = urljoin(final, str(link["href"]))
                if (
                    label
                    and _normalize(label.get_text(strip=True)) == _normalize(name)
                    and _product_url(url)
                ):
                    detail_urls.add(url)
        if len(detail_urls) != 1:
            return review
        target = next(iter(detail_urls))
        html, final = fetch_html(target, maker_source, timeout)
    except (httpx.HTTPError, ValueError) as exc:
        review.reason = "manufacturer_lookup_unavailable"
        review.notice = f"Manufacturer product lookup failed: {str(exc)[:200]}"
        return review
    if not _product_url(final) or final.rstrip("/") != target.rstrip("/"):
        return review
    product = BeautifulSoup(html, "html.parser")
    heading = product.select_one("h1.pageHeader02_title")
    specs = {
        row.th.get_text(strip=True): _normalize(row.td.get_text(strip=True))
        for row in product.select("article.contents_main tr")
        if row.th and row.td
    }
    price_tag = product.select_one("article.contents_main .detailHeader_price-taxIn")
    target_price = (
        re.match(r"^([\d,]+)円", _normalize(price_tag.get_text(strip=True))) if price_tag else None
    )
    if not (
        heading
        and _normalize(heading.get_text(strip=True)) == _normalize(name)
        and specs.get("作品") == _normalize(work)
        and specs.get("スケール") == scale
        and specs.get("初回発売月") == month[1]
        and target_price
        and target_price[1].replace(",", "") == price[1].replace(",", "")
    ):
        return review
    gallery = list(
        dict.fromkeys(
            url
            for img in product.select(
                "article.contents_main .detailSlider [data-modal-slider-gallery][data-src]"
            )
            if _gallery_url(url := urljoin(final, str(img["data-src"])))
        )
    )
    review.page_url = final
    review.matched_product_url = final
    if notice := notice_text(product):
        review.reason, review.notice, review.excluded_urls = (
            "manufacturer_no_redistribution",
            notice,
            gallery,
        )
        return review
    licensed, restricted = _gallery_licenses(product, set(gallery), final)
    review.exclude_restricted_photos(restricted)
    checked_at = datetime.now(UTC).isoformat()
    review.permissions = {
        url: ProductPhotoPermission(
            product_url=final, product_name=name, article_url=article_url,
            license_url=CC0 if url in licensed else None,
            checked_at=checked_at, evidence_url=final,
        ) for url in gallery if url not in restricted
    }
    if not gallery:
        review.reason = "manufacturer_gallery_empty"
        review.notice = "No photos found in the matched product gallery."
    return review

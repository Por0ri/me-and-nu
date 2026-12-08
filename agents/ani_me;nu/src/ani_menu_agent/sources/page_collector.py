"""사용 조건이 승인된 1차 HTML 출처에서 본문과 이미지 URL 후보를 수집합니다."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from datetime import UTC, date, datetime
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
import trafilatura
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, HttpUrl

from ani_menu_agent.models import StructuredWorkReference
from ani_menu_agent.sources import anime_schedule, mayla_gallery, period_images
from ani_menu_agent.source_freshness import event_period_from_text, publication_timestamp, schedule_end_precedes_start
from ani_menu_agent.sources.http_policy import pace_host
from ani_menu_agent.sources.models import Source
from ani_menu_agent.sources.tamashii_dates import is_tamashii_product_url, tamashii_product_schedule

MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_ROBOTS_BYTES = 256 * 1024
MAX_IMAGE_URLS = 100
MAX_RELATED_IMAGE_PAGES = 4


def _schema_types(value: object) -> set[str]:
    values = value if isinstance(value, list) else [value]
    return {re.split(r"[/#:]", kind)[-1] for kind in values if isinstance(kind, str)}


def _detail_schema(kinds: set[str]) -> bool:
    return any(
        kind in {"Product", "ProductGroup", "ItemPage", "FAQPage"} or kind.endswith("Event")
        for kind in kinds
    )


def _publication_schema_nodes(soup: BeautifulSoup, *, goods: bool):
    # Only document entities and a WebPage's explicitly declared main subject.
    # A recursive scan of every property also picks up user reviews and FAQs.
    def nodes(value):
        if isinstance(value, list):
            for item in value:
                yield from nodes(item)
        elif isinstance(value, dict):
            yield value
            yield from nodes(value.get("@graph"))
            if _schema_types(value.get("@type")) & {"WebPage", "ItemPage"}:
                yield from nodes(value.get("mainEntity"))

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        if goods and _secondary_goods_date(script):
            continue
        try:
            yield from nodes(json.loads(script.string or script.get_text()))
        except (json.JSONDecodeError, TypeError):
            continue


def _publication_subject_matches(node: dict, page_url: str) -> bool | None:
    # URL is stronger than a graph-local @id. External linked articles have
    # their own publication date even when a publisher includes them in @graph.
    for key in ("mainEntityOfPage", "url", "@id"):
        value = node.get(key)
        if isinstance(value, dict):
            value = value.get("@id") or value.get("url")
        if isinstance(value, str) and value.strip() and page_url:
            try:
                url = urlparse(urljoin(page_url, value))
            except ValueError:
                return False
            page = urlparse(page_url)
            return ((url.netloc.casefold(), url.path.rstrip("/"), url.query)
                    == (page.netloc.casefold(), page.path.rstrip("/"), page.query))
    return None


def _secondary_goods_date(tag) -> bool:
    for node in (tag, *tag.parents):
        if node.name in {"aside", "nav", "footer", "dl", "table"}:
            return True
        marker = " ".join([str(node.get("id") or ""), *node.get("class", [])])
        if re.search(
            r"related|recommend|ranking|product[-_]?info|preorder|reservation|release[-_]?date",
            marker, re.I,
        ):
            return True
    return False


def _goods_article_publication(soup: BeautifulSoup) -> str | None:
    # Merchandise is also covered by editorial articles. Keep their bylines
    # and headline timestamps without accepting arbitrary product-calendar dates.
    headline = soup.select_one("article h1") or soup.select_one("main h1") or soup.find("h1")
    header = headline.find_parent("header") if headline else None
    date_class = re.compile(
        r"(?:^(?:published|posted-on)$|(?:article|news|entry|publish(?:ed)?)[_-]?(?:date|time)$)", re.I
    )
    candidates = soup.find_all(["time", "span", "p", "div"], class_=date_class)
    if header:
        candidates.extend(header.select("time[datetime]"))
    for tag in candidates:
        if _secondary_goods_date(tag) or tag.get("itemprop") not in (None, "datePublished"):
            continue
        label = tag.find_previous_sibling()
        label_text = label.get_text(" ", strip=True) if label and label.name in {"span", "label"} else ""
        previous = tag.previous_sibling
        if isinstance(previous, str) and previous.strip():
            label_text = previous.strip()
        if re.search(r"発売|予約|발매|예약|판매|release|pre.order|on sale", label_text, re.I):
            continue
        value = str(tag.get("datetime") or tag.get_text(" ", strip=True))
        if timestamp := publication_timestamp(value):
            return timestamp
        match = re.fullmatch(r"(20\d{2})[./年](\d{1,2})[./月](\d{1,2})日?", value)
        if match:
            year, month, day = map(int, match.groups())
            if timestamp := publication_timestamp(f"{year:04d}-{month:02d}-{day:02d}"):
                return timestamp
    return None


def _published_date_from_html(
    soup: BeautifulSoup, page_url: str = "", *, content_type: str | None = None
) -> str | None:
    """Read an explicit publication timestamp from standard article metadata."""
    if anime_schedule.profile_slug(page_url):
        # The RSS item points here for artwork. All dates are for the series or
        # its releases, including countdowns to the next raw/sub/dub episode.
        return None
    for selector, attribute in (
        ('meta[property="article:published_time"]', "content"),
        ('meta[name="datePublished"], meta[name="publish_date"], meta[name="pubdate"]', "content"),
        ('meta[itemprop="datePublished"]', "content"),
        ('time[itemprop="datePublished"]', "datetime"),
    ):
        for tag in soup.select(selector):
            if content_type == "goods" and _secondary_goods_date(tag):
                continue
            if any(
                not any(kind in {"WebPage", "ItemPage"} or kind.endswith(("Article", "BlogPosting"))
                        for kind in _schema_types(scope.get("itemtype")))
                for scope in tag.find_parents(attrs={"itemscope": True})
            ):
                continue
            if timestamp := publication_timestamp(str(tag.get(attribute) or "")):
                return timestamp

    entities = [
        (node, _schema_types(node.get("@type")), _publication_subject_matches(node, page_url))
        for node in _publication_schema_nodes(soup, goods=content_type == "goods")
    ]
    og_type = soup.find("meta", property="og:type")
    og_value = str(og_type.get("content", "")).casefold() if og_type else ""
    detail_page = (
        is_tamashii_product_url(page_url)
        or og_value in {"product", "product.item", "product.group", "event"}
        or any(matches is not False and _detail_schema(kinds) for _, kinds, matches in entities)
        or any(
            _detail_schema(_schema_types(scope.get("itemtype")))
            for scope in soup.select("[itemscope][itemtype]")
            if scope.find_parent(attrs={"itemscope": True}) is None
        )
    )
    for node, kinds, matches in entities:
        if matches is False:
            continue
        is_article = any(kind.endswith(("Article", "BlogPosting")) for kind in kinds)
        is_page = bool(kinds & {"WebPage", "ItemPage"})
        if not (is_article or is_page or (not kinds and not detail_page)):
            continue
        if detail_page and is_article and matches is not True:
            continue
        explicit_only = detail_page or (content_type == "goods" and not is_article)
        keys = ("datePublished",) if explicit_only else ("datePublished", "dateCreated")
        for key in keys:
            value = node.get(key)
            if isinstance(value, str) and (timestamp := publication_timestamp(value)):
                return timestamp

    if detail_page:
        # Generic <time> and heading-adjacent dates on an item are frequently
        # its reservation, sale, or event schedule. They stay schedule evidence.
        return None

    if content_type == "goods":
        return _goods_article_publication(soup)

    for time_tag in soup.select("time[datetime]"):
        if timestamp := publication_timestamp(str(time_tag["datetime"])):
            return timestamp

    # Some publisher templates put the original date in a dedicated date class.
    # Restrict matching to date-labelled nodes so event dates in article prose
    # cannot be mistaken for the publication date.
    date_node = soup.find(
        lambda tag: (
            tag.name in {"time", "span", "p", "div"}
            and any(
                re.search(r"(?:publish|article|news|date|time)", str(value), re.IGNORECASE)
                for value in [tag.get("class", []), tag.get("id", "")]
            )
        )
    )
    if date_node:
        text = date_node.get_text(" ", strip=True)
        match = re.search(
            r"(?<!\d)(20\d{2})[./年-]\s*(\d{1,2})[./月-]\s*(\d{1,2})日?",
            text,
        )
        if match:
            return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"

    # A few official templates place the publication stamp immediately before
    # the article headline but give it an opaque generated CSS class. Accept an
    # exact date token only in that heading-adjacent region, never from body copy.
    headline = soup.find("h1")
    if headline:
        for node in headline.find_all_previous(["p", "span", "div", "time"])[:12]:
            text = node.get_text(" ", strip=True)
            match = re.fullmatch(
                r"(?:20\d{2}[./年-]\s*\d{1,2}[./月-]\s*\d{1,2}日?)",
                text,
            )
            if match:
                parts = re.search(r"(20\d{2})[./年-]\s*(\d{1,2})[./月-]\s*(\d{1,2})", text)
                if parts:
                    return (
                        f"{int(parts.group(1)):04d}-{int(parts.group(2)):02d}-"
                        f"{int(parts.group(3)):02d}"
                    )
    return None


def _recal_event_dates_from_html(
    soup: BeautifulSoup, source_id: str
) -> tuple[str | None, str | None, str | None]:
    """Read a RE:CAL detail page's Schema.org event period, when it matches h1."""
    if source_id not in {"recal_kr", "recal_music"}:
        return None, None, None

    heading = soup.select_one("main h1, h1")
    heading_text = (
        re.sub(r"[^\w]+", "", heading.get_text(" ", strip=True)).casefold()
        if heading
        else ""
    )
    if not heading_text:
        return None, None, None

    def walk(value: object):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from walk(child)
        elif isinstance(value, list):
            for child in value:
                yield from walk(child)

    matches: dict[tuple[str | None, str | None], str] = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            records = walk(json.loads(raw))
            for record in records:
                if not isinstance(record, dict):
                    continue
                raw_type = record.get("@type")
                types = raw_type if isinstance(raw_type, list) else [raw_type]
                if not any(
                    str(item).rsplit("/", 1)[-1].casefold() == "event"
                    for item in types
                ):
                    continue
                name = str(record.get("name") or "")
                normalized_name = re.sub(r"[^\w]+", "", name).casefold()
                if not normalized_name or normalized_name != heading_text:
                    continue
                start_value = str(record.get("startDate") or "")
                end_value = str(record.get("endDate") or "")
                if not start_value and not end_value:
                    continue
                try:
                    for value in (start_value, end_value):
                        if value:
                            datetime.fromisoformat(value)
                except ValueError:
                    continue
                if start_value and end_value and schedule_end_precedes_start(start_value, end_value):
                    continue
                labels = [f"{key}={value}" for key, value in (("startDate", start_value), ("endDate", end_value)) if value]
                matches[(start_value or None, end_value or None)] = f"Schema.org Event '{name}': {', '.join(labels)}"
        except (json.JSONDecodeError, TypeError, ValueError):
            continue

    if len(matches) != 1:
        return None, None, None
    (start_date, end_date), evidence = next(iter(matches.items()))
    return start_date, end_date, evidence


def _anime_hack_screening_report(
    soup: BeautifulSoup, title: str, published_at: str | None,
) -> dict[str, str] | None:
    """Read the occurrence of a completed screening from this publisher's own lead."""
    body = soup.select_one(".articleContainer .newsDetailBox")
    if not body or not published_at:
        return None
    paragraphs = [p.get_text("", strip=True) for p in body.find_all("p", recursive=False)]
    lead = paragraphs[0].split("。", 1)[0] if paragraphs else ""
    dated = list(re.finditer(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日[にの]", lead))
    if len(dated) != 1 or re.search(r"昨年|一昨年|前年|かつて|年前|当時|振り返", lead):
        return None
    match = dated[0]
    follow = lead[match.end():]
    recap = (
        "一挙上映" in title and "登壇" in title
        and match[0].endswith("日に")
        and re.match(r"[^、。]{0,40}(?:シネマズ|映画館|劇場|ホール|会館)[^、。]{0,15}で、", follow)
        and re.search(r"一挙上映[^。]{0,30}イベントが開催された$", follow)
    ) or (
        "特集上映" in title and "語" in title
        and match[0].endswith("日の")
        and re.match(r"オールナイト上映[^。]{0,80}に[^。]{0,30}が登壇し、[^。]{0,100}語った$", follow)
    )
    if not recap:
        return None
    # Require day and month in the event clause itself. An omitted year can
    # refer to this month's report, never to an assumed prior season/year.
    published = date.fromisoformat(published_at[:10])
    if not match[1] and int(match[2]) != published.month:
        return None
    try:
        occurred = date(int(match[1] or published.year), int(match[2]), int(match[3]))
    except ValueError:
        return None
    if occurred >= published:
        return None
    article = title + "\n" + body.get_text("", strip=True)
    # A report can also announce a repeat or another session. Leave mixed
    # articles with the normal schedule resolver rather than expiring them.
    if re.search(
        r"再上映|追加上映|アンコール上映|巡回上映|再開催|追加公演|上映中|毎週|連日|"
        r"次回.{0,20}(?:上映|イベント)|(?:再度|再び)[^。]{0,20}上映|"
        r"(?:上映|イベント|舞台挨拶|登壇|開催)[^。]{0,25}(?:予定|決定|開催する|開催される)|"
        r"(?:来月|来週|翌週|今後|次は)[^。]{0,24}(?:上映|開催予定)",
        article,
    ):
        return None
    if "開催中" in article:
        festival = re.search(r"開催中の(?:第\d+回)?「([^」]+(?:フェスティバル|映画祭))」", lead)
        if not festival or article.count("開催中") != 1 or not re.search(
            re.escape(festival[1]) + rf"」(?:（通称[^）]{{1,24}}）)?は、{published.month}月{published.day}日まで[^。]{{0,35}}開催",
            article,
        ):
            return None
    # Other dated actions after the report can indicate a new session even
    # when the publisher omits an announcement verb.
    for other in re.finditer(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日", article):
        try:
            other_day = date(int(other[1] or published.year), int(other[2]), int(other[3]))
        except ValueError:
            return None
        if other_day > published or (not other[1] and other_day.month != published.month):
            return None
    return {"occurred_on": occurred.isoformat(), "quote": lead}


class PageOutboundLink(BaseModel):
    url: HttpUrl
    text: str = ""


class PageLinkCandidate(BaseModel):
    """A statically discovered CTA destination that still needs target verification."""

    url: HttpUrl
    label: str = ""
    surrounding_context: str = ""
    discovery_method: str
    status: str = "needs_target_review"
    target_page_title: str = ""
    target_operator: str = ""
    target_excerpt: str = ""
    target_work_match: bool | None = None
    link_classification: str = "unverified"
    link_classification_method: str = "pending"
    link_classification_confidence: float = Field(default=0.0, ge=0, le=1)
    link_classification_evidence: list[str] = Field(default_factory=list)
    link_relationship_type: str = "uncertain"
    target_detail_links: list[PageOutboundLink] = Field(default_factory=list)
    target_fetch_note: str = ""


class PageLinkedEvidence(BaseModel):
    """A bounded, same-work detail page reached through a statically found CTA."""

    url: HttpUrl
    title: str
    linked_from_url: HttpUrl
    link_label: str = ""
    link_discovery_method: str = ""
    link_relationship: str = "cta_target"
    target_work_match: bool = False
    link_classification: str = "unverified"
    link_classification_method: str = "pending"
    link_classification_confidence: float = Field(default=0.0, ge=0, le=1)
    link_classification_evidence: list[str] = Field(default_factory=list)
    link_relationship_type: str = "uncertain"
    publisher: str = ""
    published_at: str | None = None
    text: str = ""
    image_urls: list[HttpUrl] = Field(default_factory=list)
    image_alt_text: dict[str, str] = Field(default_factory=dict)
    redistribution_notice: str = ""


class ImageCollectionExclusion(BaseModel):
    """Audit record for images omitted because the page explicitly forbids reuse."""

    page_url: HttpUrl
    notice_text: str
    image_urls: list[HttpUrl]
    reason: str = "explicit_no_redistribution_notice"


class SourcePageCapture(BaseModel):
    source_id: str
    title: str
    url: HttpUrl
    fetched_at: str
    published_at: str | None = None
    product_schedule: dict[str, str] = Field(default_factory=dict)
    event_start: str | None = None
    event_end: str | None = None
    event_date_evidence: str | None = None
    event_scope: str | None = None
    completed_screening: dict[str, str] | None = None
    source_article_text: str | None = None
    main_text: str = ""
    episode_synopsis: str = ""
    text: str
    image_urls: list[HttpUrl]
    image_alt_text: dict[str, str] = Field(default_factory=dict)
    image_source_pages: dict[str, str] = Field(default_factory=dict)
    image_source_titles: dict[str, str] = Field(default_factory=dict)
    image_asset_kinds: dict[str, str] = Field(default_factory=dict)
    image_depicted_entities: dict[str, list[str]] = Field(default_factory=dict)
    outbound_links: list[PageOutboundLink] = Field(default_factory=list)
    link_candidates: list[PageLinkCandidate] = Field(default_factory=list)
    link_review_usage: list[dict] = Field(default_factory=list)
    linked_page_evidence: list[PageLinkedEvidence] = Field(default_factory=list)
    image_exclusions: list[ImageCollectionExclusion] = Field(default_factory=list)
    product_photo_permissions: dict[str, period_images.ProductPhotoPermission] = Field(default_factory=dict)
    goods_subject: str | None = None
    goods_model_names: list[str] = Field(default_factory=list)
    verified_product_url: HttpUrl | None = None
    image_text_evidence: list[dict] = Field(default_factory=list)
    structured_work_references: list[StructuredWorkReference] = Field(default_factory=list)
    related_image_pages: list[HttpUrl] = Field(default_factory=list)
    excerpt_truncated: bool = False
    status: str = "unverified_capture"


_CTA_STRONG_RE = re.compile(
    r"official|officialSite|official_site|openSite|siteLink|specialSite|"
    r"공식|작품\s*사이트|프로그램\s*사이트|특설\s*사이트|홈페이지|"
    r"公式|作品サイト|番組サイト|特設サイト",
    re.IGNORECASE,
)
_CTA_GENERIC_RE = re.compile(
    r"\bmore\b|\bdetails\b|\bopen\b|자세히|상세|詳しく|詳細|"
    r"click|\bview\b|\bwebsite\b",
    re.IGNORECASE,
)
_CTA_CONTEXT_RE = re.compile(
    r"official|site|website|公式|공식|작품\s*사이트|프로그램\s*사이트|"
    r"특설\s*사이트|홈페이지|작품\s*정보|프로그램\s*정보|主催|주최|주관",
    re.IGNORECASE,
)
_STATIC_HTTPS_RE = re.compile(r"https://[^\s\"'<>\\]+", re.IGNORECASE)
_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
_REDISTRIBUTION_NOTICE_RE = re.compile(
    r"무단\s*(?:전재|복제|배포|재배포|사용|도용)\s*(?:및\s*)?(?:재배포\s*)?금지|"
    r"재배포\s*금지|무단\s*전재|무단\s*복제|무단\s*배포|무단\s*사용\s*금지|"
    r"転載禁止|再配布禁止|無断転載|無断転用|無断複製|無断配布|無断使用禁止|"
    r"転載は禁止|再利用禁止|(?:재사용|전재|이미지\s*사용)\s*(?:을\s*)?금지|"
    r"no\s+(?:unauthori[sz]ed\s+)?(?:reproduction|redistribution|reuse|reposting)\b|"
    r"(?:reproduction|redistribution|reuse|reposting)\s+(?:is\s+)?(?:prohibited|forbidden|not permitted)\b|"
    r"(?:may|must)\s+not\s+be\s+(?:reproduced|redistributed|reused|reposted)\b",
    re.IGNORECASE,
)


def _script_function_body(script: str, function_name: str) -> str | None:
    """Return one named JavaScript function body without evaluating the script."""
    match = re.search(
        rf"(?:function\s+{re.escape(function_name)}\s*\([^)]*\)|"
        rf"(?:const|let|var)\s+{re.escape(function_name)}\s*=\s*\([^)]*\)\s*=>)\s*\{{",
        script,
    )
    if not match:
        return None
    start = script.find("{", match.start())
    depth = 0
    quote: str | None = None
    escaped = False
    for index in range(start, len(script)):
        char = script[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"', "`"}:
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return script[start : index + 1]
    return None


def _script_function_static_urls(script: str, function_name: str) -> list[str]:
    """Resolve literal URL variables referenced by a handler without running JS."""
    body = _script_function_body(script, function_name)
    if not body:
        return []
    urls = list(_STATIC_HTTPS_RE.findall(body))
    identifiers = set(re.findall(r"\b[A-Za-z_$][\w$]*\b", body))
    for identifier in identifiers:
        assignment = re.compile(
            rf"(?:\b(?:var|let|const)\s+)?\b{re.escape(identifier)}\s*=\s*(['\"])(.*?)\1",
            re.DOTALL,
        )
        for match in assignment.finditer(script):
            value = match.group(2).strip().replace("\\/", "/").replace("\\u0026", "&")
            if value.startswith(("https://", "/", "./", "../")):
                urls.append(value)
    return list(dict.fromkeys(urls))


def _static_detail_page_links(
    soup: BeautifulSoup, page_url: str
) -> list[PageOutboundLink]:
    """Find a few clearly editorial detail links on a linked work site."""
    base = urlparse(page_url)
    base_host = (base.hostname or "").lower().removeprefix("www.").rstrip(".")
    sensitive_query_keys = {
        "token", "access_token", "auth", "authorization", "session", "sessionid",
        "csrf", "email", "user", "account", "code", "state",
    }
    article_path = re.compile(
        r"/(?:news|topics?|events?|information|info|articles?|press|releases?|"
        r"campaigns?|updates?|interviews?|goods|products?)(?:/|$)",
        re.IGNORECASE,
    )
    date_signal = re.compile(
        r"20\d{2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{1,2}|"
        r"20\d{2}\s*\u5e74\s*\d{1,2}\s*\u6708|"
        r"\d{1,2}\s*\u6708\s*\d{1,2}\s*\u65e5"
    )
    found: dict[str, PageOutboundLink] = {}
    for anchor in soup.select("a[href]"):
        raw_href = str(anchor.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "mailto:", "javascript:")):
            continue
        absolute = urljoin(page_url, raw_href)
        parsed = urlparse(absolute)
        host = (parsed.hostname or "").lower().removeprefix("www.").rstrip(".")
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username
            or parsed.password
            or host != base_host
            or parsed.path.rstrip("/") == base.path.rstrip("/")
            or {key.casefold() for key in parse_qs(parsed.query)} & sensitive_query_keys
        ):
            continue
        label = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
        if len(label) < 10 or not (article_path.search(parsed.path) or date_signal.search(label)):
            continue
        found.setdefault(absolute, PageOutboundLink(url=absolute, text=label[:300]))
    return list(found.values())[:3]


def _static_cta_link_candidates(
    soup: BeautifulSoup, page_url: str
) -> list[PageLinkCandidate]:
    """Extract likely site-button destinations from literal markup/JS only."""
    scripts = [script.get_text() for script in soup.find_all("script") if script.get_text()]
    found: dict[str, PageLinkCandidate] = {}
    elements = soup.select(
        "a, button, [role='button'], input[type='button'], input[type='image']"
    )
    for element in elements:
        image = element if element.name == "img" else element.find("img")
        label = " ".join(
            part.strip()
            for part in (
                element.get_text(" ", strip=True),
                str(element.get("aria-label") or ""),
                str(element.get("title") or ""),
                str(element.get("alt") or ""),
                str(image.get("alt") or "") if image else "",
            )
            if part and part.strip()
        )
        if re.search(
            r"youtube|instagram|twitter|facebook|tiktok|social|公式アカウント|official\s+account",
            label,
            re.IGNORECASE,
        ):
            continue
        attrs = " ".join(
            str(element.get(key) or "")
            for key in ("href", "onclick", "data-href", "data-url", "data-target")
        )
        context_node = element.parent
        context = re.sub(
            r"\s+", " ", context_node.get_text(" ", strip=True) if context_node else ""
        )[:500]
        if not _CTA_STRONG_RE.search(label) and not _CTA_STRONG_RE.search(attrs) and not (
            _CTA_GENERIC_RE.search(label) and _CTA_CONTEXT_RE.search(context)
        ):
            continue
        script_scope = ""
        raw_urls: list[str] = []
        handler_names = re.findall(r"\b([A-Za-z_$][\w$]*)\s*\(", attrs)
        for script in scripts:
            for function_name in handler_names:
                static_urls = _script_function_static_urls(script, function_name)
                if static_urls:
                    script_scope += "\n" + "\n".join(static_urls)
                    raw_urls.extend(static_urls)

        for key in ("href", "data-href", "data-url", "data-target"):
            raw = str(element.get(key) or "").strip()
            if raw and not raw.lower().startswith("javascript:"):
                raw_urls.append(raw)
        literal_sources = [attrs, script_scope]
        for literal_source in literal_sources:
            normalized_source = literal_source.replace("\\/", "/").replace("\\u0026", "&")
            for raw_url in _STATIC_HTTPS_RE.findall(normalized_source):
                raw_urls.append(raw_url)
        for raw_url in dict.fromkeys(raw_urls):
            normalized = raw_url.replace("\\/", "/").replace("\\u0026", "&").strip()
            if normalized.lower().startswith(("javascript:", "data:", "mailto:")):
                continue
            cleaned = urljoin(page_url, normalized).rstrip(".,);]")
            parsed = urlparse(cleaned)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username:
                continue
            normalized_label = re.sub(r"\s+", " ", label)[:240]
            method = (
                "static_js_handler_literal"
                if normalized in script_scope
                else "static_markup_literal"
            )
            found.setdefault(
                cleaned,
                PageLinkCandidate(
                    url=cleaned,
                    label=normalized_label,
                    surrounding_context=context,
                    discovery_method=method,
                ),
            )
    return list(found.values())[:30]


def _redistribution_notice_text(soup: BeautifulSoup) -> str | None:
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    match = _REDISTRIBUTION_NOTICE_RE.search(text)
    if not match:
        return None
    start = max(0, match.start() - 100)
    end = min(len(text), match.end() + 100)
    return text[start:end][:300]


def _inspect_cta_targets(
    candidates: list[PageLinkCandidate],
    source: Source,
    timeout: float,
    *,
    context_title: str = "",
) -> list[PageLinkCandidate]:
    """Fetch bounded public HTTPS targets for review; never auto-approve them."""
    inspected: list[PageLinkCandidate] = []
    known_work_titles = [
        title.casefold()
        for title in (source.work_title_ko, source.work_title_original)
        if title and len(title.strip()) >= 2
    ]
    page_work_title = re.split(r"[|｜·:：]", context_title, maxsplit=1)[0].strip()
    page_work_title = re.sub(
        r"\s+(?:テレビ東京|アニメ公式|公式サイト|official site).*$",
        "",
        page_work_title,
        flags=re.IGNORECASE,
    ).strip()
    if len(page_work_title) >= 3:
        known_work_titles.append(page_work_title.casefold())
    for candidate in candidates[:5]:
        parsed = urlparse(str(candidate.url))
        host = (parsed.hostname or "").lower().rstrip(".")
        query_keys = {key.casefold() for key in parse_qs(parsed.query)}
        if parsed.username or parsed.password or query_keys & {
            "token", "access_token", "auth", "authorization", "session", "sessionid",
            "csrf", "email", "user", "account", "code", "state",
        }:
            candidate.target_fetch_note = "민감한 URL 정보가 있어 목적지 페이지를 열지 않음."
            inspected.append(candidate)
            continue
        try:
            target_source = source.model_copy(update={"allowed_asset_hosts": [host]})
            html, final_url = _get_html(str(candidate.url), target_source, timeout)
            target_soup = BeautifulSoup(html, "html.parser")
            title = _page_title(target_soup)
            operator_tag = target_soup.find("meta", attrs={"property": "og:site_name"})
            operator = str(operator_tag.get("content") or "").strip() if operator_tag else ""
            if not operator:
                operator_tag = target_soup.find("meta", attrs={"name": "publisher"})
                operator = str(operator_tag.get("content") or "").strip() if operator_tag else host
            excerpt = _extract_article_text(html, final_url, target_soup)[:800]
            target_text = f"{title}\n{operator}\n{excerpt}".casefold()
            matched = any(work_title in target_text for work_title in known_work_titles)
            candidate.target_page_title = title[:300]
            candidate.target_operator = operator[:200]
            candidate.target_excerpt = excerpt
            candidate.target_work_match = matched if known_work_titles else None
            if matched:
                candidate.target_detail_links = _static_detail_page_links(
                    target_soup, final_url
                )
            candidate.target_fetch_note = (
                "목적지 HTML 확인 완료. 공식 여부는 운영 주체·작품·링크 문맥을 함께 검토해야 함."
            )
            candidate.status = "needs_manual_review"
        except (ValueError, httpx.HTTPError) as exc:
            candidate.target_fetch_note = (
                f"???????: {type(exc).__name__}: {str(exc)[:180]}"
            )
        inspected.append(candidate)
    inspected.extend(candidates[5:])
    return inspected


def _follow_cta_detail_pages(
    candidates: list[PageLinkCandidate],
    source: Source,
    timeout: float,
    *,
    max_pages: int = 3,
    content_type: str | None = None,
) -> tuple[list[PageLinkedEvidence], list[ImageCollectionExclusion]]:
    """Follow bounded same-site detail links from work-matched CTA pages."""
    captures: list[PageLinkedEvidence] = []
    exclusions: list[ImageCollectionExclusion] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate.target_work_match is not True:
            continue
        target_host = (urlparse(str(candidate.url)).hostname or "").lower().rstrip(".")
        for link in candidate.target_detail_links:
            if len(captures) >= max_pages:
                return captures, exclusions
            detail_url = str(link.url)
            if detail_url in seen:
                continue
            seen.add(detail_url)
            detail_host = (urlparse(detail_url).hostname or "").lower().rstrip(".")
            if not (
                detail_host == target_host
                or detail_host.endswith(f".{target_host}")
                or target_host.endswith(f".{detail_host}")
            ):
                continue
            detail_source = source.model_copy(
                update={"allowed_asset_hosts": list({target_host, detail_host})}
            )
            try:
                html, final_url = _get_html(detail_url, detail_source, timeout)
            except (ValueError, httpx.HTTPError):
                continue
            soup = BeautifulSoup(html, "html.parser")
            title = _page_title(soup) or link.text
            notice = _redistribution_notice_text(soup) or ""
            text = _extract_article_text(html, final_url, soup)
            detail_image_urls, image_alt = _image_candidates(soup, final_url)
            image_urls = [] if notice else detail_image_urls
            if notice and detail_image_urls:
                exclusions.append(
                    ImageCollectionExclusion(
                        page_url=final_url,
                        notice_text=notice,
                        image_urls=[HttpUrl(item) for item in detail_image_urls[:MAX_IMAGE_URLS]],
                    )
                )
            captures.append(
                PageLinkedEvidence(
                    url=final_url,
                    title=title[:300],
                    linked_from_url=candidate.url,
                    link_label=link.text[:300],
                    link_discovery_method="same_site_article_link",
                    link_relationship="same_site_detail",
                    target_work_match=True,
                link_classification=(
                    "official_verified"
                    if candidate.link_classification == "official_verified"
                    else "related_page"
                ),
                link_classification_method="inherited_same_site_parent",
                link_classification_confidence=candidate.link_classification_confidence,
                link_classification_evidence=list(candidate.link_classification_evidence),
                link_relationship_type="editorial_article",
                    publisher=(urlparse(final_url).hostname or "").lower(),
                    published_at=_published_date_from_html(soup, final_url, content_type=content_type),
                    text=text[:4_000],
                    image_urls=[HttpUrl(item) for item in image_urls[:MAX_IMAGE_URLS]],
                    image_alt_text={
                        item: image_alt[item]
                        for item in image_urls[:MAX_IMAGE_URLS]
                        if item in image_alt
                    },
                    redistribution_notice=notice,
                )
            )
    return captures, exclusions


def _article_outbound_links(
    soup: BeautifulSoup, page_url: str, source_id: str | None = None
) -> list[PageOutboundLink]:
    """Capture external links only from an explicit article body for provenance routing."""
    scope = None
    parsed_page = urlparse(page_url)
    if (
        (parsed_page.hostname or "").lower() == "onnada.com"
        and re.fullmatch(r"/character/\d+/?", parsed_page.path, re.IGNORECASE)
    ):
        # The profile page itself is the factual source; retain its NamuWiki
        # cross-reference as a separately attributable secondary link.
        links: list[PageOutboundLink] = []
        seen: set[str] = set()
        for anchor in soup.select('main a[href], [role="main"] a[href], a[href]'):
            absolute = urljoin(page_url, str(anchor.get("href") or ""))
            parsed = urlparse(absolute)
            if (
                parsed.scheme != "https"
                or (parsed.hostname or "").lower().removeprefix("www.") != "namu.wiki"
                or absolute in seen
            ):
                continue
            seen.add(absolute)
            links.append(
                PageOutboundLink(
                    url=absolute,
                    text=re.sub(r"\s+", " ", anchor.get_text(" ", strip=True))[:200]
                    or "나무위키 참고 링크",
                )
            )
        return links[:10]
    for selector in (
        '[itemprop="articleBody"]',
        ".news_detail_cont",
        ".entry-content",
        ".post-content",
        ".article-content",
        ".article-body",
        "article",
    ):
        scope = soup.select_one(selector)
        if scope:
            break
    if scope is None and source_id in {"recal_kr", "recal_music"}:
        # RE:CAL renders event records in a Next.js <main> tree rather than an
        # article element. Keep only explicitly labelled organizer/source links.
        scope = soup.select_one("main")
    if scope is None:
        return []

    page_host = (urlparse(page_url).hostname or "").lower().rstrip(".")
    links: list[PageOutboundLink] = []
    seen: set[str] = set()
    for anchor in scope.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        link_text = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True))
        if source_id in {"recal_kr", "recal_music"} and not re.search(
            r"official|공식|출처|주최|주관|공지|안내|홈페이지|사이트|예매|티켓|신청|예약|"
            r"상세|자세히|이벤트 정보|homepage|ticket|reservation|organizer|主催|公式|詳細",
            link_text,
            re.I,
        ):
            continue
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        absolute = urljoin(page_url, href)
        parsed = urlparse(absolute)
        host = (parsed.hostname or "").lower().rstrip(".")
        sensitive_query_keys = {
            "token", "access_token", "auth", "authorization", "session", "sessionid",
            "csrf", "email", "user", "account", "code", "state",
        }
        query_keys = {key.casefold() for key in parse_qs(parsed.query)}
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username
            or parsed.password
            or host == page_host
            or query_keys & sensitive_query_keys
            or absolute in seen
        ):
            continue
        seen.add(absolute)
        links.append(
            PageOutboundLink(
                url=absolute,
                text=link_text[:200],
            )
        )
        if len(links) >= 100:
            break
    return links


def _approved_hosts(source: Source) -> set[str]:
    return {
        (urlparse(str(source.url)).hostname or "").lower().rstrip("."),
        *[host.lower().rstrip(".") for host in source.allowed_asset_hosts],
    }


def _episode_synopsis(soup: BeautifulSoup) -> str:
    blocks = soup.select(
        "[itemtype$='/TVEpisode'] [itemprop='description'], "
        "main .story-text, main .story_text, article .story-text, main .synopsis, "
        ".storyDetail .storyDetail__text"
    )
    texts = {block.get_text(" ", strip=True) for block in blocks}
    return texts.pop() if len(texts) == 1 else ""


def _page_title(soup: BeautifulSoup) -> str:
    for selector in ({"property": "og:title"}, {"name": "twitter:title"}):
        tag = soup.find("meta", attrs=selector)
        if tag and tag.get("content"):
            return str(tag["content"]).strip()[:300]
    for heading in (soup.title, soup.select_one("article h1, main h1")):
        if heading and (title := heading.get_text(" ", strip=True)):
            return title[:300]
    return ""


def _daewon_article_metadata(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """Read the headline and publication date from Daewon Media's labelled detail row."""
    detail = soup.select_one(".detail-box .list01")
    if detail is None:
        return None, None
    text = re.sub(r"\s+", " ", detail.get_text(" ", strip=True))
    match = re.search(
        r"\uC81C\uBAA9\s*(.*?)\s*\uB0A0\uC9DC\s*(20\d{2}-\d{2}-\d{2})",
        text,
    )
    if not match:
        return None, None
    headline = match.group(1).strip(" :：")
    return (headline or None), match.group(2)


def _aniplus_exhibition_title(soup: BeautifulSoup, page_url: str) -> str | None:
    """Read the public exhibition title embedded in ANIPLUS's Next.js response."""
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None:
        return None
    try:
        payload = json.loads(script.string or script.get_text())
    except (json.JSONDecodeError, TypeError):
        return None
    page_props = payload.get("props", {}).get("pageProps", {})
    queries = page_props.get("dehydratedState", {}).get("queries", [])
    page_idx = urlparse(page_url).path.rstrip("/").rsplit("/", 1)[-1]
    for query in queries:
        query_key = query.get("queryKey", [])
        if not query_key or query_key[0] != "exhibition-list":
            continue
        for item in query.get("state", {}).get("data", {}).get("list", []):
            if str(item.get("idx")) == page_idx and item.get("title"):
                return str(item["title"]).strip()[:300]
    return None


def _animeanime_goods_work_tag(
    soup: BeautifulSoup, article_url: str, product_url: str,
) -> dict[str, str] | None:
    """Confirm a publisher topic against the article lead and verified product link."""
    if not product_url or not period_images.publisher_goods_article("anime_anime_goods", article_url):
        return None
    main = soup.select_one("main.thm-main")
    lead = main.select_one("article.arti-body > p") if main else None
    if not lead:
        return None
    subject = re.match(
        r"^(?:TV|テレビ)?アニメ\s*[『「]([^『「』」]+)[』」](?:より|から)[、,]",
        lead.get_text("", strip=True),
    )
    if not subject:
        return None
    name = subject[1].strip()
    if not any(
        urljoin(article_url, str(link["href"])) == product_url and name in link.get_text(" ", strip=True)
        for link in main.select("section.main-relation-link .relation-link-list a[href]")
    ):
        return None
    for tag in main.select("section.main-feature > .feature-group > h3.feature-title > a[href]"):
        url = urljoin(article_url, str(tag["href"]))
        parsed = urlparse(url)
        if (
            tag.get_text(" ", strip=True) == name
            and parsed.scheme == "https" and parsed.netloc == "animeanime.jp"
            and re.fullmatch(r"/special/\d+/recent/" + re.escape(name), unquote(parsed.path))
        ):
            return {"name": name, "url": url}
    return None


def _structured_work_references(
    soup: BeautifulSoup, *, article_url: str = "", verified_product_url: str = "",
) -> list[StructuredWorkReference]:
    """Read explicit work labels from publisher metadata."""
    references: list[StructuredWorkReference] = []
    seen: set[tuple[str, str, str]] = set()

    def add(relation: str, value: object) -> None:
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, str):
                name, url = item.strip(), None
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("alternateName") or "").strip()
                url_value = item.get("url") or item.get("@id")
                url = str(url_value).strip() if isinstance(url_value, str) else None
            else:
                continue
            if not name:
                continue
            key = (relation, name.casefold(), url or "")
            if key in seen:
                continue
            seen.add(key)
            try:
                references.append(
                    StructuredWorkReference(relation=relation, name=name[:500], url=url)
                )
            except ValueError:
                references.append(
                    StructuredWorkReference(relation=relation, name=name[:500])
                )

    def visit(value: object) -> None:
        if isinstance(value, dict):
            for key in ("about", "mentions"):
                if key in value:
                    add("about" if key == "about" else "mention", value[key])
            # JSON-LD commonly wraps article objects in @graph. Walk nested
            # containers only; names outside about/mentions are not work signals.
            for key, child in value.items():
                if key in {"@graph", "@included"}:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            visit(json.loads(raw))
        except (json.JSONDecodeError, TypeError):
            continue

    for node in soup.select('[itemprop="about"], [itemprop="mentions"]'):
        relation = "about" if node.get("itemprop") == "about" else "mention"
        name = str(node.get("content") or node.get_text(" ", strip=True)).strip()
        url = str(node.get("href") or node.get("resource") or "").strip() or None
        if name:
            add(relation, {"name": name, "url": url} if url else name)
    if tag := _animeanime_goods_work_tag(soup, article_url, verified_product_url):
        add("about", tag)
    return references[:40]


def _is_decorative_image_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    filename = path.rsplit("/", maxsplit=1)[-1]
    return (
        period_images.is_placeholder_image_url(url)
        or path.endswith(".svg")
        or path.startswith("/assets/images/common/")
        or any(
            token in filename
            for token in (
                "logo",
                "icon",
                "favicon",
                "search",
                "btn_menu",
                "site-image",
                "shop_aniplus",
            )
        )
    )


def _validate_url(url: str, source: Source) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("수집 URL은 HTTPS여야 합니다.")
    host = parsed.hostname.lower().rstrip(".")
    if not any(
        host == allowed or host.endswith(f".{allowed}") for allowed in _approved_hosts(source)
    ):
        raise ValueError(f"등록된 출처 도메인 밖의 URL입니다: {host}")
    try:
        addresses = {entry[4][0] for entry in socket.getaddrinfo(host, parsed.port or 443)}
    except socket.gaierror as exc:
        raise ValueError(f"출처 주소를 확인할 수 없습니다: {host}") from exc
    non_public = any(
        not ipaddress.ip_address(address.split("%", 1)[0]).is_global for address in addresses
    )
    if not addresses or non_public:
        raise ValueError("내부 네트워크 주소로 연결되는 출처는 수집할 수 없습니다.")


def _get_html(url: str, source: Source, timeout: float) -> tuple[str, str]:
    headers = {"User-Agent": "me-nu-content-agent/0.3 (+approved-source collector)"}
    with httpx.Client(timeout=timeout, follow_redirects=False, headers=headers) as client:
        current_url = url
        for _ in range(4):
            _validate_url(current_url, source)
            _check_robots(client, current_url, source)
            pace_host(current_url, source.min_interval_seconds)
            with client.stream("GET", current_url) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("출처 페이지의 리다이렉트 주소가 비어 있습니다.")
                    current_url = _secure_redirect_target(current_url, location)
                    continue
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
                    raise ValueError(f"HTML 페이지가 아닙니다: {content_type or 'unknown'}")
                length = response.headers.get("content-length")
                if length and int(length) > MAX_PAGE_BYTES:
                    raise ValueError("페이지가 5MB 제한을 초과합니다.")
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_PAGE_BYTES:
                        raise ValueError("페이지가 5MB 제한을 초과합니다.")
                    chunks.append(chunk)
                encoding = response.encoding or "utf-8"
                return b"".join(chunks).decode(encoding, errors="replace"), current_url
    raise ValueError("페이지 리다이렉트 횟수가 제한을 초과했습니다.")


def _get_html_with_client(
    client: httpx.Client,
    url: str,
    source: Source,
    timeout: float,
    robots_cache: dict[str, RobotFileParser | None],
) -> tuple[str, str]:
    """Fetch bounded HTML with a shared client and per-run robots policy cache."""
    current_url = url
    for _ in range(4):
        _validate_url(current_url, source)
        parsed = urlparse(current_url)
        origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        robots_url = f"{origin}/robots.txt"
        _validate_url(robots_url, source)
        if origin not in robots_cache:
            try:
                pace_host(robots_url, source.min_interval_seconds)
                with client.stream("GET", robots_url, follow_redirects=False) as response:
                    if response.status_code in {404, 410}:
                        robots_cache[origin] = None
                    else:
                        response.raise_for_status()
                        chunks: list[bytes] = []
                        size = 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > MAX_ROBOTS_BYTES:
                                raise ValueError("robots.txt exceeds the 256KB safety limit")
                            chunks.append(chunk)
                        parser = RobotFileParser(robots_url)
                        parser.parse(
                            b"".join(chunks).decode("utf-8", errors="replace").splitlines()
                        )
                        robots_cache[origin] = parser
            except httpx.HTTPError as exc:
                raise ValueError(f"Could not read robots.txt for {origin}: {exc}") from exc
        robots_parser = robots_cache[origin]
        if robots_parser is not None and not robots_parser.can_fetch(
            "me-nu-content-agent", current_url
        ):
            raise ValueError(f"robots.txt disallows collection of {current_url}")

        pace_host(current_url, source.min_interval_seconds)
        with client.stream("GET", current_url, timeout=timeout, follow_redirects=False) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("Source page redirect has no Location header")
                current_url = _secure_redirect_target(current_url, location)
                continue
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
                raise ValueError(f"Expected HTML, received {content_type or 'unknown'}")
            length = response.headers.get("content-length")
            if length and int(length) > MAX_PAGE_BYTES:
                raise ValueError("Source page exceeds the 5MB safety limit")
            chunks = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_PAGE_BYTES:
                    raise ValueError("Source page exceeds the 5MB safety limit")
                chunks.append(chunk)
            encoding = response.encoding or "utf-8"
            return b"".join(chunks).decode(encoding, errors="replace"), current_url
    raise ValueError("Source page exceeded the four-redirect limit")


def _secure_redirect_target(current_url: str, location: str) -> str:
    """Keep same-host canonical redirects on HTTPS without visiting HTTP."""
    target = urljoin(current_url, location)
    current = urlparse(current_url)
    redirected = urlparse(target)
    current_host = (current.hostname or "").lower().rstrip(".")
    redirected_host = (redirected.hostname or "").lower().rstrip(".")
    if (
        current.scheme == "https"
        and redirected.scheme == "http"
        and current_host
        and current_host == redirected_host
        and redirected.port in {None, 80}
    ):
        return redirected._replace(scheme="https", netloc=redirected.hostname).geturl()
    return target


def _check_robots(client: httpx.Client, url: str, source: Source) -> None:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    _validate_url(robots_url, source)
    try:
        pace_host(robots_url, source.min_interval_seconds)
        with client.stream("GET", robots_url) as response:
            if response.status_code in {404, 410}:
                return
            if response.status_code != 200:
                raise ValueError(f"robots.txt 확인 실패: HTTP {response.status_code}")
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_ROBOTS_BYTES:
                    raise ValueError("robots.txt가 256KB 제한을 초과합니다.")
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise ValueError(f"robots.txt를 확인할 수 없어 수집을 중단했습니다: {exc}") from exc
    parser = RobotFileParser(robots_url)
    parser.parse(b"".join(chunks).decode("utf-8", errors="replace").splitlines())
    if not parser.can_fetch("me-nu-content-agent", url):
        raise ValueError("robots.txt에서 이 페이지 자동 수집을 허용하지 않습니다.")


def _adjacent_image_caption(tag, *, eeo: bool) -> str:
    figure = tag.find_parent("figure")
    if figure:
        photos = [image for image in figure.find_all("img") if not image.find_parent("noscript")]
        if len(photos) != 1:
            return ""
        caption = figure.find("figcaption", recursive=False)
        if caption:
            return caption.get_text(" ", strip=True)
    if eeo:
        # EEO places the item name directly before its photo, e.g. <p>▼マルチボウル</p>.
        previous = (figure or tag).find_previous_sibling()
        if previous and previous.name in {"h2", "h3", "h4"} and not previous.find("a"):
            heading = previous.get_text(" ", strip=True)
            # A labelled prize binds this one photograph to an item, unlike a section heading.
            if re.fullmatch(r"(?:[A-ZＡ-Ｚ]+賞|ラスト(?:ワン)?賞)\s*[:：]\s*.{1,100}", heading, re.I):
                return heading
        if previous and previous.name == "p" and not previous.find(["a", "img"]):
            match = re.fullmatch(r"▼\s*([^▼]{1,80})", previous.get_text(" ", strip=True))
            if match:
                return match.group(1).strip()
    return ""


def _image_candidates(soup: BeautifulSoup, page_url: str) -> tuple[list[str], dict[str, str]]:
    """Extract article visuals, not unrelated navigation or recommendation images."""
    if is_tamashii_product_url(page_url):
        return period_images.tamashii_product_photos(soup, page_url)
    if article_id := period_images.anime_hack_news(page_url):
        return period_images.anime_hack_photos(soup, article_id)
    if slug := anime_schedule.profile_slug(page_url):
        # Both the profile and the episode RSS link point to this one season.
        # The rest of the HTML includes sponsored CSS banners and other anime.
        for selector, attr in (("img#anime-poster", "src"), ("meta[property='og:image']", "content")):
            node = soup.select_one(selector)
            if node:
                url = urljoin(page_url, str(node.get(attr) or ""))
                if anime_schedule.is_profile_poster(url, slug):
                    return [url], {url: str(node["alt"])} if node.get("alt") else {}
        return [], {}
    scores: dict[str, int] = {}
    descriptions: dict[str, str] = {}
    scope = _article_content_scope(soup, page_url)
    parsed_page = urlparse(page_url)
    eeo = parsed_page.hostname == "eeo.today"

    scoped_images = scope.find_all("img")
    if (parsed_page.hostname or "").lower() == "recal.kr" and parsed_page.path.startswith(
        "/ko/e/"
    ):
        # RE:CAL keeps long event infographics in a separate "상세 이미지" panel,
        # outside the hero section used for ordinary page images. Include those
        # panel assets without sweeping in the site's unrelated recommendation rail.
        detail_labels = soup.find_all(
            string=re.compile(r"상세\s*이미지|detail\s*image", re.IGNORECASE)
        )
        for label in detail_labels:
            parent = label.parent
            for _ in range(5):
                if parent is None or parent.name in {"main", "body", "html"}:
                    break
                detail_images = parent.find_all("img")
                if detail_images:
                    for image_tag in detail_images:
                        if image_tag not in scoped_images:
                            scoped_images.append(image_tag)
                    break
                parent = parent.parent
    onnada_character = (
        (parsed_page.hostname or "").lower() == "onnada.com"
        and re.fullmatch(r"/character/(\d+)/?", parsed_page.path, re.IGNORECASE)
    )
    if onnada_character:
        character_id = re.fullmatch(r"/character/(\d+)/?", parsed_page.path).group(1)
        heading = soup.select_one("h1")
        character_name = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)) if heading else ""
        scoped_images = [
            tag
            for tag in scoped_images
            if any(
                "/character_image/"
                in urlparse(urljoin(page_url, str(tag.get(attribute) or ""))).path.casefold()
                for attribute in ("src", "data-src", "data-original", "data-lazy-src")
            )
        ]
    character_path = re.fullmatch(
        r"/character/([^/]+)/index\.html?", parsed_page.path, re.IGNORECASE
    )
    if (parsed_page.hostname or "").lower() == "one-piece.com" and character_path:
        # ONE PIECE character detail pages append a long recommendation rail
        # containing other crew members' portraits. Keep only art under this
        # character's own slug so unrelated characters cannot be selected for
        # the deck just because they are embedded in the same HTML document.
        slug_segment = f"/{character_path.group(1).casefold()}/"
        scoped_images = [
            tag
            for tag in scoped_images
            if slug_segment in urlparse(
                urljoin(page_url, str(tag.get("src") or tag.get("data-src") or ""))
            ).path.casefold()
        ]
    # Keep the article's social/hero image as an additional candidate even when
    # the body also contains images. Many publishers expose the original asset
    # only through Open Graph metadata.
    for tag in soup.find_all("meta", attrs={"property": "og:image"}):
        image_url = tag.get("content")
        if image_url:
            absolute_url = urljoin(page_url, str(image_url))
            if onnada_character and "/character_image/" not in urlparse(
                absolute_url
            ).path.casefold():
                continue
            if (
                (parsed_page.hostname or "").lower() == "recal.kr"
                and parsed_page.path.startswith("/ko/e/")
                and scoped_images
            ):
                # RE:CAL may use a shared fallback image as og:image. When the
                # event detail body has its own images, prefer those instead of
                # letting the shared social preview become every event's cover.
                body_image_urls = {
                    urljoin(
                        page_url,
                        str(image.get(attribute) or "").strip(),
                    )
                    for image in scoped_images
                    for attribute in (
                        "src", "data-src", "data-original", "data-lazy-src",
                        "data-original-src", "data-image", "data-echo", "data-actualsrc",
                    )
                    if image.get(attribute)
                }
                if absolute_url not in body_image_urls:
                    continue
            scores[absolute_url] = max(scores.get(absolute_url, 0), 100)
    for tag in scoped_images:
        if eeo and tag.find_parent(class_=re.compile(r"^(?:yarpp|rp4wp|banners[-_])")):
            continue
        if _is_linked_to_another_news_article(tag, page_url):
            continue
        declared_size = _positive_dimension(tag.get("width")) * _positive_dimension(
            tag.get("height")
        )
        base_score = min(40, int(declared_size**0.5 / 20))
        candidates = [
            tag.get(key)
            for key in (
                "src",
                "data-src",
                "data-src-img",
                "data-original",
                "data-lazy-src",
                "data-original-src",
                "data-image",
                "data-echo",
                "data-actualsrc",
            )
        ]
        for attribute in ("data-full", "data-large", "data-detail", "data-original-image"):
            value = tag.get(attribute)
            if value:
                candidates.append(value)
        image_anchor = tag.find_parent("a", href=True)
        if image_anchor:
            linked_asset = urljoin(page_url, str(image_anchor.get("href") or "").strip())
            if urlparse(linked_asset).path.casefold().endswith(_IMAGE_SUFFIXES):
                candidates.append(linked_asset)

        for srcset_key in ("srcset", "data-srcset"):
            best = _largest_srcset_candidate(tag.get(srcset_key))
            if best:
                candidates.append(best)
        picture = tag.find_parent("picture")
        if picture:
            for source_tag in picture.find_all("source"):
                best = _largest_srcset_candidate(
                    source_tag.get("srcset") or source_tag.get("data-srcset")
                )
                if best:
                    candidates.append(best)
        caption = _adjacent_image_caption(tag, eeo=eeo)
        description = caption or str(tag.get("alt") or tag.get("title") or "").strip()
        if caption:
            base_score += 45
        if onnada_character:
            identity = f"{character_name} (Onnada character ID {character_id})".strip()
            description = f"Character portrait: {identity}"
        for candidate in candidates:
            if not candidate:
                continue
            candidate_url, size_score = (
                candidate if isinstance(candidate, tuple) else (candidate, 0)
            )
            absolute_url = urljoin(page_url, str(candidate_url))
            parsed_candidate = urlparse(absolute_url)
            if parsed_candidate.scheme not in {"http", "https"}:
                continue
            path = urlparse(absolute_url).path.casefold()
            score = base_score + size_score
            if any(token in path for token in ("original", "large", "main", "visual", "kv")):
                score += 20
            if any(token in path for token in ("thumb", "small", "icon", "logo", "avatar")):
                score -= 25
            # Some official CMS pages expose only a small rendition in <img src>
            # (for example /w707), even though the same asset endpoint serves a
            # larger /w1200 rendition. Prefer that source-sized variant so cards
            # meet the 4x carousel output target without inventing/upscaling pixels.
            if re.search(r"/w\d+/?$", parsed_candidate.path, flags=re.IGNORECASE):
                larger_path = re.sub(
                    r"/w\d+/?$", "/w1200", parsed_candidate.path, flags=re.IGNORECASE
                )
                absolute_url = parsed_candidate._replace(path=larger_path).geturl()
                score += 5
            scores[absolute_url] = max(scores.get(absolute_url, 0), score)
            if description:
                descriptions[absolute_url] = description[:300]
    # Some publishers render article/gallery visuals as CSS backgrounds instead
    # of <img> tags. Collect those only from the selected article body.
    for tag in scope.select("[style]"):
        style = str(tag.get("style") or "")
        for raw_url in re.findall(r"url\((?:['\"])?(.*?)(?:['\"])?\)", style, re.IGNORECASE):
            absolute_url = urljoin(page_url, raw_url.strip())
            if onnada_character and "/character_image/" not in urlparse(
                absolute_url
            ).path.casefold():
                continue
            scores[absolute_url] = max(scores.get(absolute_url, 0), 20)
    # Apply the CMS rendition upgrade consistently to metadata/OG images too;
    # those can otherwise re-introduce a small duplicate before the article body
    # image with the larger URL is reached.
    normalized_scores: dict[str, int] = {}
    normalized_descriptions: dict[str, str] = {}
    for candidate, score in scores.items():
        parsed_candidate = urlparse(candidate)
        if re.search(r"/w\d+/?$", parsed_candidate.path, flags=re.IGNORECASE):
            candidate = parsed_candidate._replace(
                path=re.sub(r"/w\d+/?$", "/w1200", parsed_candidate.path, flags=re.IGNORECASE)
            ).geturl()
            score += 5
        normalized_scores[candidate] = max(normalized_scores.get(candidate, 0), score)
        if candidate in descriptions:
            normalized_descriptions[candidate] = descriptions[candidate]
    return (
        sorted(normalized_scores, key=lambda item: (-normalized_scores[item], item)),
        normalized_descriptions,
    )


def _is_linked_to_another_news_article(tag, page_url: str) -> bool:
    """Exclude related-news cards embedded inside otherwise valid article scopes."""
    anchor = tag.find_parent("a", href=True)
    if anchor is None:
        return False
    linked = urlparse(urljoin(page_url, str(anchor.get("href", ""))))
    current = urlparse(page_url)
    if (linked.hostname or "").lower() != (current.hostname or "").lower():
        return False
    linked_path = linked.path.rstrip("/").lower()
    current_path = current.path.rstrip("/").lower()
    dated_eeo_article = current.hostname == "eeo.today" and bool(
        re.fullmatch(r"/media/\d{4}/\d{1,2}/\d{1,2}/\d+", linked_path)
    )
    return (
        linked_path != current_path
        and ("/news/" in linked_path or dated_eeo_article)
        and not linked_path.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
    )


def _article_content_scope(soup: BeautifulSoup, page_url: str | None = None):
    """Prefer article-body containers over broad main/article wrappers with related content."""
    if page_url:
        parsed_page = urlparse(page_url)
        if parsed_page.hostname == "eeo.today":
            article_body = soup.select_one(".article_content")
            if article_body and article_body.find("img"):
                return article_body
        if (
            (parsed_page.hostname or "").lower() == "onnada.com"
            and re.fullmatch(r"/character/\d+/?", parsed_page.path, re.IGNORECASE)
        ):
            profile = soup.select_one("main, [role='main']")
            if profile:
                return profile
        if (
            (parsed_page.hostname or "").lower() == "toynews.kr"
            and parsed_page.path.startswith("/article/")
        ):
            view_content = soup.select_one("#viewConts, #subCtsGrp")
            if view_content:
                return view_content
        if (
            (parsed_page.hostname or "").lower() == "recal.kr"
            and parsed_page.path.startswith(("/ko/e/offline/", "/ko/e/music/"))
        ):
            headline = soup.find("h1")
            hero_section = headline.find_parent("section") if headline else None
            if hero_section and hero_section.find("img"):
                return hero_section
    for selector in (
        ".news_detail_cont",
        ".entry-content",
        ".post-content",
        ".article-content",
        ".article-body",
        "article",
        '[role="main"]',
        "main",
    ):
        candidate_scope = soup.select_one(selector)
        if candidate_scope and candidate_scope.find("img"):
            return candidate_scope
    return soup


def _extract_article_text(html: str, page_url: str, soup: BeautifulSoup) -> str:
    """Extract prose from a known article body when the precision parser returns nothing."""
    parsed_page = urlparse(page_url)
    if (
        (parsed_page.hostname or "").lower() == "onnada.com"
        and re.fullmatch(r"/character/\d+/?", parsed_page.path, re.IGNORECASE)
    ):
        scope = _article_content_scope(soup, page_url)
        body = BeautifulSoup(str(scope), "html.parser")
        for tag in body.select("script, style, noscript, iframe, nav, footer, aside, form, button"):
            tag.decompose()
        lines = [
            re.sub(r"\s+", " ", line).strip()
            for line in body.get_text(separator="\n", strip=True).splitlines()
        ]
        return "\n".join(line for line in lines if line)
    if (parsed_page.hostname or "").lower() == "toynews.kr" and parsed_page.path.startswith(
        "/article/"
    ):
        # These pages place the article in image panels and generic extraction can
        # mistake the site-wide weather strip for article facts.
        view_content = soup.select_one("#viewConts, #subCtsGrp")
        if view_content is not None:
            lines = [
                re.sub(r"\s+", " ", line).strip()
                for line in view_content.get_text(separator="\n", strip=True).splitlines()
            ]
            return "\n".join(line for line in lines if line)
    if (
        (parsed_page.hostname or "").lower() == "recal.kr"
        and parsed_page.path.startswith(("/ko/e/offline/", "/ko/e/music/"))
    ):
        # RE:CAL event detail pages render the useful schedule and venue as
        # cards beside the hero. The hero contains only the title (and image),
        # while a generic article extractor often returns almost nothing.
        main = soup.select_one("main, [role='main']")
        if main is not None:
            detail_grid = main.find(
                class_=lambda value: bool(
                    value
                    and any(
                        token.startswith("concert-module__") and "__grid2" in token
                        for token in (value if isinstance(value, list) else str(value).split())
                    )
                )
            )
            if detail_grid is not None:
                body = BeautifulSoup(str(detail_grid), "html.parser")
                for tag in body.select(
                    "script, style, noscript, iframe, nav, footer, aside, form, button"
                ):
                    tag.decompose()
                for node in body.find_all(
                    class_=lambda value: bool(
                        value
                        and any(
                            token.startswith("concert-module__")
                            and any(marker in token for marker in ("__side", "__same"))
                            for token in (value if isinstance(value, list) else str(value).split())
                        )
                    )
                ):
                    node.decompose()
                lines = [
                    re.sub(r"\s+", " ", line).strip()
                    for line in body.get_text(separator="\n", strip=True).splitlines()
                ]
                detail_text = "\n".join(line for line in lines if line)
                if len(detail_text) >= 40:
                    return detail_text
    extracted = (
        trafilatura.extract(
            html,
            url=page_url,
            include_comments=False,
            include_tables=True,
            favor_precision=True,
        )
        or ""
    )
    if extracted.strip():
        # Character indexes often encode their actual facts in linked cards
        # (name, birthday, affiliation, bounty, voice actor), which a prose
        # extractor treats as navigation and silently drops. Preserve only
        # same-site character-detail anchors that visibly include structured
        # profile fields; unrelated menus and bare links are excluded.
        parsed_page = urlparse(page_url)
        if (
            (parsed_page.hostname or "").lower() == "one-piece.com"
            and parsed_page.path.rstrip("/").lower() == "/story/index.html"
        ):
            arc_rows: list[str] = []
            seen_arcs: set[str] = set()
            for anchor in _article_content_scope(soup, page_url).select('a[href*="/story/"]'):
                href = urlparse(urljoin(page_url, str(anchor.get("href", ""))))
                row = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
                if (
                    (href.hostname or "").lower() != (parsed_page.hostname or "").lower()
                    or href.path.rstrip("/").lower() == parsed_page.path.rstrip("/").lower()
                    or len(row) < 12
                    or not re.search(r"原作.*\d+巻.*アニメ.*\d+話", row)
                    or row in seen_arcs
                ):
                    continue
                seen_arcs.add(row)
                arc_rows.append(row)
                if len(arc_rows) >= 50:
                    break
            if arc_rows:
                extracted = "\n".join(arc_rows)
        if re.search(r"/characters?/(?:index\.html)?/?$", parsed_page.path, re.IGNORECASE):
            profile_rows: list[str] = []
            seen_rows: set[str] = set()
            for anchor in _article_content_scope(soup, page_url).select('a[href*="/character/"]'):
                href = urlparse(urljoin(page_url, str(anchor.get("href", ""))))
                if (href.hostname or "").lower() != (parsed_page.hostname or "").lower():
                    continue
                if href.path.rstrip("/").lower() == parsed_page.path.rstrip("/").lower():
                    continue
                row = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
                if (
                    len(row) < 16
                    or len(row) > 500
                    or not re.search(r"懸賞金|誕生日|悪魔の実|声優|組織", row)
                    or row in seen_rows
                ):
                    continue
                seen_rows.add(row)
                profile_rows.append(row)
                if len(profile_rows) >= 60:
                    break
            if profile_rows:
                extracted = "\n".join(profile_rows)
        return extracted

    scope = _article_content_scope(soup, page_url)
    # Do not fall back to the whole document: that risks turning navigation,
    # recommendations, or site chrome into apparent article facts.
    if scope is soup:
        return ""
    body = BeautifulSoup(str(scope), "html.parser")
    for tag in body.select("script, style, noscript, iframe, nav, footer, aside, form, button"):
        tag.decompose()
    lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in body.get_text(separator="\n", strip=True).splitlines()
    ]
    return "\n".join(line for line in lines if line)


def _positive_dimension(value: object) -> int:
    try:
        return max(0, int(str(value).replace("px", "").strip()))
    except (ValueError, TypeError):
        return 0


def _srcset_width(descriptor: str) -> int:
    value = descriptor.strip().lower()
    try:
        return int(value[:-1]) if value.endswith("w") else int(float(value[:-1]) * 1000)
    except (ValueError, IndexError):
        return 0


def _largest_srcset_candidate(srcset: object) -> tuple[str, int] | None:
    entries = [item.strip().split() for item in str(srcset or "").split(",") if item.strip()]
    if not entries:
        return None
    # Save the best rendition for each image source instead of every
    # thumbnail/retina variant, avoiding duplicate resolutions in the asset pool.
    best = max(entries, key=lambda item: _srcset_width(item[-1] if len(item) > 1 else ""))
    return best[0], min(60, _srcset_width(best[-1] if len(best) > 1 else "") // 20)


def _related_image_page_candidates(soup: BeautifulSoup, page_url: str) -> list[str]:
    """Find a few same-site article/gallery pages; never follow off-domain links."""
    if anime_schedule.profile_slug(page_url):
        return []
    current = urlparse(page_url)
    allowed_hosts = {(current.hostname or "").lower().rstrip(".")}
    scored: dict[str, int] = {}
    for anchor in _article_content_scope(soup, page_url).select("a[href]"):
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        candidate = urljoin(page_url, href)
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme != "https"
            or not any(host == item or host.endswith(f".{item}") for item in allowed_hosts)
            or parsed.path == current.path
            or parsed.path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg"))
        ):
            continue
        path_and_text = f"{parsed.path} {anchor.get_text(' ', strip=True)}".casefold()
        score = 0
        if any(
            term in path_and_text
            for term in ("news", "article", "story", "event", "campaign", "goods", "gallery")
        ):
            score += 3
        if any(char.isdigit() for char in parsed.path):
            score += 1
        if len(anchor.get_text(" ", strip=True)) >= 5:
            score += 1
        if score:
            scored[candidate] = max(score, scored.get(candidate, 0))
    return [url for url, _ in sorted(scored.items(), key=lambda item: (-item[1], item[0]))][
        :MAX_RELATED_IMAGE_PAGES
    ]


def _campaign_event_section(
    soup: BeautifulSoup, page_url: str, *, published_at: str | None = None
) -> tuple[str, BeautifulSoup] | None:
    """Keep adjacent, independently dated campaign sections sharing one period."""
    article = _article_content_scope(soup, page_url)
    heading = re.compile(r"^(\d{1,2})[.．]\s*(?!\d)(\S.*)")
    first = next(
        (
            node
            for node in article.find_all(["p", "h2", "h3"])
            if re.match(r"^1[.．]\s*【(?:詳細|追加)】", node.get_text(" ", strip=True))
        ),
        None,
    )
    if first is None:
        return None
    section = [first]
    accepted, titles = [], []
    shared_dates = None
    for sibling in first.find_next_siblings():
        boundary = heading.match(sibling.get_text(" ", strip=True))
        if boundary is None:
            section.append(sibling)
            continue
        if int(boundary[1]) != len(titles) + 2:
            break
        section_text = "\n".join(node.get_text(" ", strip=True) for node in section)
        start, end, quote = event_period_from_text(section_text, published_at=published_at)
        if not quote or not re.search(r"配布期間|実施期間", quote):
            break
        if shared_dates and shared_dates != (start, end):
            break
        shared_dates = start, end
        titles.append(heading.match(section[0].get_text(" ", strip=True))[2])
        accepted.extend(section)
        section = [sibling]
    if not accepted:
        return None
    fragment = BeautifulSoup(
        "<article>" + "".join(map(str, accepted)) + "</article>", "html.parser"
    )
    return " / ".join(titles), fragment


def collect_official_page(
    source: Source,
    url: str,
    *,
    timeout: float = 20.0,
    expand_related_pages: bool = True,
    allow_discovery_page: bool = False,
    max_cta_detail_pages: int = 3,
    review_ambiguous_links: bool = False,
    content_type: str | None = None,
) -> SourcePageCapture:
    """Read one approved page; discovery pages are link-resolution context only."""
    if (
        source.status != "active"
        or source.role not in {"primary", "editorial", "reference"}
        and not (allow_discovery_page and source.role == "discovery")
        or source.collection != "html"
    ):
        raise ValueError(
            "HTML 수집은 승인된 primary/editorial/reference 출처 또는 "
            "링크 해석 목적으로 명시 허용한 discovery 출처만 가능합니다."
        )
    html, final_url = _get_html(url, source, timeout)
    soup = BeautifulSoup(html, "html.parser")
    title = _page_title(soup)
    onnada_profile = (
        source.id == "onnada"
        and (urlparse(final_url).hostname or "").lower() == "onnada.com"
        and re.fullmatch(r"/character/\d+/?", urlparse(final_url).path, re.IGNORECASE)
    )
    if onnada_profile:
        heading = soup.select_one("h1")
        if heading and heading.get_text(" ", strip=True):
            title = heading.get_text(" ", strip=True)
    daewon_title = daewon_published_at = None
    if source.id == "daewonmedia_kr":
        daewon_title, daewon_published_at = _daewon_article_metadata(soup)
        if daewon_title:
            title = daewon_title
    if source.id == "aniplus_shop":
        title = _aniplus_exhibition_title(soup, final_url) or title

    published_at = _published_date_from_html(soup, final_url, content_type=content_type)
    event_start, event_end, event_date_evidence = _recal_event_dates_from_html(
        soup, source.id
    )
    if source.id == "daewonmedia_kr":
        published_at = published_at or daewon_published_at

    extracted = _extract_article_text(html, final_url, soup)
    event_scope = source_article_text = None
    original_soup = soup
    if content_type == "event" and source.role == "primary":
        scoped = _campaign_event_section(soup, final_url, published_at=published_at)
        if scoped:
            event_scope, soup = scoped
            source_article_text = extracted
            extracted = "\n".join(
                node.get_text(" ", strip=True) for node in soup.article.find_all(recursive=False)
            ).strip()
            event_start, event_end, event_date_evidence = event_period_from_text(
                extracted, published_at=published_at, title=event_scope
            )
            expand_related_pages = False
    if (
        not event_end and "event" in source.content_types
        and source.id not in {"recal_kr", "recal_music"}
    ):
        event_start, event_end, event_date_evidence = event_period_from_text(
            extracted, published_at=published_at, title=event_scope or title
        )
    if source.id == "aniplus_shop" and not extracted.strip():
        # Preserve any short page text; use the title only when extraction is empty.
        extracted = title
    image_exclusions: list[ImageCollectionExclusion] = []
    page_notice = _redistribution_notice_text(original_soup)
    restricted_goods = bool(page_notice and period_images.publisher_goods_article(source.id, final_url))
    hack_source = source.id == "anime_hack_events"
    article_gallery_only = hack_source or restricted_goods or is_tamashii_product_url(final_url)
    product_photo_permissions = {}
    goods_subject = None
    goods_model_names = []
    verified_product_url = None
    if page_notice:
        excluded_urls, _ = _image_candidates(soup, final_url)
        image_exclusions.append(
            ImageCollectionExclusion(
                page_url=final_url,
                notice_text=page_notice,
                image_urls=[HttpUrl(item) for item in excluded_urls[:MAX_IMAGE_URLS]],
            )
        )
        image_urls, image_alt_text = [], {}
    elif hack_source and not period_images.anime_hack_news(final_url):
        image_urls, image_alt_text = [], {}
    else:
        image_urls, image_alt_text = _image_candidates(soup, final_url)
    seed_image_urls = image_urls
    image_urls = list(seed_image_urls)
    image_source_pages = {candidate: final_url for candidate in image_urls}
    image_source_titles = {candidate: title for candidate in image_urls}
    review = None
    if period_images.publisher_goods_article(source.id, final_url) and (
        mayla_url := mayla_gallery.article_product_url(original_soup, final_url)
    ):
        review = period_images.review_mayla_photos(
            original_soup, final_url, mayla_url, source, timeout, _get_html, _redistribution_notice_text
        )
    elif restricted_goods and source.id == "anime_anime_goods":
        review = period_images.review_product_photos(
            original_soup, final_url, source, timeout, _get_html, _redistribution_notice_text
        )
    if review:
        if review.excluded_urls or not review.permissions:
            image_exclusions.append(ImageCollectionExclusion(
                page_url=review.page_url, reason=review.reason, notice_text=review.notice,
                image_urls=review.excluded_urls[:MAX_IMAGE_URLS],
            ))
        product_photo_permissions = review.permissions
        goods_subject = review.subject_name or None
        goods_model_names = review.model_names
        verified_product_url = review.matched_product_url
        for candidate, permission in review.permissions.items():
            image_urls.append(candidate)
            image_source_pages[candidate] = str(permission.product_url)
            image_source_titles[candidate] = permission.product_name
            image_alt_text[candidate] = permission.product_name
            if permission.model_names:
                image_alt_text[candidate] += f" · {', '.join(permission.model_names)} 모델"
    related_candidates = (
        _related_image_page_candidates(soup, final_url)
        if expand_related_pages and not (onnada_profile or article_gallery_only)
        else []
    )
    related_pages: list[str] = []
    related_image_urls: list[str] = []
    for related_url in related_candidates:
        try:
            related_html, related_final_url = _get_html(related_url, source, timeout)
        except (httpx.HTTPError, ValueError):
            # One inaccessible related page should not discard evidence from the seed page.
            continue
        related_soup = BeautifulSoup(related_html, "html.parser")
        related_title = _page_title(related_soup)
        related_pages.append(related_final_url)
        related_notice = _redistribution_notice_text(related_soup)
        if related_notice:
            excluded_urls, _ = _image_candidates(related_soup, related_final_url)
            image_exclusions.append(
                ImageCollectionExclusion(
                    page_url=related_final_url,
                    notice_text=related_notice,
                    image_urls=[HttpUrl(item) for item in excluded_urls[:MAX_IMAGE_URLS]],
                )
            )
            related_urls, related_alt_text = [], {}
        else:
            related_urls, related_alt_text = _image_candidates(related_soup, related_final_url)
        for candidate in related_urls:
            image_source_pages.setdefault(candidate, related_final_url)
            image_source_titles.setdefault(candidate, related_title)
        related_image_urls.extend(related_urls)
        image_alt_text.update(related_alt_text)
    # Keep every seed-page image before images from optional linked galleries.
    image_urls.extend(related_image_urls)

    link_candidates = _inspect_cta_targets(
        # Discovery articles expose outbound URLs for the registry to resolve.
        # Fetching those targets here would precede the original-source decision.
        [] if (source.role == "discovery" or event_scope or article_gallery_only)
        else _static_cta_link_candidates(soup, final_url),
        source,
        timeout,
        context_title=title,
    )
    link_review_usage: list[dict] = []
    from ani_menu_agent.sources.link_review import classify_link_candidates

    link_candidates = classify_link_candidates(
        link_candidates,
        source_role=source.role,
        context_title=title,
        usage_records=link_review_usage,
        allow_llm=review_ambiguous_links,
    )
    linked_pages: list[PageLinkedEvidence] = []
    linked_page_text: list[str] = []
    for candidate in link_candidates:
        if candidate.target_work_match is not True or not candidate.target_excerpt.strip():
            continue
        linked_pages.append(
            PageLinkedEvidence(
                url=candidate.url,
                title=candidate.target_page_title or candidate.label or str(candidate.url),
                linked_from_url=final_url,
                link_label=candidate.label,
                link_discovery_method=candidate.discovery_method,
                link_relationship="cta_target",
                target_work_match=candidate.target_work_match is True,
                link_classification=candidate.link_classification,
                link_classification_method=candidate.link_classification_method,
                link_classification_confidence=candidate.link_classification_confidence,
                link_classification_evidence=list(candidate.link_classification_evidence),
                link_relationship_type=candidate.link_relationship_type,
                publisher=candidate.target_operator,
                text=candidate.target_excerpt[:4_000],
            )
        )
        linked_page_text.append(
            f"[연결된 사이트 후보: {candidate.target_page_title or candidate.label} | "
            f"{candidate.url}]\n{candidate.target_excerpt}"
        )
    detail_pages, linked_image_exclusions = _follow_cta_detail_pages(
        link_candidates, source, timeout, max_pages=max_cta_detail_pages, content_type=content_type
    )
    linked_pages.extend(detail_pages)
    image_exclusions.extend(linked_image_exclusions)
    for page in detail_pages:
        if page.text.strip():
            linked_page_text.append(
                f"[연결된 상세 원문: {page.title} | {page.url}]\n{page.text}"
            )
        if anime_schedule.profile_slug(final_url):
            continue
        for image_url in page.image_urls:
            image_urls.append(str(image_url))
            image_source_pages.setdefault(str(image_url), str(page.url))
            image_source_titles.setdefault(str(image_url), page.title)
            if str(image_url) in page.image_alt_text:
                image_alt_text[str(image_url)] = page.image_alt_text[str(image_url)]

    main_text = extracted
    if linked_page_text:
        extracted = "\n\n".join(part for part in (extracted, *linked_page_text) if part.strip())

    allowed = _approved_hosts(source)
    for candidate in link_candidates:
        if candidate.target_work_match is True:
            candidate_host = (urlparse(str(candidate.url)).hostname or "").lower().rstrip(".")
            if candidate_host:
                allowed.add(candidate_host)
    for page in detail_pages:
        page_host = (urlparse(str(page.url)).hostname or "").lower().rstrip(".")
        if page_host:
            allowed.add(page_host)
    unique_images: list[HttpUrl] = []
    seen: set[str] = set()
    for candidate in image_urls:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host:
            continue
        if _is_decorative_image_url(candidate):
            continue
        if candidate not in product_photo_permissions and not any(
            host == item or host.endswith(f".{item}") for item in allowed
        ):
            continue
        if candidate not in seen:
            seen.add(candidate)
            unique_images.append(HttpUrl(candidate))
        if len(unique_images) >= MAX_IMAGE_URLS:
            break

    excerpt_limit = 8_000
    return SourcePageCapture(
        source_id=source.id,
        title=(title or final_url)[:300],
        url=final_url,
        fetched_at=datetime.now(UTC).isoformat(),
        published_at=published_at,
        product_schedule=tamashii_product_schedule(original_soup, final_url),
        event_start=event_start,
        event_end=event_end,
        event_date_evidence=event_date_evidence,
        event_scope=event_scope,
        completed_screening=(
            _anime_hack_screening_report(original_soup, title, published_at)
            if content_type == "event" and hack_source and period_images.anime_hack_news(final_url)
            else None
        ),
        source_article_text=source_article_text,
        main_text=main_text[:2_000],
        episode_synopsis=_episode_synopsis(original_soup)[:2000] if source.role == "primary" and content_type == "news" else "",
        text=extracted[:excerpt_limit],
        image_urls=unique_images,
        image_alt_text={
            str(image_url): image_alt_text[str(image_url)]
            for image_url in unique_images
            if str(image_url) in image_alt_text
        },
        image_source_pages={
            str(image_url): image_source_pages.get(str(image_url), final_url)
            for image_url in unique_images
        },
        image_source_titles={
            str(image_url): image_source_titles.get(str(image_url), title)
            for image_url in unique_images
        },
        outbound_links=_article_outbound_links(soup, final_url, source.id),
        link_candidates=link_candidates,
        link_review_usage=link_review_usage,
        linked_page_evidence=linked_pages,
        image_depicted_entities={
            url: permission.model_names for url, permission in product_photo_permissions.items()
            if permission.model_names
        },
        image_exclusions=image_exclusions,
        product_photo_permissions=product_photo_permissions,
        goods_subject=goods_subject,
        verified_product_url=verified_product_url,
        goods_model_names=goods_model_names,
        structured_work_references=_structured_work_references(
            soup, article_url=final_url, verified_product_url=str(verified_product_url or ""),
        ),
        related_image_pages=[HttpUrl(page) for page in related_pages],
        excerpt_truncated=len(extracted) > excerpt_limit,
    )


def collect_reference_page(
    source: Source,
    url: str,
    *,
    timeout: float = 20.0,
) -> SourcePageCapture:
    """Fetch one approved Kitsu or Wikipedia record and normalize it for extraction."""
    if source.status != "active" or source.role != "reference" or source.collection != "api":
        raise ValueError("Only active reference API sources can use the reference collector.")
    _validate_url(url, source)
    parsed = urlparse(url)
    fetched_at = datetime.now(UTC).isoformat()
    structured_work_references: list[StructuredWorkReference] = []
    image_urls: list[HttpUrl] = []
    image_alt_text: dict[str, str] = {}
    image_source_titles: dict[str, str] = {}
    image_asset_kinds: dict[str, str] = {}
    image_depicted_entities: dict[str, list[str]] = {}
    headers = {
        "Accept": "application/vnd.api+json, application/json",
        "User-Agent": "me-nu-content-agent/0.3 (https://github.com/Por0ri/me-and-nu)",
    }
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        if (
            source.category == "kitsu_anime_catalog"
            and re.fullmatch(r"/api/edge/media-characters/\d+", parsed.path)
        ):
            pace_host(url, source.min_interval_seconds)
            response = client.get(url)
            response.raise_for_status()
            if len(response.content) > MAX_PAGE_BYTES:
                raise ValueError("Kitsu API response exceeds the 5MB collection limit.")
            payload = response.json()
            data = payload.get("data")
            if not isinstance(data, dict):
                raise ValueError("Kitsu returned no character relationship record.")
            resources = {
                (str(item.get("type")), str(item.get("id"))): item
                for item in payload.get("included", [])
                if isinstance(item, dict)
            }
            relationships = data.get("relationships") or {}
            character_ref = (relationships.get("character") or {}).get("data") or {}
            media_ref = (relationships.get("media") or {}).get("data") or {}
            character = resources.get(
                (str(character_ref.get("type", "characters")), str(character_ref.get("id", "")))
            )
            media = resources.get(
                (str(media_ref.get("type", "anime")), str(media_ref.get("id", "")))
            )
            char_attrs = (character or {}).get("attributes") or {}
            media_attrs = (media or {}).get("attributes") or {}
            title = str(char_attrs.get("canonicalName") or "Kitsu character")
            media_title = str(media_attrs.get("canonicalTitle") or "").strip()
            character_image = char_attrs.get("image") or {}
            character_image_url = (
                character_image.get("original") or character_image.get("large")
                if isinstance(character_image, dict)
                else None
            )
            if isinstance(character_image_url, str) and character_image_url.startswith("https://"):
                image_urls.append(HttpUrl(character_image_url))
                image_alt_text[character_image_url] = f"Character portrait: {title}"
                image_source_titles[character_image_url] = (
                    f"{title} character portrait"
                    + (f" — {media_title}" if media_title else "")
                )
                image_asset_kinds[character_image_url] = "character_art"
                image_depicted_entities[character_image_url] = [title]
            if media_title:
                structured_work_references.append(
                    StructuredWorkReference(relation="about", name=media_title)
                )
            text = json.dumps(
                {
                    "record_type": "anime_character_reference",
                    "character_name": title,
                    "alternate_names": char_attrs.get("names"),
                    "description": BeautifulSoup(
                        str(char_attrs.get("description") or ""), "html.parser"
                    ).get_text(" ", strip=True)[:3000],
                    "character_role_in_work": (data.get("attributes") or {}).get("role"),
                    "work_title": media_attrs.get("canonicalTitle"),
                    "work_titles": media_attrs.get("titles"),
                    "source_updated_at": char_attrs.get("updatedAt"),
                },
                ensure_ascii=False,
                indent=2,
            )
            canonical = url
        elif (
            source.category == "kitsu_anime_catalog"
            and parsed.path == "/api/edge/anime"
            and parse_qs(parsed.query).get("sort") == ["-averageRating"]
        ):
            query = parse_qs(parsed.query)
            try:
                limit = int((query.get("page[limit]") or ["20"])[0])
            except ValueError as exc:
                raise ValueError("Kitsu page limit is invalid.") from exc
            if not 1 <= limit <= 20:
                raise ValueError("Kitsu rating pages are limited to 20 works.")
            pace_host(url, source.min_interval_seconds)
            response = client.get(url)
            response.raise_for_status()
            if len(response.content) > MAX_PAGE_BYTES:
                raise ValueError("Kitsu API response exceeds the 5MB collection limit.")
            payload = response.json()
            fields = []
            for row in (payload.get("data") or [])[:limit]:
                attrs = row.get("attributes") or {}
                if not attrs.get("canonicalTitle") or attrs.get("averageRating") is None:
                    continue
                structured_work_references.append(
                    StructuredWorkReference(
                        relation="mention", name=str(attrs["canonicalTitle"])
                    )
                )
                fields.append(
                    {
                        "rank": attrs.get("ratingRank"),
                        "work_title": attrs.get("canonicalTitle"),
                        "average_rating": attrs.get("averageRating"),
                        "rating_count": attrs.get("userCount"),
                        "source_updated_at": attrs.get("updatedAt"),
                        "work_url": f"https://kitsu.io/anime/{row.get('id')}",
                    }
                )
            if not fields:
                raise ValueError("Kitsu returned no rating-ranked works.")
            title = "Kitsu 사용자 평점 랭킹"
            text = json.dumps(fields, ensure_ascii=False, indent=2)
            canonical = url
        elif source.category == "kitsu_anime_catalog":
            character_match = re.fullmatch(r"/api/edge/media-characters/(\d+)", parsed.path)
            ranking = parsed.path == "/api/edge/anime" and parse_qs(parsed.query).get(
                "sort"
            ) == ["-averageRating"]
            anime_match = re.fullmatch(r"/anime/(\d+)/?", parsed.path)
            if not (character_match or ranking or anime_match):
                raise ValueError(
                    "Kitsu reference URL is outside the approved anime/character routes."
                )
            endpoint = url if character_match or ranking else (
                f"{str(source.url).rstrip('/')}/{anime_match.group(1)}"
            )
            _validate_url(endpoint, source)
            pace_host(endpoint, source.min_interval_seconds)
            response = client.get(endpoint)
            response.raise_for_status()
            if len(response.content) > MAX_PAGE_BYTES:
                raise ValueError("Kitsu API response exceeds the 5MB collection limit.")
            payload = response.json()
            if character_match:
                data = payload.get("data")
                if not isinstance(data, dict):
                    raise ValueError("Kitsu returned no character relationship record.")
                included = payload.get("included") or []
                resources = {
                    (str(item.get("type")), str(item.get("id"))): item
                    for item in included
                    if isinstance(item, dict)
                }
                relationships = data.get("relationships") or {}
                character_ref = (relationships.get("character") or {}).get("data") or {}
                media_ref = (relationships.get("media") or {}).get("data") or {}
                character = resources.get(
                    (str(character_ref.get("type", "characters")), str(character_ref.get("id", "")))
                )
                media = resources.get(
                    (str(media_ref.get("type", "anime")), str(media_ref.get("id", "")))
                )
                char_attrs = (character or {}).get("attributes") or {}
                media_attrs = (media or {}).get("attributes") or {}
                title = str(char_attrs.get("canonicalName") or "Kitsu character")
                text = json.dumps(
                    {
                        "record_type": "anime_character_reference",
                        "character_name": title,
                        "alternate_names": char_attrs.get("names"),
                        "description": BeautifulSoup(
                            str(char_attrs.get("description") or ""), "html.parser"
                        ).get_text(" ", strip=True)[:3000],
                        "character_role_in_work": (data.get("attributes") or {}).get("role"),
                        "work_title": media_attrs.get("canonicalTitle"),
                        "work_titles": media_attrs.get("titles"),
                        "source_updated_at": char_attrs.get("updatedAt"),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            elif ranking:
                rows = payload.get("data") or []
                fields = []
                for row in rows[:20]:
                    attrs = row.get("attributes") or {}
                    if not attrs.get("canonicalTitle") or attrs.get("averageRating") is None:
                        continue
                    fields.append(
                        {
                            "rank": attrs.get("ratingRank"),
                            "work_title": attrs.get("canonicalTitle"),
                            "average_rating": attrs.get("averageRating"),
                            "rating_count": attrs.get("userCount"),
                            "source_updated_at": attrs.get("updatedAt"),
                            "work_url": f"https://kitsu.io/anime/{row.get('id')}",
                        }
                    )
                if not fields:
                    raise ValueError("Kitsu returned no rating-ranked works.")
                title = "Kitsu 사용자 평점 랭킹"
                text = json.dumps(fields, ensure_ascii=False, indent=2)
            else:
                data = payload.get("data")
                if not isinstance(data, dict):
                    raise ValueError("Kitsu returned no anime detail record.")
                attrs = data.get("attributes") or {}
                fields = {
                    key: attrs.get(key)
                    for key in (
                        "canonicalTitle",
                        "titles",
                        "subtype",
                        "startDate",
                        "endDate",
                        "episodeCount",
                        "episodeLength",
                        "status",
                        "ageRating",
                        "averageRating",
                        "ratingRank",
                        "popularityRank",
                        "synopsis",
                    )
                    if attrs.get(key) is not None
                }
                title = str(
                    attrs.get("canonicalTitle") or fields.get("titles") or "Kitsu anime"
                )
                for work_title in dict.fromkeys(
                    [title, *(str(value) for value in (fields.get("titles") or {}).values())]
                ):
                    if work_title.strip():
                        structured_work_references.append(
                            StructuredWorkReference(relation="about", name=work_title.strip())
                        )
                text = json.dumps(fields, ensure_ascii=False, indent=2)
            canonical = url
        elif source.category == "wikipedia_reference":
            if not parsed.path.startswith("/wiki/"):
                raise ValueError("Wikipedia reference URLs must identify one /wiki/ article.")
            title = unquote(parsed.path.removeprefix("/wiki/")).replace("_", " ")
            if not title:
                raise ValueError("Wikipedia reference URL has no article title.")
            params = {
                "action": "query",
                "prop": "extracts|info",
                "explaintext": "1",
                "inprop": "url",
                "titles": title,
                "redirects": "1",
                "format": "json",
                "formatversion": "2",
            }
            endpoint = str(source.url)
            pace_host(endpoint, source.min_interval_seconds)
            response = client.get(endpoint, params=params)
            response.raise_for_status()
            pages = response.json().get("query", {}).get("pages", [])
            page = next(
                (row for row in pages if isinstance(row, dict) and not row.get("missing")),
                None,
            )
            if page is None or not str(page.get("extract", "")).strip():
                raise ValueError("Wikipedia returned no article extract for this title.")
            title = str(page.get("title") or title)
            canonical = str(page.get("fullurl") or url)
            text = str(page["extract"])[:24_000]
        else:
            raise ValueError(f"Unsupported reference API adapter: {source.category}")

    return SourcePageCapture(
        source_id=source.id,
        title=title,
        url=HttpUrl(canonical),
        fetched_at=fetched_at,
        text=text,
        image_urls=image_urls,
        image_alt_text=image_alt_text,
        image_source_pages={str(image_url): canonical for image_url in image_urls},
        image_source_titles=image_source_titles,
        image_asset_kinds=image_asset_kinds,
        image_depicted_entities=image_depicted_entities,
        structured_work_references=structured_work_references,
        status="unverified_capture",
        excerpt_truncated=len(text) >= 24_000,
    )

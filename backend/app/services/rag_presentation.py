"""Project RAG citations for readers while retaining the producer's review evidence."""

import re
from urllib.parse import urlsplit

from app.schemas.feed import ContentSourceResponse, ImageSourceResponse


_DISCLOSURE = "이 콘텐츠는 원문과 확인 자료를 바탕으로 AI를 사용해 생성·정리했습니다."
_REFS = r"\s*C[0-9]+(?:\s*,\s*C[0-9]+)*\s*"
_MARKER = re.compile(rf"\({_REFS}\)|\[{_REFS}\]", re.IGNORECASE)
_OPENING_VOCATIVE = re.compile(r"\A\s*(?:야[^\S\r\n]*[,，]+\s*)+")
_ARTICLE = re.compile(r"(?P<kind>원문 출처|출처) \([^)]+\) (?P<title>.+): (?P<url>\S+)")
_IMAGE = re.compile(r"이미지 출처 \([^)]+\): (?P<url>\S+)")
_PUBLISHERS = {
    "animenewsnetwork.com": "Anime News Network", "kitsu.io": "Kitsu", "kitsu.app": "Kitsu",
    "screenrant.com": "ScreenRant", "ign.com": "IGN", "animecorner.me": "Anime Corner",
}


def clean_reader_copy(text: str, *, rag: bool = True, opening: bool = False) -> str:
    if rag and _MARKER.search(text):
        text = _MARKER.sub("", text)
        text = re.sub(r"[ \t]+([,.;:!?])", r"\1", text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"[ \t]+(?=\r?\n)", "", text).strip()
    return _OPENING_VOCATIVE.sub("", text) if opening else text


def clean_slide_lines(lines: list[str], *, rag: bool, opening: bool) -> list[str]:
    if not rag and not opening:
        return lines
    result = []
    for line in lines:
        visible = clean_reader_copy(line, rag=rag, opening=opening)
        if not visible.strip():
            continue
        result.append(visible)
        opening = False
    return result


def _public_host(url: object) -> str:
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or
                parts.username is not None or parts.password is not None or parts.port == 0):
            return ""
        return parts.hostname.removeprefix("www.")
    except ValueError:
        return ""


def _publisher(host: str) -> str:
    return next((name for domain, name in _PUBLISHERS.items()
                 if host == domain or host.endswith("." + domain)), host)


def _image_source(page, original) -> ImageSourceResponse | None:
    page = page if _public_host(page) else None
    original = original if _public_host(original) else None
    source = page or original
    if not source:
        return None
    return ImageSourceResponse(label=_publisher(_public_host(source)), source_url=source,
                               original_url=original if original != source else None)


def _article_source(url, title, role) -> ContentSourceResponse | None:
    host = _public_host(url)
    if not host or not isinstance(title, str) or not title.strip():
        return None
    return ContentSourceResponse(url=url, title=title.strip(), publisher=_publisher(host), role=role)


def _parse_footer(footer: str) -> tuple[list[ContentSourceResponse], list[ImageSourceResponse]] | None:
    """Recognize only the producer's complete, line-delimited credit block."""
    lines = iter(footer.splitlines())
    articles = []
    images = []
    line = next(lines, None)
    while line is not None:
        if article := _ARTICLE.fullmatch(line):
            role = "primary" if article["kind"] == "원문 출처" else "reference"
            if credit := _article_source(article["url"], article["title"], role):
                articles.append(credit)
        elif image := _IMAGE.fullmatch(line):
            line = next(lines, None)
            original = None
            if line is not None and line.startswith("원본 이미지: "):
                original = line.removeprefix("원본 이미지: ")
                line = next(lines, None)
            credit = _image_source(image["url"], original)
            if credit:
                images.append(credit)
            continue
        else:
            return None
        line = next(lines, None)
    return (articles, images) if articles or images else None


def native_credits(native_result: dict) -> dict:
    """Store only published sources, including every asset used by a composite cover."""
    draft = native_result["draft"]
    articles, footer_images = _parse_footer(draft.get("source_footer") or "") or ([], [])
    basis = draft.get("ai_judgment_basis")
    primary_web = basis.get("primary_web_source") if isinstance(basis, dict) else None
    if isinstance(primary_web, dict):
        primary = _article_source(primary_web.get("url"), primary_web.get("title"), "primary")
        if primary:
            articles = [primary, *(row for row in articles if row.url != primary.url)]
    images = {}
    for card in draft["cards"]:
        for key in [card["image_asset_id"], *card.get("component_image_asset_ids", [])]:
            asset = native_result["images"][key]
            credit = _image_source(asset.get("source_page_url"), asset.get("source_url"))
            if credit:
                images[(credit.source_url, credit.original_url)] = credit
    for credit in footer_images:
        images.setdefault((credit.source_url, credit.original_url), credit)
    # Immutable re-import checks compare these links; display names may change independently.
    return {"sources": [{"url": row.url, "title": row.title, "role": row.role} for row in articles],
            "imageSources": [{"sourceUrl": row.source_url, "originalUrl": row.original_url} for row in images.values()]}


def is_rag_copy(content) -> bool:
    if content.production_type != "ai" or getattr(content, "source_draft_id", None) is None:
        return False
    basis = getattr(content, "ai_judgment_basis", None)
    if isinstance(basis, dict) and isinstance(basis.get("rag_credits"), dict):
        return True
    body = getattr(content, "body", None)
    return isinstance(body, str) and body.rstrip().endswith("\n" + _DISCLOSURE)


def rag_detail(content, sources: list[ContentSourceResponse]) -> tuple[str, list[ContentSourceResponse], list[ImageSourceResponse]]:
    body = content.body or ""
    basis = content.ai_judgment_basis
    credits = basis.get("rag_credits") if isinstance(basis, dict) else None
    metadata = credits if isinstance(credits, dict) else {}
    article_credits = [ContentSourceResponse.model_validate(row) for row in metadata.get("sources", [])]
    image_credits = []
    for row in metadata.get("imageSources", []):
        if credit := _image_source(row.get("sourceUrl"), row.get("originalUrl")):
            image_credits.append(credit)
    # Historical imports stored body, source_footer and ai_disclosure separated by blank lines.
    if body.rstrip().endswith("\n" + _DISCLOSURE):
        body = body.rstrip().removesuffix(_DISCLOSURE).rstrip()
        article_body, _, footer = body.replace("\r\n", "\n").rpartition("\n\n")
        legacy = _parse_footer(footer)
        if legacy and article_body:
            body = article_body.removesuffix("\n\n## 출처").rstrip()
            article_credits.extend(legacy[0])
            image_credits.extend(legacy[1])
    by_url = {source.url: source for source in sources}
    for credit in article_credits:
        by_url.setdefault(credit.url, credit)
    for source in by_url.values():
        if not source.publisher:
            source.publisher = _publisher(_public_host(source.url)) or None
    distinct_images = {(credit.source_url, credit.original_url): credit for credit in image_credits}
    return clean_reader_copy(body, opening=True), list(by_url.values()), list(distinct_images.values())

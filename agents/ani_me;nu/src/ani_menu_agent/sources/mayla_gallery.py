"""Read MAYLA's item-specific gallery, which the shop loads separately from its HTML."""

import json
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup


def product_code(url: str) -> str | None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "mayla.jp" or parsed.query or parsed.fragment:
        return None
    match = re.fullmatch(r"/SHOP/([A-Za-z0-9_-]+)\.html", parsed.path)
    return match[1] if match else None


def article_product_url(article: BeautifulSoup, page_url: str) -> str | None:
    targets = set()
    for link in article.select("article.arti-body a[href], main .main-relation-link a[href]"):
        try:
            url = urljoin(page_url, str(link["href"]))
            if product_code(url):
                targets.add(url)
        except ValueError:
            continue
    return targets.pop() if len(targets) == 1 else None


def gallery_document_url(product: BeautifulSoup, page_url: str, code: str) -> str | None:
    # Read the literal URL passed to the gallery loader. Do not evaluate scripts
    # or guess a URL when a shop page changes its structure.
    pattern = re.compile(
        r"""\bloadhtml2\(\s*["']#mainItemTop["']\s*,\s*["']"""
        + rf"(/mainItem/item/{re.escape(code)}/main\.html(?:\?v=[\d.]+)?)"
        + r"""["']\s*\)"""
    )
    for script in product.find_all("script", src=False):
        match = pattern.search(script.string or "")
        if match:
            return urljoin(page_url, match[1])
    return None


def matches_photo(url: str, code: str) -> bool:
    parsed = urlsplit(url)
    return bool(
        parsed.scheme == "https"
        and parsed.netloc in {"mayla.jp", "maylaclassic.com"}
        and re.fullmatch(
            rf"/mainItem/item/{re.escape(code)}/images/[\w-]+\.(?:jpe?g|webp|png)",
            parsed.path,
            re.I,
        )
        and (not parsed.query or re.fullmatch(r"v=?[\d.]+", parsed.query))
        and not parsed.fragment
    )


def model_photos(document: BeautifulSoup, url: str, code: str) -> dict[str, list[str]]:
    script = document.select_one("script[data-gallery-models]")
    if not script:
        return {}
    try:
        models = json.loads(script.string or "")
    except ValueError:
        return {}
    if not isinstance(models, list):
        return {}

    photos: dict[str, list[str]] = {}
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        name = model["name"].strip()
        if not name:
            continue
        candidates = [model.get("main")]
        if isinstance(model.get("details"), list):
            candidates.extend(model["details"])
        urls = []
        for item in candidates:
            if not isinstance(item, str) or not item:
                continue
            try:
                full = urljoin(url, item)
                if matches_photo(full, code):
                    urls.append(full)
            except ValueError:
                continue
        photos[name] = list(dict.fromkeys([*photos.get(name, []), *urls]))
    return photos


def article_models(
    article_text: str, product_title: str, models: dict[str, list[str]]
) -> tuple[list[str], list[str]]:
    """Return named merchandise models and the models whose photos fit the article."""
    def normalized(value: str) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()

    if not models:
        return [], []
    text = normalized(article_text)
    title = normalized(product_title)
    text = text.replace(title, "")
    # A character's name can be part of the work title on every product variant.
    text = re.sub(
        r"[「『]([^「」『』]+)[」』]",
        lambda match: "" if title.startswith(match[1]) else match[0],
        text,
    )
    labels = {normalized(label): label for label in models}
    name_pattern = "|".join(re.escape(key) for key in sorted(labels, key=len, reverse=True))
    names = rf"(?:{name_pattern})"
    variants = rf"{names}(?:(?:と|、|・|&|/|および){names})*"
    model_label = re.compile(
        rf"(?P<names>{variants})(?:[」』])?"
        r"(?:\[[a-z0-9_-]+\]|だけ|のみ|に注目|を紹介|"
        r"(?:の|を|をイメージした)?(?:\d*モデル|モチーフ|イメージ|仕様))"
    )
    named = {
        labels[token] for group in model_label.finditer(text)
        for token in re.findall(name_pattern, group["names"])
    }
    explicit = [label for label in models if label in named]
    if explicit:
        return explicit, explicit
    # A one-model SKU is unambiguous. For multiple unnamed variants the article
    # must explicitly describe the complete lineup (and agree with its size).
    count = re.search(r"全(\d+)(?:種類|種|モデル|タイプ)", text)
    full_lineup = (
        int(count[1]) == len(models) if count else
        bool(re.search(r"全(?:ラインナップ|モデルを紹介|モデルが登場)", text))
    )
    return [], list(models) if len(models) == 1 or full_lineup else []

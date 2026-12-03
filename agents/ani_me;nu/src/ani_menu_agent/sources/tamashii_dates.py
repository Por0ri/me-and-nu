"""Read a Tamashii Nations item's own product schedule."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from ani_menu_agent.source_freshness import extract_source_schedule


TAMASHII_TOPIC_LISTING = "tamashii_topic_listing"
_LABELS = {"発売日": "release_date", "発売月": "release_date",
           "予約開始日": "reservation_start", "予約終了日": "reservation_end"}
_RANGE = r"(?:[～〜~]|から|より)"


def _reservation_period(cell: Tag, times: list[Tag]) -> dict[str, str]:
    # A lone date can mark either side of an open range.
    text = "".join(cell.get_text().split())
    first = re.escape("".join(times[0].get_text().split()))
    if len(times) == 1:
        if re.fullmatch(rf"(?:{_RANGE}{first}|{first}まで)", text):
            return {"reservation_end": times[0]["datetime"]}
        if re.fullmatch(rf"{first}{_RANGE}", text):
            return {"reservation_start": times[0]["datetime"]}
    elif len(times) == 2:
        last = re.escape("".join(times[1].get_text().split()))
        if re.fullmatch(rf"{first}{_RANGE}{last}(?:まで)?", text):
            return {"reservation_start": times[0]["datetime"], "reservation_end": times[1]["datetime"]}
    return {}


def is_tamashii_product_url(page_url: str) -> bool:
    url = urlsplit(page_url)
    return (url.scheme == "https" and url.netloc == "tamashiiweb.com"
            and re.fullmatch(r"/item/[0-9]+/?", url.path) is not None)


def tamashii_product_schedule(soup: BeautifulSoup, page_url: str) -> dict[str, str]:
    if not is_tamashii_product_url(page_url):
        return {}
    facts = []
    for term in soup.select(".productMainSummary .productInfoList > dt"):
        label = term.get_text(strip=True)
        cell = term.find_next_sibling()
        if not isinstance(cell, Tag) or cell.name != "dd":
            continue
        times = cell.select("time[datetime]")
        if label in _LABELS and len(times) == 1:
            facts.append({"details": {_LABELS[label]: times[0]["datetime"]}})
        elif label == "予約期間" and times:
            facts.append({"details": _reservation_period(cell, times)})
    # Share date validation, precision and conflict handling with the period worker.
    return extract_source_schedule({"facts": facts}, "goods")

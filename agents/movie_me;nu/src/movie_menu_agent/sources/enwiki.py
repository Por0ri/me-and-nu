"""영어 위키백과. 판 0.1

예전 V3.7의 fetch_enwiki_context를 그대로 옮겼다.
"""

import re

from . import http
from .text import cut, drop_ending

ENWIKI_API = "https://en.wikipedia.org/w/api.php"
ENWIKI_SECTION_MAX = 1200    # 절 하나에서 가져올 최대 길이
ENWIKI_MAX_CHARS = 4000      # 영어 위키에서 가져올 최대 길이
# 이 말로 시작하는 절만 쓴다. 줄거리 · 출연 · 평단 반응 · 주제 절은 뺀다
ENWIKI_KEEP = ("production", "development", "writing", "casting", "filming",
               "release", "box office", "accolades")
ENWIKI_DROP = ("plot", "synopsis", "premise", "critical", "reception", "themes", "response")


def fetch_enwiki_context(title: str) -> tuple[str, str | None]:
    """영어 위키 평문(TextExtracts) 1회. 앞부분 · Production · Release · Box office · Accolades만 쓴다.
    Plot · Cast · Critical response · Reception · Themes · '~response' 절은 통째로 뺀다.
    절마다 ENWIKI_SECTION_MAX, 합해서 ENWIKI_MAX_CHARS."""
    if not title:
        return "", None
    r = http.get(ENWIKI_API, params={"action": "query", "prop": "extracts", "explaintext": 1,
                                     "exsectionformat": "wiki", "titles": title, "redirects": 1,
                                     "format": "json", "formatversion": 2}, timeout=25)
    if r is None:
        return "", None
    try:
        pages = r.json().get("query", {}).get("pages", [])
    except ValueError:
        return "", None
    txt = (pages[0].get("extract") or "") if pages else ""
    parts = re.split(r"\n(==+)\s*(.+?)\s*==+\n", "\n" + txt)
    chunks = []
    lead = drop_ending(parts[0])                             # 결말 · 반전을 말하는 문단은 뺀다
    if len(lead) > 80:
        chunks.append("[문서 앞부분]\n" + cut(lead, ENWIKI_SECTION_MAX))
    for i in range(1, len(parts) - 2, 3):
        name, body = parts[i + 1].strip(), drop_ending(parts[i + 2])
        low = name.lower()
        if low == "cast" or any(k in low for k in ENWIKI_DROP):
            continue
        if not low.startswith(ENWIKI_KEEP) or len(body) < 40:
            continue
        chunks.append(f"[{name}]\n{cut(body, ENWIKI_SECTION_MAX)}")
    text = "\n\n".join(chunks)
    if not text:
        return "", None
    return cut(text, ENWIKI_MAX_CHARS), "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")

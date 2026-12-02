"""한국어 위키백과. 판 0.1

예전 V3.7의 _wiki_page · _clean_wikitext · _wiki_cast · _before_ending · fetch_kowiki를 그대로 옮겼다.
"""

import re

from . import http
from .text import cut, drop_ending, has_hangul

WIKI_API = "https://ko.wikipedia.org/w/api.php"
# 절 이름에 이 말이 하나라도 들어가면 가져온다. 문서마다 절 이름이 제각각이다
CONTEXT_SECTIONS = ("제작", "개봉", "반응", "평가", "흥행", "영향", "여담", "기타",
                    "논란", "수상", "후보", "영화제", "촬영", "기획", "배경",
                    "출시", "공개", "성적", "화제", "비평", "리뷰", "각색", "원작",
                    "출연", "주연", "조연", "참고")
WIKI_MAX_CHARS = 2500        # 한국어 위키에서 가져올 최대 길이
SECTION_MAX_CHARS = 800      # 절 하나에서 가져올 최대 길이
SYNOPSIS_EXTRA_MAX = 1500    # '줄거리' 절(결말 앞까지)에서 가져올 최대 길이

_RE_REF = re.compile(r"<ref[^>]*/>|<ref.*?</ref>", re.S)
_RE_TEMPLATE = re.compile(r"\{\{[^{}]*\}\}")
_RE_LINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_RE_BOLD = re.compile(r"'{2,}")
_RE_HEAD = re.compile(r"^==+ ?(.+?) ?==+", re.M)


def wiki_page(title: str, year: int | None, sitelink: str | None = None,
              search: bool = True) -> tuple[str, str | None]:
    """문서를 찾아 본문 원본과 주소를 돌려준다.
    Wikidata가 알려 준 문서 제목(sitelink)이 있으면 검색 없이 곧장 연다(요청 1회).
    search=False면 제목 검색을 안 한다. Wikidata 번호가 있는데 한국어 문서가 없을 때다."""
    try:
        page = sitelink
        if not page:
            if not search:
                return "", None
            hits: list[dict] = []
            for q in ([f"{title} ({year}년 영화)", f"{title} (영화)", f"{title} 영화", title]
                      if year else [f"{title} (영화)", f"{title} 영화", title]):
                r = http.get(WIKI_API, params={"action": "query", "list": "search",
                                               "srsearch": q, "format": "json"})
                if r is None:
                    continue
                # 제목이 같은 문서만 쓴다. "반도 (2020년 영화)"로 찾으면 첫 결과가 "2020년" 문서였다
                hits = [h for h in r.json().get("query", {}).get("search", [])
                        if re.sub(r"\s*\([^)]*\)\s*$", "", h["title"]).replace(" ", "")
                        == title.replace(" ", "")]
                if hits:
                    break
            if not hits:
                return "", None
            page = hits[0]["title"]
        r = http.get(WIKI_API, params={"action": "parse", "page": page, "prop": "wikitext",
                                       "redirects": 1, "format": "json"})
        if r is None:
            return "", None
        text = r.json().get("parse", {}).get("wikitext", {}).get("*", "")
    except Exception:
        return "", None
    return text, "https://ko.wikipedia.org/wiki/" + page.replace(" ", "_")


def clean_wikitext(text: str) -> str:
    text = _RE_REF.sub("", text)
    for _ in range(3):
        text = _RE_TEMPLATE.sub("", text)
    text = _RE_LINK.sub(r"\1", text)
    text = _RE_BOLD.sub("", text)
    return text


def wiki_cast(body: str) -> list[tuple[str, str]]:
    """출연 절에서 (배우 이름, 배역)을 뽑는다. '* 강동원 : 한정석 역' · '* 레오나르도 디카프리오 - 어니스트 버크하트 역' 꼴.
    한글이 없는 이름은 버린다. 배역에 영문이 섞이면 배역만 뺀다."""
    out = []
    for ln in body.splitlines():
        ln = ln.strip()
        if not ln.startswith("*"):
            continue
        parts = re.split(r"\s*[:：]\s*|\s+[-–—]\s+", ln.lstrip("*").strip(), maxsplit=1)
        name = re.sub(r"\s*\([^)]*\)", "", parts[0]).strip()
        role = re.sub(r"\s*역\s*$", "", parts[1]).strip() if len(parts) > 1 else ""
        if re.search(r"[A-Za-z]", role):
            role = ""
        if name and has_hangul(name) and not re.search(r"[A-Za-z]", name) and len(name) <= 20:
            out.append((name, role))
    return out


def before_ending(body: str) -> str:
    """위키 줄거리의 뒤 절반(절정 · 결말)을 잘라낸다. 문단이 둘 이상이면 문단으로, 하나면 문장으로 자른다.
    한 문장뿐이면 안 쓴다. 절반은 내림으로 남긴다(반도 위키 줄거리에서 올림이면 절정이 들어갔다)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", body or "") if p.strip()]
    if len(paras) >= 2:
        return "\n\n".join(paras[:max(1, len(paras) // 2)])
    sents = [x for x in re.split(r"(?<=[.?!])\s+", (body or "").strip()) if x]
    if len(sents) >= 2:
        return " ".join(sents[:max(1, len(sents) // 2)])
    return ""


def empty() -> dict:
    """fetch_kowiki가 아무것도 못 찾았을 때의 모양."""
    return {"context": "", "url": None, "synopsis_extra": "", "cast": []}


def fetch_kowiki(title: str, year: int | None = None, sitelink: str | None = None,
                 search: bool = True) -> dict:
    """한국어 위키 문서 하나에서 세 가지를 꺼낸다. sitelink가 있으면 요청 1회다.
    - context: 문서 앞부분 + CONTEXT_SECTIONS 절(절마다 SECTION_MAX_CHARS, 합해서 WIKI_MAX_CHARS). '평가' 절의 네이버 · 다음 평점 줄은 버린다
    - synopsis_extra: '줄거리' 절. 주변 이야기에는 안 넣는다. 뒤 절반(절정 · 결말)을 잘라내고 SYNOPSIS_EXTRA_MAX까지
    - cast: 출연 · 주연 · 조연 절의 (배우 한국어 이름, 배역)"""
    out = empty()
    raw, url = wiki_page(title, year, sitelink=sitelink, search=search)
    if not raw:
        return out
    out["url"] = url
    text = clean_wikitext(raw)

    heads = list(_RE_HEAD.finditer(text))
    chunks = []
    # 문서 앞부분(언제 나온 어느 나라 무슨 영화인지)은 절을 잡았어도 넣는다
    lead = drop_ending(re.sub(r"\n{3,}", "\n\n", (text[:heads[0].start()] if heads else text).strip()))
    if len(lead) > 80:
        chunks.append("[문서 앞부분]\n" + cut(lead, SECTION_MAX_CHARS))
    for i, h in enumerate(heads):
        name = h.group(1).strip()
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = re.sub(r"\n{3,}", "\n\n", text[h.end():end].strip())
        if "줄거리" in name or "시놉시스" in name:
            if not out["synopsis_extra"]:
                out["synopsis_extra"] = cut(before_ending(body), SYNOPSIS_EXTRA_MAX)
            continue
        if any(k in name for k in ("출연", "주연", "조연", "캐스팅", "성우")):
            out["cast"] += wiki_cast(body)
        if not any(k in name for k in CONTEXT_SECTIONS):
            continue
        if "평가" in name:                                   # 네이버 · 다음 평점 줄은 버린다
            body = "\n".join(ln for ln in body.splitlines()
                             if not re.search(r"네이버|다음 ?영화|다음 ?:|평점", ln)).strip()
        body = drop_ending(body)                             # 결말 · 반전을 말하는 줄은 뺀다
        if len(body) > 40:
            chunks.append(f"[{name}]\n{cut(body, SECTION_MAX_CHARS)}")

    out["context"] = "\n\n".join(chunks)[:WIKI_MAX_CHARS]
    return out

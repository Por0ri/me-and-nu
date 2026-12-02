"""씨네21. 판 0.1

예전 V3.7의 fetch_cine21_movie · _news_title_hit · fetch_cine21_articles를 그대로 옮겼다.
웹 페이지라서 요청마다 robots.txt 규칙을 본다. 사진과 사진 설명은 가져오지 않는다.
영화는 통합 검색(/search/) 대신 영화 검색(/search/movie/)에서 찾는다. 통합 검색에는 배우 · 감독 항목이 섞인다.
"""

import re

from bs4 import BeautifulSoup

from . import http
from .kowiki import SYNOPSIS_EXTRA_MAX
from .text import cut, drop_ending, has_hangul, name_key, title_key

CINE21 = "https://cine21.com"
ARTICLE_MAX_CHARS = 1200     # 기사 한 건에서 가져올 최대 길이
ARTICLE_MAX_COUNT = 3        # 기사는 최대 몇 건까지


def _get(path: str, params: dict | None = None):
    return http.get(CINE21 + path, params=params, robots=True)


def fetch_cine21_movie(title: str, year: int | None = None, directors=(),
                       runtime: int | None = None) -> dict | None:
    """영화 검색 → 영화 페이지. 요청 2회(robots.txt는 처음 한 번 더).
    같은 제목 중 감독 이름(공백 · 가운뎃점을 지우고 비교)이 맞는 것을 고른다.
    감독이 안 맞으면 상영시간이 가까운 것을 고르고, 영화 페이지의 제작 연도가 year ±1 안인지 본다. 안 맞으면 None이다.
    돌려주는 것: movie_id · url · 시놉시스 · 감독 · 출연[(한국어 이름, 배역)] · 관객 · 개봉 · 연도"""
    key = title_key(title)
    if not key:
        return None
    r = _get("/search/movie/", {"query": title})
    if r is None:
        return None
    s = BeautifulSoup(r.text, "lxml")
    cands = []
    for info in s.select("div.info"):
        a = info.select_one("p.title a[href*='movie_id=']")
        m = re.search(r"movie_id=(\d+)", a.get("href") or "") if a else None
        if not m:
            continue
        who = []
        for p in info.select("p"):
            t = p.select_one(".etc_title")
            if t and t.get_text(strip=True) == "감독":
                who = [x.get_text(strip=True) for x in p.select("a")]
        mins = re.search(r"(\d+)\s*분", info.get_text(" ", strip=True))
        cands.append({"movie_id": m.group(1), "이름": a.get_text(" ", strip=True), "감독": who,
                      "분": int(mins.group(1)) if mins else None})
    same = [c for c in cands if title_key(c["이름"]) == key]
    if not same and len(key) >= 4:                           # 부제 차이만 받는다. 짧은 제목은 같아야 한다
        same = [c for c in cands if key in title_key(c["이름"])
                or (len(title_key(c["이름"])) >= 4 and title_key(c["이름"]) in key)]
    if not same:
        return None
    dkeys = {name_key(x) for x in directors if x}
    by_director = [c for c in same if dkeys & {name_key(x) for x in c["감독"]}]
    if by_director:
        pick = by_director[0]
    else:
        if runtime:
            same.sort(key=lambda c: abs(c["분"] - runtime) if c["분"] else 999)
        pick = same[0]

    r = _get("/movie/info/", {"movie_id": pick["movie_id"]})
    if r is None:
        return None
    s = BeautifulSoup(r.text, "lxml")
    det = s.select_one(".movie_detail_info")
    y = re.search(r"\((\d{4})\)", det.get_text(" ", strip=True)) if det else None
    page_year = int(y.group(1)) if y else None
    info: dict[str, str] = {}
    for li in s.select(".info_list li"):
        t = li.select_one(".title")
        if t:
            k = t.get_text(strip=True)
            info.setdefault(k, li.get_text(" ", strip=True).replace(k, "", 1).strip())
    opened = re.search(r"\d{4}-\d{2}-\d{2}", info.get("개봉", ""))
    if not by_director and year:                             # 감독으로 못 골랐으면 연도로 확인한다
        ok = ((page_year is not None and abs(page_year - year) <= 1)
              or (page_year is None and opened is not None
                  and year - 1 <= int(opened.group(0)[:4]) <= year + 3))
        if not ok:
            return None

    감독: list[str] = []
    출연: list[tuple[str, str]] = []
    for it in s.select(".director_actor_box_item"):         # 감독과 배우 칸. 이름 밑에 '감독' 또는 '(배역)'
        n_tag, role_tag = it.select_one(".title"), it.select_one(".role")
        n = n_tag.get_text(strip=True) if n_tag else ""
        role = role_tag.get_text(strip=True) if role_tag else ""
        if not has_hangul(n):
            continue
        if role == "감독":
            감독.append(n)
        elif not role or role.startswith("("):
            출연.append((n, role.strip("()").strip()))
    if not 감독 or not 출연:                                  # 감독과 배우 칸이 없으면 정보 칸에서
        for li in s.select(".info_list li"):
            t = li.select_one(".title")
            k = t.get_text(strip=True) if t else ""
            names = [a.get_text(strip=True) for a in li.select("a[href*='person_id']")]
            if k == "감독" and not 감독:
                감독 = [x for x in names if has_hangul(x)]
            elif k == "출연" and not 출연:
                출연 = [(x, "") for x in names if has_hangul(x)]

    syn = ""
    node = s.find(string=re.compile(r"^\s*시놉시스\s*$"))
    box = node.find_parent().find_next_sibling() if node and node.find_parent() else None
    if box:
        for t in box(["h3", "b", "strong", "script", "style"]):   # 굵은 글씨 · 제목 줄은 홍보 문구다
            t.decompose()
        txt = re.sub(r"\s+", " ", box.get_text(" ", strip=True))
        sents = [x for x in re.split(r"(?<=[.?!])\s+", txt) if x and not x.endswith("!")]
        syn = cut(" ".join(sents), SYNOPSIS_EXTRA_MAX)
    관객 = info.get("관객", "")
    return {"movie_id": pick["movie_id"], "url": f"{CINE21}/movie/info/?movie_id={pick['movie_id']}",
            "시놉시스": syn, "감독": 감독, "출연": 출연,
            "관객": 관객 if re.search(r"\d", 관객) else None,
            "개봉": opened.group(0) if opened else None, "연도": page_year}


def news_title_hit(head: str, title: str) -> bool:
    """기사 제목에 <제목> · ‘제목’ · '제목' · 《제목》이 있으면 맞다. 제목이 네 글자 이상이면 제목 그대로 들어 있어도 맞다.
    짧은 제목은 그대로 찾으면 '반도' → '한반도'가 걸린다."""
    core = r"\s*".join(re.escape(ch) for ch in title.replace(" ", ""))
    if re.search(r"[<《〈「『‘'“\"]\s*" + core + r"\s*[>》〉」』’'”\"]", head):
        return True
    k = title_key(title)
    return len(k) >= 4 and k in title_key(head)


def fetch_cine21_articles(title: str, directors=(), year: int | None = None,
                          movie_id: str | None = None) -> tuple[str, list[str]]:
    """기사 검색에서 이 영화 기사를 ARTICLE_MAX_COUNT건까지 가져온다. 요청: 검색 1~2회 + 기사 읽기 ARTICLE_MAX_COUNT+2회까지.
    기사 제목에 <제목> · ‘제목’(네 글자 이상이면 제목 그대로)이 있고 날짜가 개봉 연도 -1 ~ +3 안인 것만 본다. 만화 · 포토는 뺀다.
    인터뷰 · 제작기 · 개봉 소식을 앞에, 리뷰 · 비평을 뒤에 둔다. 같은 무리 안에서는 기사 제목에 감독 이름이 든 것을 앞에 둔다.
    본문에 영화 제목이 있는 기사만 쓴다. 본문을 처음부터 ARTICLE_MAX_CHARS까지 가져온다.
    여러 영화를 묶은 기사(外 · 기사 제목에 <…>가 둘 이상)는 영화 제목이 든 문단만 가져온다.
    같은 제목의 다른 작품을 거른다. 본문의 영화 제목에 씨네21 영화 링크가 걸려 있으면 그 번호가 movie_id여야 한다.
    링크가 없으면 감독 이름(붙여 쓴 전체 또는 가장 긴 낱말)이 본문에 있어야 한다."""
    if not title_key(title):
        return "", []
    cands, seen = [], set()
    for page in (1, 2):
        r = _get("/search/news/", {"query": title, "p": page})
        if r is None:
            break
        s = BeautifulSoup(r.text, "lxml")
        found = 0
        for a in s.select("a[href*='mag_id=']"):
            m = re.search(r"mag_id=(\d+)", a.get("href") or "")
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            found += 1
            t = a.select_one(".news_title")
            head = re.sub(r"\s+", " ", t.get_text() if t else "").strip()
            by = [x.get_text(strip=True) for x in a.select(".byline span")]
            when = by[0] if by else ""
            if not head or not news_title_hit(head, title) or re.search(r"만화|포토|화보", head):
                continue
            yy = re.match(r"(\d{4})", when)
            if year and not (yy and year - 1 <= int(yy.group(1)) <= year + 3):
                continue
            cands.append({"mag_id": m.group(1), "제목": head, "날짜": when})
        if found == 0 or len(cands) >= ARTICLE_MAX_COUNT:
            break

    dnames = [d.replace(" ", "") for d in directors if d and has_hangul(d)]
    dtokens = set(dnames) | {max(d.split(), key=len) for d in directors
                             if d and has_hangul(d) and len(max(d.split(), key=len)) >= 2}

    def rank(x: dict) -> tuple[int, int]:
        t = x["제목"]
        if re.search(r"리뷰|비평|평론|프리뷰|시사|20자평|별점", t):
            kind = 2
        elif re.search(r"인터뷰|제작기|감독|배우|촬영|캐스팅|개봉|크랭크|기자회견|현장|영화제", t):
            kind = 0
        else:
            kind = 1
        return (kind, 0 if any(d in t.replace(" ", "") for d in dnames) else 1)
    cands.sort(key=rank)

    chunks, used = [], []
    tkey = title.replace(" ", "")
    for x in cands[:ARTICLE_MAX_COUNT + 2]:
        if len(chunks) >= ARTICLE_MAX_COUNT:
            break
        r = _get("/news/view/", {"mag_id": x["mag_id"]})
        if r is None:
            continue
        s = BeautifulSoup(r.text, "lxml")
        body = s.select_one("#news_content")
        if not body:
            continue
        linked = set()                                       # 본문에서 이 제목에 걸린 씨네21 영화 번호
        for a in body.select("a[href*='movie_id=']"):
            mm = re.search(r"movie_id=(\d+)", a.get("href") or "")
            if mm and title_key(a.get_text()) == title_key(title):
                linked.add(mm.group(1))
        plain = body.get_text("").replace(" ", "")
        if movie_id and linked:
            if str(movie_id) not in linked:                  # 같은 제목의 다른 작품이다
                continue
        elif dtokens and not any(t in plain for t in dtokens):
            continue
        for t in body(["script", "style", "iframe", "figure"]):
            t.decompose()
        for t in body.select("p.img, .caption"):            # 사진 · 사진 설명
            t.decompose()
        for br in body.find_all("br"):
            br.replace_with("\n")
        for t in body.find_all(["p", "div", "li", "h2", "h3", "h4", "blockquote"]):
            t.append("\n")                                   # 문단 끝에만 줄을 바꾼다
        paras = [re.sub(r"[ \t ]+", " ", p).strip() for p in body.get_text("").split("\n")]
        paras = [p for p in paras if len(p) >= 12 or re.search(r"[.?!]$", p)]   # 회사 이름 같은 딱지 줄은 뺀다
        paras = [p for p in paras if drop_ending(p)]        # 결말 · 반전을 말하는 문단은 뺀다
        hit = [i for i, p in enumerate(paras) if tkey in p.replace(" ", "")]
        if not hit:                                          # 본문에 영화 제목이 없다
            continue
        several = "外" in x["제목"] or len({t.strip() for t in re.findall(r"<([^<>]+)>", x["제목"])}) >= 2
        text = cut("\n".join(paras[i] for i in hit) if several else "\n".join(paras), ARTICLE_MAX_CHARS)
        if len(text) < 200:
            continue
        chunks.append(f"[씨네21 기사] {x['제목']} ({x['날짜']})\n{text}")
        used.append(f"{CINE21}/news/view/?mag_id={x['mag_id']}")
    return "\n\n".join(chunks), used

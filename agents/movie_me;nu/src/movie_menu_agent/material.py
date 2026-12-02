"""재료 모으기와 거르기. 판 0.1

예전 V3.7의 fetch_material_by_id · fetch_context · context_chars · decide_reception ·
genre_ok · date_ok · enough_material · material_to_text를 옮겼다.
바뀐 점
- 한국 개봉일 범위를 유형별로 받는다(리뷰 1990-01-01 ~ 오늘, 정보 전달 2026-01-01 ~ 2026-12-31).
  범위 안에 다시 걸린 옛날 영화(재개봉작)도 받는다.
- 시리즈 용어집을 찾지 않는다.
- 출처별 재료 글자 수(source_chars)를 더했다. 결과 표에 쓴다.
출처 하나(Wikidata · 씨네21 · 위키)가 실패해도 나머지로 재료를 만든다.
"""

import logging
import re
from datetime import date

from .config import EXCLUDE_GENRES, kind_range
from .models import Kind, Material, Reception
from .sources import cine21, enwiki, kowiki, tmdb, wikidata
from .sources.text import has_hangul, name_key, split_directors, title_key

log = logging.getLogger(__name__)

CONTEXT_MAX_CHARS = 8000     # 주변 이야기 전체 최대 길이
KO_CONTEXT_ENOUGH = 1500     # 한국어 주변 이야기(한국어 위키 + 씨네21 기사)가 이보다 적을 때만 영어 위키를 부른다

# 대중 평가 갈래 — 예전 임시 기준 그대로
MIN_VOTES = 500
PRAISE_LINE = 7.0
CRITICISM_LINE = 5.5


def guard(fn, default, *args, **kw):
    """출처 하나가 뜻밖의 모양(HTML이 바뀜 · 값이 비어 옴)으로 예외를 내도 재료 모으기는 이어 간다.
    네트워크 오류는 http.get이 이미 None으로 바꾼다. 여기서는 읽는 중에 난 예외를 받는다."""
    try:
        return fn(*args, **kw)
    except Exception as e:
        log.warning("[재료] %s 실패, 건너뛴다: %s: %s", getattr(fn, "__name__", fn), type(e).__name__, e)
        return default


def decide_reception(avg, votes) -> Reception | None:
    """갈래를 코드가 정한다. 개봉 전 영화는 값이 없어서 None이 된다."""
    if avg is None or votes is None or votes < MIN_VOTES:
        return None
    if avg >= PRAISE_LINE:
        return "호평이 많다"
    if avg <= CRITICISM_LINE:
        return "혹평이 많다"
    return "평가가 갈린다"


def fetch_context(title: str, year: int | None = None, director=None,
                  sitelinks: dict | None = None, ko: dict | None = None,
                  cine21_id: str | None = None) -> tuple[str, list[str]]:
    """주변 이야기를 [씨네21 기사] → [한국어 위키] → [영어 위키] 차례로 모아 잇는다.
    영어 위키는 앞 둘을 합해 KO_CONTEXT_ENOUGH자보다 적을 때만 부른다.
    sitelinks가 None이면 Wikidata를 못 읽은 것이라 한국어 위키를 제목으로 찾는다.
    ko는 이미 읽은 한국어 위키 결과다. cine21_id는 씨네21 영화 번호다(같은 제목 기사 거르기)."""
    if ko is None:
        ko = (guard(kowiki.fetch_kowiki, None, title, year, sitelink=(sitelinks or {}).get("kowiki"),
                    search=sitelinks is None) or kowiki.empty())
    arts, art_urls = guard(cine21.fetch_cine21_articles, ("", []), title, split_directors(director), year,
                           movie_id=cine21_id)
    parts, links = [], []
    if arts:
        parts.append(arts)                                   # 기사마다 [씨네21 기사] 머리가 붙어 있다
        links += art_urls
    if ko["context"]:
        parts.append("[한국어 위키]\n" + ko["context"])
        links.append(ko["url"])
    en_title = (sitelinks or {}).get("enwiki")
    if en_title and len(ko["context"]) + len(arts) < KO_CONTEXT_ENOUGH:
        en, en_url = guard(enwiki.fetch_enwiki_context, ("", None), en_title)
        if en:
            parts.append("[영어 위키]\n" + en)
            links.append(en_url)
    return "\n\n".join(parts)[:CONTEXT_MAX_CHARS], links


_CONTEXT_HEAD = re.compile(r"^\[(씨네21 기사|한국어 위키|영어 위키)\][^\n]*\n", re.M)


def context_chars(text: str) -> dict[str, int]:
    """주변 이야기의 출처별 글자 수. 출처 머리 줄은 안 센다."""
    out: dict[str, int] = {}
    heads = list(_CONTEXT_HEAD.finditer(text or ""))
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        out[h.group(1)] = out.get(h.group(1), 0) + len(text[h.end():end].strip())
    return out


def fetch_material_by_id(mid: int, kind: Kind, fallback_title: str = "") -> Material:
    """TMDB 번호로 재료를 모은다. TMDB 상세를 못 받으면 TmdbError가 올라간다."""
    start, end = kind_range(kind)
    today = date.today().isoformat()
    d = tmdb.movie_detail(mid)
    credits = d.get("credits", {})

    directors = [c for c in credits.get("crew", []) if c.get("job") == "Director"]
    director_id = directors[0]["id"] if directors else None       # 전작은 첫 감독 기준

    kr = tmdb.kr_release(mid, start, end)                          # 한국 개봉 기록
    world_first = (d.get("release_date") or "")[:10]               # 나라 상관없는 최초 개봉일
    first = min([x for x in (kr["first"], world_first) if x], default="")
    rd = kr["date"] or ""
    year = int(first[:4]) if first else (int(rd[:4]) if rd else None)
    before_works, after_works = (tmdb.director_works(director_id, mid, first or rd)
                                 if director_id else ([], []))
    reception = decide_reception(d.get("vote_average"), d.get("vote_count"))
    ko_title = d.get("title") or fallback_title

    # Wikidata(문서 제목 · 만든 사람 · 장소) → 씨네21 영화 페이지 → 한국어 위키 → 씨네21 기사 · 영어 위키
    qid = (d.get("external_ids") or {}).get("wikidata_id")
    wd = guard(wikidata.fetch_wikidata, None, qid) or wikidata.empty()
    sitelinks = wd if wd["ok"] else None               # Wikidata를 못 읽었으면 한국어 위키를 제목으로 찾는다
    names = wd["이름표"]
    c21 = guard(cine21.fetch_cine21_movie, None, ko_title, year, [c["name"] for c in directors] + wd["감독"],
                runtime=d.get("runtime"))
    ko = (guard(kowiki.fetch_kowiki, None, ko_title, year, sitelink=wd["kowiki"], search=sitelinks is None)
          or kowiki.empty())

    # 배우 한국어 이름 — 씨네21 영화 페이지 → 한국어 위키 출연 절 → Wikidata 한국어 레이블. 셋 다 없으면 넘기지 않는다
    if c21 and c21["출연"]:
        pairs = c21["출연"]
    elif ko["cast"]:
        pairs = ko["cast"]
    else:
        pairs = []
        for c in credits.get("cast", [])[:5]:
            n = c["name"] if has_hangul(c["name"]) else names.get(name_key(c["name"]))
            if n:
                pairs.append((n, ""))
    # 이름 · 배역에 영문이 섞이면 넘기지 않는다
    cast = list(dict.fromkeys(n for n, _ in pairs if has_hangul(n) and not re.search(r"[A-Za-z]", n)))[:5]
    roles: dict[str, str] = {}
    for n, r in pairs:
        if n in cast and r and not re.search(r"[A-Za-z]{2,}", r):
            roles.setdefault(n, r)

    # 감독: TMDB 이름에 한글이 있으면 그대로 쓴다.
    # 한글이 없으면 씨네21 영화 페이지(감독 수가 같을 때 차례대로) → Wikidata 한국어 레이블 순서다. 셋 다 없으면 원어 이름을 남긴다.
    # 차례대로 잇는 것은 한글이 없는 감독과, TMDB 한글 이름과 겹치지 않는 씨네21 감독끼리만 한다.
    c21_dirs = (c21 or {}).get("감독") or []
    known = {name_key(c["name"]) for c in directors if has_hangul(c["name"])}
    c21_left = [x for x in c21_dirs if name_key(x) not in known]
    n_latin = sum(1 for c in directors if not has_hangul(c["name"]))
    director_names, li = [], 0
    for c in directors:
        n = c["name"]
        if not has_hangul(n):
            n = ((c21_left[li] if len(c21_left) == n_latin else None)
                 or names.get(name_key(n)) or n)
            li += 1
        director_names.append(n)
    if not director_names:
        director_names = list(c21_dirs)
    director_names = list(dict.fromkeys(director_names))
    director = ", ".join(director_names) or None       # 둘이면 둘 다

    if not rd and c21 and c21.get("개봉"):             # TMDB에 한국 개봉 기록이 없으면 씨네21 개봉일을 쓴다
        rd = c21["개봉"]
    # 재개봉은 한국 극장 개봉 기록이 그 전에도 있을 때만이다. 해외에서 먼저 나오고 한국에 처음 들어온 것은 늦은 한국 개봉이다
    rerelease = bool(kr.get("rerelease") or (kr["first"] and rd and kr["first"] < rd))
    late_kr = bool(first and rd and not rerelease and rd[:4] != first[:4] and rd > first)
    upcoming = bool(rd) and rd > today
    context, context_links = fetch_context(ko_title, year,
                                           list(dict.fromkeys(director_names + c21_dirs + wd["감독"])),
                                           sitelinks=sitelinks, ko=ko, cine21_id=(c21 or {}).get("movie_id"))

    overview = d.get("overview", "") or ""
    c21_syn = (c21 or {}).get("시놉시스", "") or ""
    if c21_syn and len(c21_syn) <= len(overview) and title_key(c21_syn)[:80] in title_key(overview):
        c21_syn = ""                                   # TMDB 줄거리와 같은 배급사 문구면 한 번만 넘긴다
    wd_used = any(wd[k] for k in wikidata.WIKIDATA_PROPS.values())
    links = ([f"https://www.themoviedb.org/movie/{mid}"]
             + ([c21["url"]] if c21 else [])
             + ([f"https://www.wikidata.org/wiki/{qid}"] if qid and wd_used else [])
             + context_links)

    return Material(
        tmdb_id=mid,
        title=ko_title,
        year=year,
        director=director,
        cast=cast,
        genres=[g["name"] for g in d.get("genres", [])],
        runtime_min=d.get("runtime") or None,
        rating=kr["cert"],
        release_date=rd or None,
        upcoming=upcoming,
        rerelease=rerelease,
        late_kr=late_kr,
        first_release=first or None,
        adult=bool(d.get("adult")),
        collection_id=((d.get("belongs_to_collection") or {}).get("id")),
        synopsis=overview,
        director_past_works=before_works,
        director_later_works=after_works,
        source_work=(", ".join(wd["원작"]) or None),
        context=context,
        context_source=(", ".join(context_links) if context_links else None),
        reception=reception,
        reception_source=(f"TMDB 평점 분포 ({today} 기준)" if reception else None),
        source_links=links,
        wikidata_id=qid,
        roles=roles,
        screenplay=wd["각본"],
        music=wd["음악"],
        cinematography=wd["촬영"],
        editing=wd["편집"],
        filming_locations=wd["촬영지"],
        settings=wd["배경 장소"],
        cine21_synopsis=c21_syn,
        synopsis_extra=ko["synopsis_extra"],
        audience=(c21 or {}).get("관객"),
        context_chars=context_chars(context),
    )


# ── 거르기 ────────────────────────────────────────────────
def genre_ok(m: Material) -> tuple[bool, str]:
    """갈래와 성인물 표시로 거른다. 등급으로는 거르지 않는다."""
    if m.adult:
        return False, "TMDB가 성인물로 표시한 영화다"
    hit = set(m.genres) & EXCLUDE_GENRES
    if hit:
        return False, f"제외 갈래다 ({', '.join(sorted(hit))})"
    return True, ""


def date_ok(m: Material, kind: Kind) -> tuple[bool, str]:
    """한국 극장 개봉일이 유형별 범위 안이어야 한다. 범위 안에 다시 걸린 재개봉작도 통과한다."""
    start, end = kind_range(kind)
    if not m.release_date:
        return False, "한국 극장 개봉 기록이 없다"
    if m.release_date < start:
        return False, f"한국 극장 개봉이 {start}보다 앞이고 그 뒤에 다시 걸린 적이 없다 ({m.release_date})"
    if m.release_date > end:
        return False, f"한국 극장 개봉이 {end}보다 뒤다 ({m.release_date})"
    return True, ""


def enough_material(m: Material) -> tuple[bool, str]:
    """아무것도 없는 것만 뺀다."""
    if not m.synopsis and not m.context:
        return False, "줄거리도 주변 이야기도 없다"
    if not m.director and not m.genres:
        return False, "감독과 갈래가 모두 없다"
    return True, ""


def check(m: Material, kind: Kind) -> tuple[bool, str]:
    """성인물 · 제외 갈래 → 개봉일 범위 → 재료 있음 차례로 본다. 처음 걸린 이유 하나를 돌려준다."""
    for ok, reason in (genre_ok(m), date_ok(m, kind), enough_material(m)):
        if not ok:
            return False, reason
    return True, ""


def source_chars(m: Material) -> dict[str, int]:
    """출처별 재료 글자 수. 결과 표에 쓴다."""
    out = {"TMDB 줄거리": len(m.synopsis or ""),
           "씨네21 시놉시스": len(m.cine21_synopsis or ""),
           "한국어 위키 줄거리": len(m.synopsis_extra or "")}
    for k in ("씨네21 기사", "한국어 위키", "영어 위키"):
        out[k] = m.context_chars.get(k, 0)
    return out


def material_to_text(m: Material) -> str:
    """재료를 모델에 넘길 문장으로 바꾼다. 2단계(생성)에서 쓴다."""
    rows = []

    def add(label, value):
        if value:
            rows.append(f"{label}: {value}")

    add("제목", m.title)
    if m.first_release:
        rows.append(f"처음 개봉(제작 연도): {m.first_release}")
    때 = (" — 아직 개봉하지 않았다. 앞으로 개봉한다고 쓴다" if m.upcoming
          else " — 이미 개봉했다. 과거형으로 쓴다(개봉했다 · 극장에 걸렸다). '걸린다' · '개봉한다'로 쓰지 않는다")
    if m.rerelease:
        rows.append(f"한국 개봉: {m.release_date} — 재개봉이다. "
                    f"{m.first_release[:4]}년 작품이 {m.release_date[:4]}년에 다시 걸렸다" + 때)
    elif m.late_kr:
        rows.append(f"한국 개봉: {m.release_date} — {m.first_release[:4]}년 작품이 {m.release_date[:4]}년 한국 극장에 걸렸다. "
                    "전에 한국에서 개봉한 적이 있는지는 재료에 없다. '다시' · '처음'이라고 단정하지 않는다" + 때)
    else:
        rows.append(f"한국 개봉: {m.release_date or '정보 없음'}" + (때 if m.release_date else ""))
    add("감독", m.director)
    add("출연", ", ".join(f"{c}({m.roles[c]})" if m.roles.get(c) else c for c in m.cast))
    add("갈래", " · ".join(m.genres))
    add("상영시간", f"{m.runtime_min}분" if m.runtime_min else None)
    add("등급", m.rating)
    add("원작", m.source_work)
    add("각본", ", ".join(m.screenplay))
    add("음악", ", ".join(m.music))
    add("촬영", ", ".join(m.cinematography))
    add("편집", ", ".join(m.editing))
    add("촬영지", ", ".join(m.filming_locations))
    add("배경 장소", ", ".join(m.settings))
    add("관객 수 (씨네21)", m.audience)
    add("감독이 이 영화보다 앞에 만든 것", ", ".join(m.director_past_works))
    add("감독이 이 영화보다 뒤에 만든 것", ", ".join(m.director_later_works))
    add("줄거리", m.synopsis)
    add("씨네21 시놉시스", m.cine21_synopsis)
    add("줄거리 더 (한국어 위키. 끝부분은 잘라냈다. 결말 앞까지만 쓴다)", m.synopsis_extra)

    if m.reception:
        rows.append(f"대중 평가 갈래: {m.reception}")     # 출처 · 날짜 · 점수는 본문에 못 가니 안 넘긴다
    else:
        rows.append("대중 평가 갈래: 없음 — 대중 평가를 쓰지 않는다")

    if m.context:
        rows.append(f"주변 이야기 (출처: {m.context_source}):\n{m.context}")
    else:
        rows.append("주변 이야기: 재료 없음 — 확실히 아는 것만 쓴다. 없으면 이 자리를 비운다")
    return "\n".join(rows)

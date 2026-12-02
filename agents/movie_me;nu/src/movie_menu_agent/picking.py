"""영화 뽑기. 판 0.1

예전 V3.7의 pick_released · pick_upcoming · _discover_pool · _take를 유형별로 옮겼다.
- 리뷰: 한국 극장 개봉(1990-01-01 ~ 오늘), 투표 50개 이상. 정렬(인기 · 투표 수 · 개봉일)을 무작위로 하나 골라
  30쪽 중 6쪽을 무작위로 읽고 그 안에서 무작위로 뽑는다.
- 정보 전달: 2026-01-01 ~ 2026-12-31 한국 개봉, 인기순. 15쪽 중 6쪽을 무작위로 읽고 그 안에서 무작위로 뽑는다.
  개봉 예정작은 시사회 · 디지털로만 적힌 것이 많아서 개봉 종류를 넓게 받는다(극장 기록은 거르기에서 다시 본다).
- 두 유형 모두 제외 갈래는 TMDB에서부터 빼고, 성인물은 받지 않는다. 줄거리가 빈 것은 뺀다.
- 제목으로 찾기: "괴물:2006:봉준호"처럼 제목 · 연도 · 감독을 쌍점으로 잇는다. 연도와 감독은 비워도 된다.
"""

import random

from .config import EXCLUDE_GENRES, kind_range
from .models import Kind
from .sources import tmdb
from .sources.text import name_key

TMDB_GENRE_ID = {"다큐멘터리": 99, "가족": 10751, "애니메이션": 16, "TV 영화": 10770}
DISCOVER_MIN_VOTES = 50
# region=KR과 같이 쓰면 release_date.desc가 한국 개봉일 순이 된다
REVIEW_SORTS = ["popularity.desc", "vote_count.desc", "release_date.desc"]
PAGES_TO_READ = 6


def _without_genres() -> str:
    return ",".join(str(TMDB_GENRE_ID[g]) for g in sorted(EXCLUDE_GENRES) if g in TMDB_GENRE_ID)


def _discover_pool(params: dict, max_page: int, rng: random.Random, exclude: set[int]) -> list[dict]:
    """여러 쪽에서 후보를 모은다. 한 쪽만 보면 같은 것만 돈다."""
    pool: list[dict] = []
    pages = list(range(1, max_page + 1))
    rng.shuffle(pages)
    for page in pages[:PAGES_TO_READ]:
        try:
            data = tmdb.discover(page=page, **params)
        except tmdb.TmdbError:
            continue
        pool += [r for r in data.get("results", []) if r.get("overview") and r["id"] not in exclude]
        if data.get("total_pages", 1) < page:
            break
    return pool


def _params(kind: Kind, rng: random.Random) -> tuple[dict, int]:
    start, end = kind_range(kind)
    base = {"without_genres": _without_genres(), "include_adult": "false", "region": "KR",
            "release_date.gte": start, "release_date.lte": end}
    if kind == "review":
        return {**base, "sort_by": rng.choice(REVIEW_SORTS), "vote_count.gte": DISCOVER_MIN_VOTES,
                "with_release_type": "2|3"}, 30
    return {**base, "sort_by": "popularity.desc", "with_release_type": "1|2|3|4"}, 15


def pick_random(kind: Kind, n: int, seed: int | None = None,
                exclude: set[int] | None = None) -> list[dict]:
    """유형에 맞는 영화를 n편 무작위로 뽑는다. exclude에 든 TMDB 번호(이미 모은 영화)는 빼고 뽑는다."""
    rng = random.Random(seed)
    exclude = set(exclude or ())
    params, max_page = _params(kind, rng)
    pool = {r["id"]: r for r in _discover_pool(params, max_page, rng, exclude)}
    rows = list(pool.values())
    rng.shuffle(rows)
    return [{"id": r["id"], "title": r.get("title") or "", "year": (r.get("release_date") or "")[:4]}
            for r in rows[:n]]


def parse_title_spec(spec: str) -> tuple[str, int | None, str | None]:
    """'괴물:2006:봉준호' → ('괴물', 2006, '봉준호')."""
    parts = [p.strip() for p in spec.split(":")]
    title = parts[0]
    year = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    director = parts[2] if len(parts) > 2 and parts[2] else None
    return title, year, director


def _directed_by(movie_id: int, director: str) -> bool:
    """감독 이름이 맞는지 본다. TMDB 이름이 영어면 그 사람의 다른 이름(also_known_as)에서 찾는다."""
    want = name_key(director)
    crew = [c for c in tmdb.movie_credits(movie_id).get("crew", []) if c.get("job") == "Director"]
    for c in crew:
        if name_key(c.get("name")) == want or name_key(c.get("original_name")) == want:
            return True
    for c in crew:
        if any(name_key(a) == want for a in tmdb.person(c["id"]).get("also_known_as", [])):
            return True
    return False


def find_by_title(spec: str) -> dict | None:
    """제목 · 연도 · 감독으로 한 편을 찾는다. 감독을 적었으면 검색 결과 앞 다섯 편 중 감독이 맞는 첫 편을 고른다."""
    title, year, director = parse_title_spec(spec)
    hits = tmdb.search_movie(title, year)
    if director:
        hits = [h for h in hits[:5] if _directed_by(h["id"], director)]
    if not hits:
        return None
    h = hits[0]
    return {"id": h["id"], "title": h.get("title") or title, "year": (h.get("release_date") or "")[:4]}

"""TMDB. 판 0.1

예전 V3.7의 _tmdb · search_movie · _kr_release · _director_works를 옮겼다.
바뀐 점: 키를 주소 뒤(api_key)에 붙이지 않고 요청 머리글(Authorization: Bearer)로 보낸다.
한국 개봉 기록은 기준 날짜를 고정값(2020-01-01) 대신 유형별 범위로 받는다.
이미지 목록 · 사람 정보 · discover를 더했다.
"""

from ..config import get_settings
from . import http

TMDB = "https://api.themoviedb.org/3"
KR_RELEASE_TYPES = (2, 3)        # 2는 극장 제한 개봉, 3은 극장 정식 개봉


class TmdbError(RuntimeError):
    pass


def tmdb(path: str, language: str | None = "ko-KR", **params) -> dict:
    """TMDB에 묻는다. 200이 아니면 TmdbError를 낸다."""
    if language:
        params["language"] = language
    token = get_settings().tmdb_token
    headers = {"Authorization": f"Bearer {token}"} if token else None
    r = http.get(f"{TMDB}{path}", params=params, headers=headers, ok_only=False)
    if r is None:
        raise TmdbError(f"{path}: TMDB에 닿지 못했다")
    if r.status_code != 200:
        try:
            msg = r.json().get("status_message", "")
        except ValueError:
            msg = ""
        raise TmdbError(f"{path}: {r.status_code} {msg}".strip())
    return r.json()


def search_movie(title: str, year: int | None = None) -> list[dict]:
    """제목으로 찾는다. 연도로 못 찾으면 연도 없이 한 번 더 찾는다."""
    params: dict = {"query": title}
    if year:
        params["year"] = year
    hits = tmdb("/search/movie", **params).get("results", [])
    if not hits and year:
        hits = tmdb("/search/movie", query=title).get("results", [])
    return hits


def movie_detail(movie_id: int) -> dict:
    """상세 + 출연 · 제작진(credits) + 다른 사이트 번호(external_ids). 요청 1회."""
    return tmdb(f"/movie/{movie_id}", append_to_response="credits,external_ids")


def movie_credits(movie_id: int) -> dict:
    return tmdb(f"/movie/{movie_id}/credits")


def person(person_id: int) -> dict:
    """사람 정보. also_known_as에 한국어 이름이 있을 때가 많다."""
    return tmdb(f"/person/{person_id}")


def kr_release(movie_id: int, start: str, end: str) -> dict:
    """한국 극장 개봉 기록을 전부 본다.
    범위(start ~ end) 안의 첫 날짜를 쓴다. 범위 안에 없으면 가장 이른 날짜를 둔다(거르기에서 걸린다).
    범위 안 날짜보다 앞선 한국 기록이 있으면 재개봉이다."""
    out = {"date": None, "first": None, "rerelease": False, "cert": None}
    try:
        data = tmdb(f"/movie/{movie_id}/release_dates", language="en-US")
    except TmdbError:
        return out
    for row in data.get("results", []):
        if row.get("iso_3166_1") != "KR":
            continue
        dates = []
        for rel in row.get("release_dates", []):
            d = (rel.get("release_date") or "")[:10]
            if rel.get("type") in KR_RELEASE_TYPES and d:
                dates.append(d)
            if rel.get("certification") and not out["cert"]:
                out["cert"] = rel["certification"]
        dates.sort()
        if dates:
            inside = [d for d in dates if start <= d <= end]
            out["first"] = dates[0]
            out["date"] = inside[0] if inside else dates[0]
            out["rerelease"] = bool(inside) and dates[0] < start
        return out
    return out


def director_works(person_id: int, exclude_id: int, this_date: str,
                   limit: int = 4) -> tuple[list[str], list[str]]:
    """감독의 다른 작품을 연도와 함께 돌려준다. 이 영화보다 앞 것과 뒤 것을 나눈다."""
    try:
        data = tmdb(f"/person/{person_id}/movie_credits")
    except TmdbError:
        return [], []
    works = [c for c in data.get("crew", [])
             if c.get("job") == "Director" and c.get("id") != exclude_id
             and c.get("release_date") and c.get("title")]
    works.sort(key=lambda c: c["release_date"], reverse=True)
    before = [f"{c['title']}({c['release_date'][:4]})" for c in works
              if this_date and c["release_date"] < this_date][:limit]
    after = [f"{c['title']}({c['release_date'][:4]})" for c in works
             if this_date and c["release_date"] > this_date][:limit]
    return before, after


def movie_images(movie_id: int) -> dict:
    """포스터(posters) · 스틸컷(backdrops) 목록. 한국어판 · 글자 없는 판 · 영어판만 받는다."""
    return tmdb(f"/movie/{movie_id}/images", language=None, include_image_language="ko,null,en")


def discover(**params) -> dict:
    return tmdb("/discover/movie", **params)

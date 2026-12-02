"""Wikidata. 판 0.1

예전 V3.7의 fetch_wikidata를 그대로 옮겼다. 요청은 http.get(호스트 간격)으로 보낸다.
"""

from . import http
from .text import has_hangul, name_key

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
# Wikidata 속성 → 칸 이름. 사람 · 작품 · 곳은 한국어 레이블만 쓴다
WIKIDATA_PROPS = {"P144": "원작", "P58": "각본", "P86": "음악", "P344": "촬영",
                  "P1040": "편집", "P915": "촬영지", "P840": "배경 장소"}


def _claim_ids(claims: dict, prop: str, limit: int | None = None) -> list[str]:
    """속성 값 중 항목 번호(Q…)만 차례대로 모은다."""
    out: list[str] = []
    for c in claims.get(prop, []):
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id") and v["id"] not in out:
            out.append(v["id"])
    return out[:limit] if limit else out


def empty() -> dict:
    out: dict = {"ok": False, "kowiki": None, "enwiki": None, "jawiki": None, "감독": [], "이름표": {}}
    out.update({name: [] for name in WIKIDATA_PROPS.values()})
    return out


def fetch_wikidata(qid: str | None) -> dict:
    """Wikidata에서 위키 문서 제목과 만든 사람 · 장소 사실을 가져온다. 요청 2회(wbgetentities).
    1회째(sitelinks · claims)로 문서 제목(kowiki · enwiki · jawiki)과 원작 · 각본 · 음악 · 촬영 · 편집 · 촬영지 · 배경 장소를 받고,
    2회째(labels, ko|en|ja)로 이름을 푼다. 감독 · 출연도 같은 요청에 넣어 원어 이름 → 한국어 이름 표(이름표)를 만든다.
    한국어 레이블이 없거나 한글이 아닌 것은 버린다. ok가 거짓이면 Wikidata를 못 읽은 것이다.
    없는 항목(missing)이면 ok를 거짓으로 둔다. 그래야 한국어 위키를 제목으로 찾는다."""
    out = empty()
    if not qid:
        return out
    r = http.get(WIKIDATA_API, params={"action": "wbgetentities", "ids": qid, "props": "sitelinks|claims",
                                       "sitefilter": "kowiki|enwiki|jawiki", "format": "json"}, timeout=25)
    if r is None:
        return out
    try:
        ents = r.json().get("entities", {})
    except ValueError:
        return out
    e = ents.get(qid) or next(iter(ents.values()), {})      # 합쳐진 항목이면 다른 번호로 온다
    if not e or "missing" in e:
        return out
    out["ok"] = True
    sl = e.get("sitelinks") or {}
    for k in ("kowiki", "enwiki", "jawiki"):
        out[k] = (sl.get(k) or {}).get("title")
    cl = e.get("claims") or {}
    facts = {name: _claim_ids(cl, p, 4) for p, name in WIKIDATA_PROPS.items()}
    dir_ids, cast_ids = _claim_ids(cl, "P57", 4), _claim_ids(cl, "P161", 30)
    ids = list(dict.fromkeys(sum(facts.values(), []) + dir_ids + cast_ids))[:50]   # 한 번에 50개까지
    if not ids:
        return out
    r = http.get(WIKIDATA_API, params={"action": "wbgetentities", "ids": "|".join(ids), "props": "labels",
                                       "languages": "ko|en|ja", "format": "json"}, timeout=25)
    if r is None:
        return out
    try:
        ents = r.json().get("entities", {})
    except ValueError:
        return out
    labels = {q: {lang: v.get("value", "") for lang, v in (x.get("labels") or {}).items()}
              for q, x in ents.items()}

    def ko(q: str) -> str | None:
        v = labels.get(q, {}).get("ko", "")
        return v if has_hangul(v) else None

    for name, qs in facts.items():
        out[name] = [ko(q) for q in qs if ko(q)]
    out["감독"] = [ko(q) for q in dir_ids if ko(q)]
    for q in dir_ids + cast_ids:                            # 원어 이름(en · ja 레이블) → 한국어 이름
        k = ko(q)
        if not k:
            continue
        for lang in ("en", "ja", "ko"):
            if labels.get(q, {}).get(lang):
                out["이름표"][name_key(labels[q][lang])] = k
    return out

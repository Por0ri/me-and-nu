"""PostgreSQL 저장. 판 0.1

영화 전용 데이터베이스(menu_movie_agent)에 네 표를 둔다. 애니 표와 이름이 겹치지 않게 movie_로 시작한다.
- movie_materials: TMDB 번호 + 유형이 키. 재료는 JSONB로 통째로 둔다. 통과 못 한 영화도 거른 이유와 함께 남긴다.
  같은 영화를 다시 모으면 덮어쓴다.
- movie_images: 고른 포스터 · 스틸컷. TMDB 번호 + 이미지 경로가 키. 유형과 상관없이 영화마다 한 벌이다.
- movie_contents: 만든 콘텐츠 한 편(상세 콘텐츠 · 검수 기록 · 비용). 같은 영화로 여러 번 만들 수 있어서 번호를 따로 매긴다.
- movie_content_cards: 카드 한 장. 그린 카드 PNG(1308×1632)를 그대로 넣는다. 애니 에이전트와 같은 방식이다.
PostgreSQL이 꺼져 있으면 켜는 방법을 알려 주는 오류를 낸다. 클라우드 작업 공간은 다시 켜질 때마다 꺼진다.
"""

import json

import psycopg
from psycopg.types.json import Jsonb

from .config import get_settings
from .models import Collected

SCHEMA = """
CREATE TABLE IF NOT EXISTS movie_materials (
    tmdb_id          integer          NOT NULL,
    kind             text             NOT NULL CHECK (kind IN ('review', 'info')),
    title            text             NOT NULL,
    passed           boolean          NOT NULL,
    reject_reason    text,
    material         jsonb,
    elapsed_sec      double precision NOT NULL,
    requests_by_host jsonb            NOT NULL DEFAULT '{}'::jsonb,
    llm_usd          double precision NOT NULL DEFAULT 0,
    collected_at     timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (tmdb_id, kind)
);

CREATE TABLE IF NOT EXISTS movie_images (
    tmdb_id      integer          NOT NULL,
    file_path    text             NOT NULL,
    image_kind   text             NOT NULL CHECK (image_kind IN ('poster', 'still')),
    language     text,
    width        integer          NOT NULL,
    height       integer          NOT NULL,
    vote_average double precision,
    source_url   text             NOT NULL,
    local_path   text,
    sort_order   integer          NOT NULL,
    PRIMARY KEY (tmdb_id, file_path)
);

CREATE TABLE IF NOT EXISTS movie_contents (
    id             bigserial        PRIMARY KEY,
    tmdb_id        integer          NOT NULL,
    kind           text             NOT NULL CHECK (kind IN ('review', 'info')),
    passed         boolean          NOT NULL,
    detail_title   text             NOT NULL,
    detail         text             NOT NULL,
    angle          text,
    plan           jsonb,
    review_rounds  jsonb            NOT NULL,
    calls          integer          NOT NULL,
    llm_usd        double precision NOT NULL,
    elapsed_sec    double precision NOT NULL,
    model          text             NOT NULL,
    prompt_version text             NOT NULL,
    created_at     timestamptz      NOT NULL DEFAULT now(),
    FOREIGN KEY (tmdb_id, kind) REFERENCES movie_materials (tmdb_id, kind)
);

CREATE TABLE IF NOT EXISTS movie_content_cards (
    content_id bigint  NOT NULL REFERENCES movie_contents (id) ON DELETE CASCADE,
    page       integer NOT NULL,
    title      text    NOT NULL,
    body       text    NOT NULL,
    image_path text,
    png        bytea   NOT NULL,
    PRIMARY KEY (content_id, page)
);
"""


class DatabaseDown(RuntimeError):
    pass


def connect(url: str | None = None) -> psycopg.Connection:
    try:
        return psycopg.connect(url or get_settings().database_url)
    except psycopg.OperationalError as e:
        raise DatabaseDown(
            "PostgreSQL에 연결하지 못했다. 꺼져 있으면 `pg_ctlcluster 16 main start`로 켠다. "
            f"데이터베이스가 없으면 `createdb menu_movie_agent`로 만든다. ({e})") from e


def init_db(url: str | None = None) -> None:
    with connect(url) as conn:
        conn.execute(SCHEMA)


def save(c: Collected, url: str | None = None) -> None:
    """한 편을 저장한다. 이미지는 이번에 고른 것으로 바꾼다(이번에 이미지를 안 봤으면 그대로 둔다)."""
    material = json.loads(c.material.model_dump_json()) if c.material else None
    with connect(url) as conn:
        conn.execute(
            """INSERT INTO movie_materials (tmdb_id, kind, title, passed, reject_reason, material,
                                            elapsed_sec, requests_by_host, llm_usd, collected_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (tmdb_id, kind) DO UPDATE SET
                 title = EXCLUDED.title, passed = EXCLUDED.passed, reject_reason = EXCLUDED.reject_reason,
                 material = EXCLUDED.material, elapsed_sec = EXCLUDED.elapsed_sec,
                 requests_by_host = EXCLUDED.requests_by_host, llm_usd = EXCLUDED.llm_usd,
                 collected_at = EXCLUDED.collected_at""",
            (c.tmdb_id, c.kind, c.title, c.passed, c.reject_reason,
             Jsonb(material) if material is not None else None,
             c.elapsed_sec, Jsonb(c.requests_by_host), c.llm_usd, c.collected_at))
        if c.images:
            conn.execute("DELETE FROM movie_images WHERE tmdb_id = %s", (c.tmdb_id,))
            for i, img in enumerate(c.images):
                conn.execute(
                    """INSERT INTO movie_images (tmdb_id, file_path, image_kind, language, width, height,
                                                 vote_average, source_url, local_path, sort_order)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (c.tmdb_id, img.file_path, img.image_kind, img.language, img.width, img.height,
                     img.vote_average, img.source_url, img.local_path, i))


def collected_ids(kind: str, url: str | None = None) -> set[int]:
    """이 유형으로 이미 모은 TMDB 번호. 무작위 뽑기에서 뺀다."""
    with connect(url) as conn:
        return {r[0] for r in conn.execute("SELECT tmdb_id FROM movie_materials WHERE kind = %s", (kind,))}


def load_rows(kind: str | None = None, limit: int | None = None, url: str | None = None) -> list[dict]:
    """결과 표에 쓸 줄. 최근에 모은 것부터."""
    sql = """SELECT m.tmdb_id, m.kind, m.title, m.passed, m.reject_reason, m.material, m.elapsed_sec,
                    m.requests_by_host, m.llm_usd, m.collected_at,
                    count(i.file_path) FILTER (WHERE i.image_kind = 'poster' AND i.local_path IS NOT NULL),
                    count(i.file_path) FILTER (WHERE i.image_kind = 'still' AND i.local_path IS NOT NULL)
             FROM movie_materials m LEFT JOIN movie_images i ON i.tmdb_id = m.tmdb_id
             WHERE (%(kind)s::text IS NULL OR m.kind = %(kind)s)
             GROUP BY m.tmdb_id, m.kind
             ORDER BY m.collected_at DESC
             LIMIT %(limit)s"""
    cols = ["tmdb_id", "kind", "title", "passed", "reject_reason", "material", "elapsed_sec",
            "requests_by_host", "llm_usd", "collected_at", "posters", "stills"]
    with connect(url) as conn:
        return [dict(zip(cols, r)) for r in conn.execute(sql, {"kind": kind, "limit": limit})]


def save_content(c: dict, cards: list[dict], url: str | None = None) -> int:
    """콘텐츠 한 편과 카드들을 넣고 콘텐츠 번호를 돌려준다.
    c: tmdb_id · kind · passed · detail_title · detail · angle · plan · review_rounds · calls · llm_usd ·
       elapsed_sec · model · prompt_version · (created_at)
    cards: page · title · body · image_path · png(bytes)"""
    with connect(url) as conn:
        row = conn.execute(
            """INSERT INTO movie_contents (tmdb_id, kind, passed, detail_title, detail, angle, plan, review_rounds,
                                           calls, llm_usd, elapsed_sec, model, prompt_version, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()))
               RETURNING id""",
            (c["tmdb_id"], c["kind"], c["passed"], c["detail_title"], c["detail"], c.get("angle"),
             Jsonb(c.get("plan")) if c.get("plan") is not None else None, Jsonb(c["review_rounds"]),
             c["calls"], c["llm_usd"], c["elapsed_sec"], c["model"], c["prompt_version"],
             c.get("created_at"))).fetchone()
        content_id = row[0]
        for k in cards:
            conn.execute(
                """INSERT INTO movie_content_cards (content_id, page, title, body, image_path, png)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (content_id, k["page"], k["title"], k["body"], k.get("image_path"), k["png"]))
    return content_id


def load_contents(url: str | None = None) -> list[dict]:
    """콘텐츠 목록(카드 수 · PNG 크기 합 포함). 최근 것부터."""
    sql = """SELECT c.id, c.tmdb_id, c.kind, m.title, c.passed, c.detail_title, length(c.detail), c.calls,
                    c.llm_usd, c.elapsed_sec, c.prompt_version, c.created_at,
                    count(k.page), coalesce(sum(octet_length(k.png)), 0)
             FROM movie_contents c
             JOIN movie_materials m ON m.tmdb_id = c.tmdb_id AND m.kind = c.kind
             LEFT JOIN movie_content_cards k ON k.content_id = c.id
             GROUP BY c.id, m.title
             ORDER BY c.created_at DESC"""
    cols = ["id", "tmdb_id", "kind", "title", "passed", "detail_title", "detail_chars", "calls", "llm_usd",
            "elapsed_sec", "prompt_version", "created_at", "cards", "png_bytes"]
    with connect(url) as conn:
        return [dict(zip(cols, r)) for r in conn.execute(sql)]

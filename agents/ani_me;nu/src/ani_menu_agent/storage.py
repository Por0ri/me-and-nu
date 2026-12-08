"""PostgreSQL 적재, 이미지 BYTEA 보관, 행사 정보 만료, 탈락 보관을 담당합니다."""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import sqlite3
import sys
import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

from PIL import Image

from ani_menu_agent.agents.content_generation.renderer import OUTPUT_IMAGE_SIZE
from ani_menu_agent.config import get_settings
from ani_menu_agent.cover_history import load_cover_history
from ani_menu_agent.duplicate_detection import duplicate_reason, story_source_key
from ani_menu_agent.goods_publication import illustrated_product_url, set_card_image_labels
from ani_menu_agent.image_selection import distinct_editorial_images, image_visual_keys
from ani_menu_agent.period_cover import composite_photo_sources
from ani_menu_agent.period_repair import evidence_snapshot
from ani_menu_agent.markdown_export import render_detail_markdown
from ani_menu_agent.models import (
    CONTENT_TYPE_LABELS,
    ContentPackage,
    ImageAsset,
    RightsStatus,
    SourceEvidence,
)
from ani_menu_agent.sources.anime_schedule import source_item_digest
from ani_menu_agent.sources.tamashii_dates import TAMASHII_TOPIC_LISTING, is_tamashii_product_url
from ani_menu_agent.policy import POLICY
from ani_menu_agent.erd_storage import (
    initialize_erd_schema,
    update_rendered_refs as update_erd_rendered_refs,
    persist_crawl_dataset as persist_erd_crawl_dataset,
    persist_package as persist_erd_package,
    set_content_status as set_erd_content_status,
)
from ani_menu_agent.pipelines.common.jobs import (
    PipelineJob,
    PipelineJobStatus,
    PipelineLane,
    PipelineStage,
)
from ani_menu_agent.source_freshness import goods_sale_deadline
from ani_menu_agent.source_policy import validate_generation_sources
from ani_menu_agent.sources import load_source_registry
from ani_menu_agent.work_catalog import (
    UnconfirmedPeriodWorkError,
    attach_menu_work_ids,
    refresh_work_catalog_caches,
    rematch_returned_goods,
    resolve_menu_work_ids,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ExpiredFeedContentError(ValueError):
    """The source reports the sale has ended before generation or handoff."""


def discovery_candidate_fingerprint(candidate: dict[str, Any]) -> str:
    """Fingerprint the discovery fields that signal a materially updated lead."""
    identity_fields = (
        "id",
        "url",
        "source_id",
        "title",
        "published_at",
        "summary",
        "content_types",
        "linked_work_title",
        "linked_work_ids",
        "character_name",
        "birthday_mmdd",
        "community_posts",
    )
    payload = {key: candidate.get(key) for key in identity_fields if key in candidate}
    if candidate.get("feed_entry_guid"):
        payload["feed_entry_guid"] = candidate["feed_entry_guid"]
    if candidate.get("publication_basis"):
        payload["publication_basis"] = candidate["publication_basis"]
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _card_overlay_json(card, images: list[ImageAsset] | None = None) -> str:
    """Make the page-to-image/text relationship explicit for frontend consumers."""
    photo_sources = composite_photo_sources(card, images or [])
    return json.dumps(
        {
            "page": card.page,
            "menu_work_ids": card.menu_work_ids,
            "image_key": card.rendered_image_key,
            "image_id": card.image_id,
            **({"source_image_ids": card.source_image_ids, "source_images": photo_sources} if photo_sources else {}),
            **({"image_label": card.image_label} if card.image_label else {}),
            "visual_mode": card.visual_mode,
            "layout_template": card.layout.template,
            "image_region": card.layout.image_box.model_dump(mode="json"),
            "copy_region": card.layout.copy_box.model_dump(mode="json"),
            "text_region": card.layout.text_overlay_box.model_dump(mode="json"),
            "eyebrow": card.eyebrow,
            "title_lines": card.title_lines,
            "body_sentences": card.body_sentences,
        },
        ensure_ascii=False,
    )


_CONTEXT_SPECIFIC_ART_RE = re.compile(
    r"\b(?:goods?|merch(?:andise)?|product|figure|plush|popup|pop[\s-]?up|"
    r"event|campaign|collab(?:oration)?|exhibition|ticket)\b|"
    r"グッズ|商品|物販|ポップアップ|コラボ|展覧会|フィギュア|ぬいぐるみ|アクスタ",
    re.IGNORECASE,
)
_FAN_MADE_ART_RE = re.compile(
    r"\b(?:fan[\s-]?(?:art|made)|meme)\b|ファンアート|二次創作|ミーム",
    re.IGNORECASE,
)


def _classify_legacy_reference_art(
    image: ImageAsset,
    source: SourceEvidence,
    *,
    source_role: str,
    origin_content_type: str | None,
) -> ImageAsset | None:
    """Conservatively label old official same-work images missing asset metadata.

    Older rows predate ``asset_kind`` and deserialize as ``unknown``. Keep those
    rows useful for general same-work editorial cards, but never let a known
    event/goods source become a generic anime illustration.
    """
    if image.asset_kind != "unknown":
        return image
    if source_role != "primary" or origin_content_type in {"event", "goods"}:
        return None
    context = " ".join(
        (
            source.title,
            str(source.url),
            image.source_description,
            str(image.url or ""),
        )
    )
    context = unquote(context)
    if _CONTEXT_SPECIFIC_ART_RE.search(context) or _FAN_MADE_ART_RE.search(context):
        return None
    image_path = unquote(urlparse(str(image.url or "")).path).casefold()
    source_path = unquote(urlparse(str(source.url)).path).casefold()
    kind = (
        "character_art"
        if re.search(r"/characters?/", f"{source_path} {image_path}")
        else "official_key_visual"
    )
    return image.model_copy(
        update={"asset_kind": kind, "asset_metadata_confidence": 0.4}
    )


KST = ZoneInfo("Asia/Seoul")
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
_PSYCOPG_DLL_HANDLES: list[Any] = []


@lru_cache(maxsize=4)
def _load_duplicate_baseline_rows(
    database_path: str,
    database_mtime_ns: int,
    database_size: int,
    wal_mtime_ns: int,
    wal_size: int,
) -> tuple[dict[str, Any], ...]:
    """Read and decode the immutable duplicate baseline once per crawl batch."""
    del database_mtime_ns, database_size, wal_mtime_ns, wal_size  # cache invalidation key
    baseline = Path(database_path)
    try:
        readonly = sqlite3.connect(
            f"{baseline.as_uri()}?mode=ro", uri=True, timeout=10
        )
        readonly.row_factory = sqlite3.Row
        try:
            rows: list[dict[str, Any]] = []
            for table in ("content_drafts", "feed_queue"):
                try:
                    records = readonly.execute(
                        "SELECT request_id, topic, package_json, status "
                        f"FROM {table}"
                    ).fetchall()
                except sqlite3.OperationalError:
                    continue
                for record in records:
                    try:
                        package = json.loads(record["package_json"])
                    except (TypeError, json.JSONDecodeError):
                        continue
                    rows.append(
                        {
                            "request_id": str(record["request_id"]),
                            "topic": str(record["topic"]),
                            "status": str(record["status"]),
                            "package": package,
                        }
                    )
            try:
                records = readonly.execute(
                    "SELECT request_id, topic, package_json, "
                    "'rejected_archived' AS status FROM rejected_archive"
                ).fetchall()
            except sqlite3.OperationalError:
                records = []
            for record in records:
                try:
                    package = json.loads(record["package_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                rows.append(
                    {
                        "request_id": str(record["request_id"]),
                        "topic": str(record["topic"]),
                        "status": "rejected_archived",
                        "package": package,
                    }
                )
            return tuple(rows)
        finally:
            readonly.close()
    except sqlite3.Error as exc:
        raise RuntimeError(
            "중복 기준 SQLite를 읽지 못해 생성을 안전하게 진행할 수 없습니다: "
            f"{baseline}"
        ) from exc


def _prepare_windows_psycopg_dlls() -> None:
    """Load psycopg-binary's bundled OpenSSL dependencies before libpq on Windows."""
    if sys.platform != "win32" or _PSYCOPG_DLL_HANDLES:
        return

    import ctypes
    from importlib.util import find_spec

    spec = find_spec("psycopg_binary")
    if spec is None or spec.origin is None:
        return
    library_dir = Path(spec.origin).parent.parent / "psycopg_binary.libs"
    if not library_dir.is_dir():
        return

    _PSYCOPG_DLL_HANDLES.append(os.add_dll_directory(str(library_dir)))
    for pattern in ("libcrypto-*.dll", "libssl-*.dll", "libpq-*.dll"):
        for library in library_dir.glob(pattern):
            _PSYCOPG_DLL_HANDLES.append(ctypes.WinDLL(str(library)))


class _PostgresConnection:
    """Small DB-API bridge so repository SQL can share qmark placeholders in tests."""

    def __init__(self, connection) -> None:
        self.connection = connection

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, exc_type, exc, traceback):
        return self.connection.__exit__(exc_type, exc, traceback)

    def execute(self, query: str, parameters=()):
        return self.connection.execute(query.replace("?", "%s"), parameters)

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            if statement.strip():
                self.connection.execute(statement)


def _as_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _kst_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=KST)


def _expiration(event_end: str | None) -> str | None:
    """Retention deadline for unreferenced raw capture cache entries."""
    end_date = _as_date(event_end)
    if not end_date:
        return None
    return (
        _kst_start(end_date + timedelta(days=1 + POLICY.default_event_retention_days))
        .astimezone(UTC)
        .isoformat()
    )


def prepare_package_lifecycle(
    package: ContentPackage, now: datetime | None = None, *, require_open_sale: bool = False
) -> ContentPackage:
    """Prepare agent output without assigning a service exposure or disposal date."""
    # A source's sale close can stop new generation or handoff. It never
    # changes a previously handed-off article's visibility in the service.
    if require_open_sale and package.content_type == "goods":
        sale_end = goods_sale_deadline(package.facts)
        moment = now or _utc_now()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        if sale_end is not None and sale_end <= moment:
            raise ExpiredFeedContentError("source_sale_ended")
    package.feed_valid_until = None
    package.purge_at = None
    package.retention_expires_at = None
    return package


class AgentRepository:
    """PostgreSQL repository for crawler records, image bytes, and editorial results."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        database_url: str | None = None,
    ) -> None:
        settings = get_settings()
        self.path: Path | None = None
        self.database_url: str | None = None
        if path is not None:
            configured = path
            assert configured is not None
            self.path = Path(configured)
            if not self.path.is_absolute():
                self.path = Path.cwd() / self.path
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.dialect = "sqlite"
        elif settings.database_backend == "sqlite":
            self.path = Path(settings.database_path or "data/ani_menu_local.sqlite3")
            if not self.path.is_absolute():
                self.path = Path.cwd() / self.path
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.dialect = "sqlite"
        elif database_url or settings.database_url:
            self.database_url = database_url or settings.database_url
            self.dialect = "postgresql"
        elif settings.database_path:
            self.path = Path(settings.database_path)
            if not self.path.is_absolute():
                self.path = Path.cwd() / self.path
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.dialect = "sqlite"
        else:
            raise RuntimeError(
                "PostgreSQL 연결 주소가 없습니다. .env의 ANI_MENU_DATABASE_URL을 설정하세요."
            )
        self.initialize()

    def connect(self):
        if self.dialect == "sqlite":
            assert self.path is not None
            connection = sqlite3.connect(self.path, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            return connection

        _prepare_windows_psycopg_dlls()
        import psycopg
        from psycopg.rows import dict_row

        assert self.database_url is not None
        return _PostgresConnection(
            psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=10)
        )

    def active_content_types(self) -> list[dict[str, str]]:
        """Return the editable, active taxonomy used by generation and feed ranking."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT type_code, label_ko FROM content_types "
                "WHERE active=1 ORDER BY sort_order, type_code"
            ).fetchall()
        return [{"code": row["type_code"], "label_ko": row["label_ko"]} for row in rows]

    def enqueue_pipeline_job(
        self,
        *,
        lane: PipelineLane | str,
        stage: PipelineStage | str,
        idempotency_key: str,
        payload: dict[str, Any],
        request_id: str | None = None,
        available_at: datetime | None = None,
        connection=None,
    ) -> PipelineJob:
        """Insert one durable job; repeated enqueue calls return the original job."""
        lane = PipelineLane(lane)
        stage = PipelineStage(stage)
        key = idempotency_key.strip()
        if not key:
            raise ValueError("pipeline job idempotency_key must not be empty")
        now = _utc_now().isoformat()
        job_id = str(uuid.uuid4())
        ready_at = (available_at or _utc_now()).astimezone(UTC).isoformat()
        with nullcontext(connection) if connection is not None else self.connect() as connection:
            connection.execute(
                "INSERT INTO pipeline_jobs (job_id, lane, stage, idempotency_key, "
                "request_id, status, payload_json, attempts, available_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?) "
                "ON CONFLICT(lane, stage, idempotency_key) DO NOTHING",
                (
                    job_id,
                    lane.value,
                    stage.value,
                    key,
                    request_id,
                    PipelineJobStatus.PENDING.value,
                    json.dumps(payload, ensure_ascii=False),
                    ready_at,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM pipeline_jobs WHERE lane=? AND stage=? AND idempotency_key=?",
                (lane.value, stage.value, key),
            ).fetchone()
        if row is None:
            raise RuntimeError("pipeline job insert succeeded but row could not be loaded")
        return PipelineJob.from_row(row)

    def claim_pipeline_job(
        self,
        *,
        stage: PipelineStage | str,
        worker_id: str,
        lease_seconds: int = 300,
        lane: PipelineLane | str | None = None,
        repair_content_type: str | None = None,
    ) -> PipelineJob | None:
        """Atomically claim the oldest available job, reclaiming expired leases."""
        stage = PipelineStage(stage)
        if not worker_id.strip():
            raise ValueError("worker_id must not be empty")
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        lane_value = PipelineLane(lane).value if lane is not None else None
        now_dt = _utc_now()
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.connect() as connection:
            if self.dialect == "sqlite":
                connection.execute("BEGIN IMMEDIATE")
            where_lane = " AND lane=?" if lane_value else ""
            params: tuple[Any, ...] = (
                (stage.value, now, now, lane_value)
                if lane_value
                else (stage.value, now, now)
            )
            lock_clause = " FOR UPDATE SKIP LOCKED" if self.dialect == "postgresql" else ""
            if repair_content_type:
                where_lane += " AND idempotency_key LIKE ? AND " + self._job_type_sql() + "=?"
                params += ("period-repair:%", repair_content_type)
            row = connection.execute(
                "SELECT job_id FROM pipeline_jobs WHERE stage=? "
                "AND ((status IN ('pending', 'retry') AND available_at<=?) "
                "OR (status='leased' AND lease_expires_at<=?))" + where_lane
                + " ORDER BY available_at, created_at LIMIT 1" + lock_clause,
                params,
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE pipeline_jobs SET status='leased', lease_owner=?, lease_expires_at=?, "
                "attempts=attempts+1, updated_at=? WHERE job_id=?",
                (worker_id, expires, now, row["job_id"]),
            )
            claimed = connection.execute(
                "SELECT * FROM pipeline_jobs WHERE job_id=?", (row["job_id"],)
            ).fetchone()
        return PipelineJob.from_row(claimed) if claimed is not None else None

    def _job_type_sql(self, column: str = "payload_json") -> str:
        if self.dialect == "postgresql":
            return f"({column}::jsonb ->> 'content_type')"
        return f"json_extract({column}, '$.content_type')"

    @staticmethod
    def _repair_reason_sql(column: str) -> str:
        # Both SQLite and PostgreSQL support substr/length. New workers append
        # a QA explanation after the reason code; older workers saved only the code.
        return ("(CASE WHEN substr(" + column + ",1,length('needs_crawler_update:'))='needs_crawler_update:' "
                "THEN 'needs_crawler_update' WHEN substr(" + column + ",1,length('expiry_unresolved_held:'))="
                "'expiry_unresolved_held:' THEN 'expiry_unresolved_held' ELSE " + column + " END)")

    def schedule_period_repair(self, content_type: str) -> None:
        """Materialize one return, including cancelled handoffs from older workers."""
        now = _utc_now().isoformat()
        # Generation may have reclassified a news lead as an event or product.
        # Use the effective type of the hold when a crawler runs just one type.
        effective_type = (
            "COALESCE((SELECT " + self._job_type_sql("a.payload_json") + " FROM agent_records a "
            "WHERE a.request_id=j.request_id AND a.record_kind=CASE WHEN " + self._repair_reason_sql("j.last_error") + "='expiry_unresolved_held' "
            "THEN 'temporal_gate' ELSE 'crawler_return' END ORDER BY a.updated_at DESC LIMIT 1),"
            + self._job_type_sql("j.payload_json") + ")"
        )
        payload = (
            "jsonb_set(j.payload_json::jsonb, '{content_type}', to_jsonb(CAST(? AS text)))::text"
            if self.dialect == "postgresql" else "json_set(j.payload_json, '$.content_type', ?)"
        )
        with self.connect() as db:
            if content_type == "news":
                # A parked job records the version it actually saw. A capture that
                # arrives during the lease is therefore visible on the next scan.
                db.execute(
                    "UPDATE pipeline_jobs SET status='retry', attempts=2, available_at=?, updated_at=? "
                    "WHERE stage='crawl' AND lane='time_sensitive' AND status='cancelled' "
                    "AND last_error LIKE ? AND EXISTS (SELECT 1 FROM agent_records a "
                    "WHERE a.agent_type='information' AND a.record_id=substr(pipeline_jobs.last_error,1,"
                    "length(pipeline_jobs.last_error)-65) AND a.record_kind='episode_evidence_notice' "
                    "AND a.status<>substr(pipeline_jobs.last_error,length(pipeline_jobs.last_error)-63))",
                    (now, now, "official-episode:%"),
                )
            db.execute(
                "INSERT INTO pipeline_jobs (job_id,lane,stage,idempotency_key,request_id,status,"
                "payload_json,attempts,available_at,created_at,updated_at) "
                "SELECT 'period-repair:' || j.job_id,j.lane,'crawl','period-repair:' || j.job_id,"
                "j.request_id,'pending'," + payload + ",0,?,?,? FROM pipeline_jobs j "
                "WHERE j.lane='time_sensitive' AND j.stage IN ('generate','review') "
                "AND j.status IN ('returned','cancelled') AND " + self._repair_reason_sql("j.last_error")
                + " IN ('needs_crawler_update','expiry_unresolved_held') "
                "AND " + effective_type + "=? "
                "AND NOT EXISTS (SELECT 1 FROM pipeline_jobs r WHERE r.job_id='period-repair:' || j.job_id) "
                "AND NOT EXISTS (SELECT 1 FROM pipeline_jobs newer WHERE newer.request_id=j.request_id "
                "AND newer.stage IN ('generate','review') AND newer.created_at>j.created_at) "
                "AND NOT EXISTS (SELECT 1 FROM feed_queue f WHERE f.request_id=j.request_id) "
                "ORDER BY j.created_at,j.job_id LIMIT 1 ON CONFLICT DO NOTHING",
                (content_type, now, now, now, content_type),
            )

    def period_repair_return(self, job: PipelineJob) -> dict:
        origin_id = job.idempotency_key.removeprefix("period-repair:")
        with self.connect() as db:
            origin = db.execute(
                "SELECT " + self._repair_reason_sql("last_error") + " AS reason FROM pipeline_jobs "
                "WHERE job_id=? AND status IN ('returned','cancelled')", (origin_id,)
            ).fetchone()
            if origin is None or origin["reason"] not in {"needs_crawler_update", "expiry_unresolved_held"}:
                return {}
            temporal = origin["reason"] == "expiry_unresolved_held"
            kind = "temporal_gate" if temporal else "crawler_return"
            revision = int(job.payload.get("revision_count", 0))
            query = "SELECT payload_json FROM agent_records WHERE request_id=? AND record_kind=?"
            args = (job.request_id, kind)
            if not temporal:
                query += " AND record_id=?"
                args += (f"crawler-return:{job.request_id}:{revision}",)
            row = db.execute(query + " ORDER BY updated_at DESC LIMIT 1", args).fetchone()
        if not row:
            return {}
        record = json.loads(row["payload_json"])
        if temporal:
            record["issues"] = [{"code": "SOURCE_DATE_UNRESOLVED"}]
        return record

    def release_period_repair(self, job: PipelineJob, worker_id: str) -> None:
        """A cooperative shutdown preserves the remaining attempts and immediately releases the lease."""
        now = _utc_now().isoformat()
        with self.connect() as db:
            db.execute(
                "UPDATE pipeline_jobs SET status='retry', attempts=attempts-1, available_at=?, updated_at=?, "
                "lease_owner=NULL,lease_expires_at=NULL WHERE job_id=? AND status='leased' AND lease_owner=? "
                "AND lease_expires_at>?",
                (now, now, job.job_id, worker_id, now),
            )

    def record_repair_image_exclusions(
        self, job: PipelineJob, worker_id: str, exclusions: list[dict]
    ) -> None:
        """Keep the collector's rights decision even when the request stays on hold."""
        with self.connect() as db:
            db.execute(
                "UPDATE pipeline_jobs SET payload_json=? WHERE job_id=? AND status='leased' "
                "AND lease_owner=? AND lease_expires_at>?",
                (
                    json.dumps({**job.payload, "image_exclusions": exclusions}, ensure_ascii=False),
                    job.job_id,
                    worker_id,
                    _utc_now().isoformat(),
                ),
            )

    def publish_period_repair(
        self,
        job: PipelineJob,
        worker_id: str,
        package: ContentPackage,
        capture: dict,
        payload: dict,
    ) -> bool:
        """Commit new crawler evidence and its generation handoff together, under the current lease."""
        origin_id = job.idempotency_key.removeprefix("period-repair:")
        if job.request_id != package.request_id:
            raise ValueError("Repair must preserve the original request ID")
        with self.connect() as db:
            if self.dialect == "sqlite":
                db.execute("BEGIN IMMEDIATE")
            lock = " FOR UPDATE" if self.dialect == "postgresql" else ""
            claimed = db.execute(
                "SELECT lease_expires_at FROM pipeline_jobs WHERE job_id=? AND lease_owner=? AND status='leased'"
                + lock,
                (job.job_id, worker_id),
            ).fetchone()
            now = _utc_now().isoformat()
            if not claimed or claimed["lease_expires_at"] <= now:
                return False
            latest = db.execute(
                "SELECT job_id,status,last_error FROM pipeline_jobs WHERE request_id=? "
                "AND stage IN ('generate','review') ORDER BY created_at DESC,job_id DESC LIMIT 1" + lock,
                (job.request_id,),
            ).fetchone()
            approved = db.execute(
                "SELECT 1 FROM feed_queue WHERE request_id=?",
                (job.request_id,),
            ).fetchone()
            if (
                latest is None or latest["job_id"] != origin_id or latest["status"] not in {"returned", "cancelled"}
                or str(latest["last_error"] or "").partition(":")[0] not in {"needs_crawler_update", "expiry_unresolved_held"} or approved
            ):
                return False
            # persist_images replaces staged bytes with committed blob references.
            # Keep the caller's capture retryable if any later write rolls back.
            package = package.model_copy(deep=True)
            if package.content_type == "goods":
                previous_source = db.execute(
                    "SELECT payload_json FROM agent_records WHERE agent_type='information' AND record_id=?",
                    (f"source:{package.request_id}:{package.sources[0].id}",),
                ).fetchone()
                old_ids = json.loads(previous_source["payload_json"]).get("menu_work_ids", []) if previous_source else []
                if old_ids and set(old_ids).isdisjoint(package.menu_work_ids):
                    # persist_page_capture replaces old pictures; hide old inferred
                    # claims until persist_information upserts the recollected facts.
                    db.execute(
                        "UPDATE agent_records SET status='rejected' WHERE request_id=? "
                        "AND agent_type='information' AND record_kind='fact'", (package.request_id,),
                    )
            self.persist_page_capture(
                capture,
                package.sources[0].region,
                package.event_end,
                package,
                connection=db,
                capture_request_id=package.request_id,
            )
            schedule_id = f"{package.request_id}-source-schedule"
            if not any(fact.id == schedule_id for fact in package.facts):
                db.execute(
                    "DELETE FROM agent_records WHERE agent_type='information' AND record_id=?",
                    (f"fact:{package.request_id}:{schedule_id}",),
                )
            self.persist_information(package, connection=db)
            self.persist_images(package, connection=db)
            self.enqueue_pipeline_job(
                lane=job.lane,
                stage=PipelineStage.GENERATE,
                idempotency_key=f"{package.request_id}:generate:{job.job_id}",
                request_id=job.request_id,
                payload=payload,
                connection=db,
            )
            db.execute(
                "UPDATE pipeline_jobs SET status='completed',lease_owner=NULL,lease_expires_at=NULL,"
                "last_error=NULL,updated_at=? WHERE job_id=?",
                (now, job.job_id),
            )
        return True

    def finish_pipeline_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        status: PipelineJobStatus | str,
        error: str | None = None,
        retry_after_seconds: int = 0,
        ignore_lost_lease: bool = False,
        draft_status: str | None = None,
    ) -> None:
        """Finish a lease or schedule a retry; stale workers cannot overwrite it."""
        status = PipelineJobStatus(status)
        allowed = {
            PipelineJobStatus.RETRY,
            PipelineJobStatus.COMPLETED,
            PipelineJobStatus.RETURNED,
            PipelineJobStatus.FAILED,
            PipelineJobStatus.CANCELLED,
        }
        if status not in allowed:
            raise ValueError("finished pipeline job status must be terminal or retry")
        if retry_after_seconds < 0:
            raise ValueError("retry_after_seconds must not be negative")
        now_dt = _utc_now()
        available = now_dt + timedelta(seconds=retry_after_seconds)
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE pipeline_jobs SET status=?, available_at=?, lease_owner=NULL, "
                "lease_expires_at=NULL, last_error=?, updated_at=? "
                "WHERE job_id=? AND status='leased' AND lease_owner=? AND lease_expires_at>?",
                (
                    status.value,
                    available.isoformat(),
                    error,
                    now_dt.isoformat(),
                    job_id,
                    worker_id,
                    now_dt.isoformat(),
                ),
            )
            if cursor.rowcount != 1 and not ignore_lost_lease:
                raise RuntimeError("pipeline job lease is missing, expired, or owned by another worker")
            if cursor.rowcount == 1 and draft_status:
                job = connection.execute(
                    "SELECT request_id FROM pipeline_jobs WHERE job_id=?", (job_id,)
                ).fetchone()
                if job["request_id"]:
                    self._set_content_status(connection, job["request_id"], draft_status)

    def renew_pipeline_job_lease(
        self, job_id: str, *, worker_id: str, lease_seconds: int = 300
    ) -> bool:
        """Extend a live lease owned by this worker; return False if ownership was lost."""
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        now_dt = _utc_now()
        with self.connect() as connection:
            cursor = connection.execute(
                "UPDATE pipeline_jobs SET lease_expires_at=?, updated_at=? "
                "WHERE job_id=? AND status='leased' AND lease_owner=? AND lease_expires_at>?",
                (
                    (now_dt + timedelta(seconds=lease_seconds)).isoformat(),
                    now_dt.isoformat(),
                    job_id,
                    worker_id,
                    now_dt.isoformat(),
                ),
            )
        return cursor.rowcount == 1

    def initialize(self) -> None:
        with self.connect() as connection:
            schema = """
                CREATE TABLE IF NOT EXISTS agent_records (
                    agent_type TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    record_kind TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    region TEXT NOT NULL,
                    event_start TEXT,
                    event_end TEXT,
                    valid_until TEXT,
                    expires_at TEXT,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (agent_type, record_id)
                );
                CREATE INDEX IF NOT EXISTS idx_agent_records_expiry
                    ON agent_records(expires_at);
                CREATE INDEX IF NOT EXISTS idx_agent_records_request
                    ON agent_records(request_id);
                CREATE TABLE IF NOT EXISTS pipeline_jobs (
                    job_id TEXT PRIMARY KEY,
                    lane TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_id TEXT,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at TEXT NOT NULL,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (lane, stage, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_pipeline_jobs_claim
                    ON pipeline_jobs(stage, status, available_at, lease_expires_at);
                CREATE INDEX IF NOT EXISTS idx_pipeline_jobs_request_created
                    ON pipeline_jobs(request_id, created_at);
                CREATE TABLE IF NOT EXISTS content_types (
                    type_code TEXT PRIMARY KEY,
                    label_ko TEXT NOT NULL,
                    sort_order INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS rejected_archive (
                    request_id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    content_kind TEXT NOT NULL,
                    content_type TEXT,
                    review_failures INTEGER NOT NULL,
                    reasons_json TEXT NOT NULL,
                    package_json TEXT NOT NULL,
                    archived_at TEXT NOT NULL,
                    purge_at TEXT
                );
                CREATE TABLE IF NOT EXISTS feed_queue (
                    request_id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    content_type TEXT,
                    package_json TEXT NOT NULL,
                    queued_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ready',
                    valid_until TEXT,
                    purge_at TEXT,
                    event_start TEXT,
                    event_end TEXT,
                    event_location TEXT,
                    event_country TEXT,
                    event_region TEXT NOT NULL DEFAULT 'unknown'
                );
                CREATE TABLE IF NOT EXISTS content_drafts (
                    request_id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    content_kind TEXT NOT NULL,
                    content_type TEXT,
                    status TEXT NOT NULL,
                    package_json TEXT NOT NULL,
                    valid_until TEXT,
                    purge_at TEXT,
                    quality_score INTEGER,
                    quality_report_json TEXT,
                    event_start TEXT,
                    event_end TEXT,
                    event_location TEXT,
                    event_country TEXT,
                    event_region TEXT NOT NULL DEFAULT 'unknown',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS content_cards (
                    request_id TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    eyebrow TEXT NOT NULL,
                    title_lines_json TEXT NOT NULL,
                    body_json TEXT NOT NULL,
                    fact_ids_json TEXT NOT NULL,
                    menu_work_ids_json TEXT NOT NULL DEFAULT '[]',
                    image_id TEXT NOT NULL,
                    visual_mode TEXT NOT NULL DEFAULT 'source_image',
                    image_explanation TEXT NOT NULL,
                    layout_json TEXT NOT NULL,
                    rendered_image_key TEXT,
                    overlay_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (request_id, page)
                );
                CREATE TABLE IF NOT EXISTS content_work_links (
                    request_id TEXT NOT NULL,
                    menu_work_id INTEGER NOT NULL,
                    sort_order INTEGER NOT NULL,
                    is_primary INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (request_id, menu_work_id),
                    UNIQUE (request_id, sort_order)
                );
                CREATE TABLE IF NOT EXISTS image_blobs (
                    sha256 TEXT PRIMARY KEY,
                    media_type TEXT NOT NULL,
                    file_size_bytes INTEGER NOT NULL,
                    binary_data BYTEA NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_image_blobs_created
                    ON image_blobs(created_at);
                """
            connection.executescript(schema)
            if self.dialect == "sqlite":
                initialize_erd_schema(connection)
            migrations = {
                "agent_records": {"valid_until": "TEXT"},
                "rejected_archive": {"purge_at": "TEXT", "content_type": "TEXT"},
                "feed_queue": {
                    "valid_until": "TEXT",
                    "purge_at": "TEXT",
                    "content_type": "TEXT",
                    "event_start": "TEXT",
                    "event_end": "TEXT",
                    "event_location": "TEXT",
                    "event_country": "TEXT",
                    "event_region": "TEXT NOT NULL DEFAULT 'unknown'",
                },
                "content_drafts": {
                    "quality_score": "INTEGER",
                    "quality_report_json": "TEXT",
                    "content_type": "TEXT",
                    "event_start": "TEXT",
                    "event_end": "TEXT",
                    "event_location": "TEXT",
                    "event_country": "TEXT",
                    "event_region": "TEXT NOT NULL DEFAULT 'unknown'",
                },
                "content_cards": {
                    "rendered_image_key": "TEXT",
                    "visual_mode": "TEXT NOT NULL DEFAULT 'source_image'",
                    "overlay_json": "TEXT NOT NULL DEFAULT '{}'",
                    "menu_work_ids_json": "TEXT NOT NULL DEFAULT '[]'",
                },
            }
            if self.dialect == "sqlite":
                for table, columns in migrations.items():
                    existing = {
                        row["name"]
                        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
                    }
                    for column, declaration in columns.items():
                        if column not in existing:
                            connection.execute(
                                f"ALTER TABLE {table} ADD COLUMN {column} {declaration}"
                            )
            else:
                for table, columns in migrations.items():
                    for column, declaration in columns.items():
                        connection.execute(
                            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {declaration}"
                        )
            # Older private worker schemas required TEXT even when a date was
            # unknown. Keep their rows intact. Store an empty *internal* field
            # only on legacy engines that cannot relax the constraint in place.
            self._strict_draft_dates = set()
            if self.dialect == "sqlite":
                for field in connection.execute("PRAGMA table_info(content_drafts)").fetchall():
                    name = field["name"]
                    if name in {"valid_until", "purge_at"} and field["notnull"]:
                        if sqlite3.sqlite_version_info >= (3, 53, 0):
                            connection.execute(f"ALTER TABLE content_drafts ALTER COLUMN {name} DROP NOT NULL")
                        else:
                            self._strict_draft_dates.add(name)
            else:
                for field in connection.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema=current_schema() AND table_name='content_drafts' "
                    "AND column_name IN ('valid_until','purge_at') AND is_nullable='NO'"
                ).fetchall():
                    name = field["column_name"]
                    connection.execute(f"ALTER TABLE content_drafts ALTER COLUMN {name} DROP NOT NULL")
            for table in ("content_drafts", "feed_queue"):
                for row in connection.execute(
                    f"SELECT request_id, package_json FROM {table}"
                ).fetchall():
                    try:
                        package_data = json.loads(row["package_json"])
                    except (TypeError, json.JSONDecodeError):
                        continue
                    event_region = package_data.get("event_region") or "unknown"
                    if event_region not in {"domestic", "overseas", "unknown"}:
                        event_region = "unknown"
                    connection.execute(
                        f"UPDATE {table} SET event_start=COALESCE(event_start, ?), "
                        "event_end=COALESCE(event_end, ?), "
                        "event_location=COALESCE(event_location, ?), "
                        "event_country=COALESCE(event_country, ?), "
                        "event_region=CASE WHEN event_region='unknown' "
                        "THEN ? ELSE event_region END WHERE request_id=?",
                        (
                            package_data.get("event_start"),
                            package_data.get("event_end"),
                            package_data.get("event_location"),
                            package_data.get("event_country"),
                            event_region,
                            row["request_id"],
                        ),
                    )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_records_valid_until "
                "ON agent_records(valid_until)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_content_drafts_purge ON content_drafts(purge_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_content_drafts_type_status "
                "ON content_drafts(content_type, status)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_feed_queue_type_status "
                "ON feed_queue(content_type, status, queued_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_feed_queue_event_region_dates "
                "ON feed_queue(event_region, event_start, event_end)"
            )
            for order, (content_type, label) in enumerate(CONTENT_TYPE_LABELS.items(), start=1):
                connection.execute(
                    "INSERT INTO content_types (type_code, label_ko, sort_order, active) "
                    "VALUES (?, ?, ?, 1) ON CONFLICT(type_code) DO NOTHING",
                    (content_type.value, label, order),
                )
            # The public taxonomy is now `review`; migrate legacy package and index values.
            connection.execute("DELETE FROM content_types WHERE type_code='review_analysis'")
            # `behind` remains a model alias so old payloads can be read, but it is
            # no longer an active feed type; new and legacy records route as humor.
            connection.execute("UPDATE content_types SET active=0 WHERE type_code='behind'")
            for table in ("content_drafts", "feed_queue", "rejected_archive"):
                country_column = "event_country" if table != "rejected_archive" else "NULL"
                rows = connection.execute(
                    f"SELECT request_id, content_type, {country_column} AS event_country, "
                    f"package_json FROM {table}"
                ).fetchall()
                for row in rows:
                    try:
                        package_data = json.loads(row["package_json"])
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if row["content_type"] and not package_data.get("content_type"):
                        package_data["content_type"] = row["content_type"]
                    package = ContentPackage.model_validate(package_data)
                    code = package.content_type
                    country = package.event_country
                    if row["content_type"] == "review_analysis":
                        code = "review"
                    elif code == "behind":
                        code = "humor"
                    if code != row["content_type"] or country != row["event_country"]:
                        # Keep unmodeled legacy fields (for example archived
                        # cards/sources) intact when normalizing only taxonomy
                        # and event-country values.
                        package_data["content_type"] = code
                        package_data["event_country"] = country
                        serialized_package = json.dumps(package_data, ensure_ascii=False)
                        if table == "rejected_archive":
                            connection.execute(
                                "UPDATE rejected_archive SET content_type=?, package_json=? "
                                "WHERE request_id=?",
                                (code, serialized_package, row["request_id"]),
                            )
                        else:
                            connection.execute(
                                f"UPDATE {table} SET content_type=?, event_country=?, "
                                "package_json=? "
                                "WHERE request_id=?",
                                (code, country, serialized_package, row["request_id"]),
                            )
            for row in connection.execute(
                "SELECT agent_type, record_id, payload_json FROM agent_records"
            ).fetchall():
                try:
                    payload = json.loads(row["payload_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                changed = False
                if payload.get("content_type") == "behind":
                    payload["content_type"] = "humor"
                    changed = True
                payload_content_types = payload.get("content_types")
                if isinstance(payload_content_types, list) and "behind" in payload_content_types:
                    payload["content_types"] = list(
                        dict.fromkeys(
                            "humor" if code == "behind" else code
                            for code in payload_content_types
                        )
                    )
                    changed = True
                if changed:
                    connection.execute(
                        "UPDATE agent_records SET payload_json=? "
                        "WHERE agent_type=? AND record_id=?",
                        (
                            json.dumps(payload, ensure_ascii=False),
                            row["agent_type"],
                            row["record_id"],
                        ),
                    )
            for table in ("content_drafts", "feed_queue", "rejected_archive"):
                rows = connection.execute(
                    f"SELECT request_id, package_json FROM {table} WHERE content_type IS NULL"
                ).fetchall()
                for row in rows:
                    try:
                        content_type = json.loads(row["package_json"]).get("content_type")
                    except (TypeError, json.JSONDecodeError):
                        content_type = None
                    if content_type:
                        connection.execute(
                            f"UPDATE {table} SET content_type=? WHERE request_id=?",
                            (content_type, row["request_id"]),
                        )

    def prepare_lifecycle(self, package: ContentPackage) -> ContentPackage:
        return prepare_package_lifecycle(package)

    def get_work_content_counts(self) -> dict[int, dict[str, int]]:
        """Return generated/ready counts per canonical work; this never caps generation."""
        query = """
            SELECT links.menu_work_id,
                   COUNT(DISTINCT drafts.request_id) AS draft_count,
                   COUNT(DISTINCT queue.request_id) AS ready_count
            FROM content_work_links AS links
            LEFT JOIN content_drafts AS drafts
              ON drafts.request_id = links.request_id
            LEFT JOIN feed_queue AS queue
              ON queue.request_id = links.request_id AND queue.status = 'ready'
            GROUP BY links.menu_work_id
        """
        with self.connect() as connection:
            rows = connection.execute(query).fetchall()
        return {
            int(row["menu_work_id"]): {
                "draft_count": int(row["draft_count"] or 0),
                "ready_count": int(row["ready_count"] or 0),
            }
            for row in rows
        }

    def upsert_record(
        self,
        *,
        agent_type: str,
        record_id: str,
        record_kind: str,
        package: ContentPackage,
        payload: dict[str, Any],
        status: str = "collected",
        connection=None,
    ) -> None:
        now = _utc_now().isoformat()
        prepare_package_lifecycle(package)
        query = """
                INSERT INTO agent_records (
                    agent_type, record_id, record_kind, request_id, topic, region,
                    event_start, event_end, valid_until, expires_at, status, payload_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_type, record_id) DO UPDATE SET
                    record_kind=excluded.record_kind,
                    request_id=excluded.request_id,
                    topic=excluded.topic,
                    region=excluded.region,
                    event_start=excluded.event_start,
                    event_end=excluded.event_end,
                    valid_until=excluded.valid_until,
                    expires_at=excluded.expires_at,
                    status=excluded.status,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """
        params = (
            agent_type,
            record_id,
            record_kind,
            package.request_id,
            package.topic,
            package.audience_region,
            package.event_start,
            package.event_end,
            package.feed_valid_until,
            None,
            status,
            json.dumps(payload, ensure_ascii=False),
            now,
            now,
        )
        if connection is not None:
            connection.execute(query, params)
        else:
            with self.connect() as db:
                db.execute(query, params)

    def persist_information(self, package: ContentPackage, *, connection=None) -> int:
        count = 0
        for source in package.sources:
            source_payload = source.model_dump(mode="json")
            source_payload["menu_work_ids"] = list(package.menu_work_ids)
            source_payload["work_match_evidence"] = [
                item.model_dump(mode="json") for item in package.work_match_evidence
            ]
            self.upsert_record(
                agent_type="information",
                record_id=f"source:{package.request_id}:{source.id}",
                record_kind="source",
                package=package,
                payload=source_payload,
                connection=connection,
            )
            count += 1
        for fact in package.facts:
            self.upsert_record(
                agent_type="information",
                record_id=f"fact:{package.request_id}:{fact.id}",
                record_kind="fact",
                package=package,
                payload=fact.model_dump(mode="json"),
                connection=connection,
            )
            count += 1
        return count

    def persist_humor(self, package: ContentPackage) -> int:
        count = 0
        for source in package.sources:
            source_payload = source.model_dump(mode="json")
            source_payload["menu_work_ids"] = list(package.menu_work_ids)
            source_payload["work_match_evidence"] = [
                item.model_dump(mode="json") for item in package.work_match_evidence
            ]
            self.upsert_record(
                agent_type="humor",
                record_id=f"source:{package.request_id}:{source.id}",
                record_kind="trend_source",
                package=package,
                payload=source_payload,
                status="trend_only",
            )
            count += 1
        for fact in package.facts:
            self.upsert_record(
                agent_type="humor",
                record_id=f"idea:{package.request_id}:{fact.id}",
                record_kind="humor_idea",
                package=package,
                payload=fact.model_dump(mode="json"),
                status="needs_editorial_review",
            )
            count += 1
        return count

    def persist_images(self, package: ContentPackage, *, connection=None) -> int:
        with nullcontext(connection) if connection is not None else self.connect() as connection:
            for index, image in enumerate(package.images):
                binary_data = image.content_bytes
                source_path = Path(image.local_path) if image.local_path else None
                if source_path and not source_path.is_absolute():
                    source_path = Path.cwd() / source_path
                if binary_data is None and source_path and source_path.is_file():
                    binary_data = source_path.read_bytes()
                if binary_data is not None:
                    if len(binary_data) > MAX_IMAGE_BYTES:
                        raise ValueError("이미지 파일이 20MB 제한을 초과합니다.")
                    try:
                        with Image.open(io.BytesIO(binary_data)) as decoded:
                            width, height = decoded.size
                            image_format = decoded.format
                            decoded.verify()
                    except Exception as exc:
                        raise ValueError("정상적인 이미지 바이너리가 아닙니다.") from exc
                    if image_format not in {"JPEG", "PNG", "WEBP", "GIF"}:
                        raise ValueError(f"지원하지 않는 이미지 포맷입니다: {image_format}")
                    if width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
                        raise ValueError("이미지 픽셀 수가 4천만 제한을 초과합니다.")
                    file_hash = hashlib.sha256(binary_data).hexdigest()
                    media_type = (
                        image.media_type
                        or (mimetypes.guess_type(str(source_path))[0] if source_path else None)
                        or "application/octet-stream"
                    )
                    connection.execute(
                        "INSERT INTO image_blobs "
                        "(sha256, media_type, file_size_bytes, binary_data, created_at) "
                        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(sha256) DO NOTHING",
                        (
                            file_hash,
                            media_type,
                            len(binary_data),
                            binary_data,
                            _utc_now().isoformat(),
                        ),
                    )
                    package.images[index] = image.model_copy(
                        update={
                            "storage_key": file_hash,
                            "fingerprint": image.fingerprint or file_hash,
                            "media_type": media_type,
                            "file_size_bytes": len(binary_data),
                            "local_path": None,
                            "content_bytes": None,
                            "download_status": "downloaded",
                            "download_error": None,
                            "width": image.width or width,
                            "height": image.height or height,
                        }
                    )
                image = package.images[index]
                self.upsert_record(
                    agent_type="image",
                    record_id=f"image:{package.request_id}:{image.id}",
                    record_kind="image_asset",
                    package=package,
                    payload=image.model_dump(mode="json"),
                    status=image.rights_status.value,
                    connection=connection,
                )
        return len(package.images)

    def get_image_bytes(self, storage_key: str) -> tuple[bytes, str] | None:
        """Return a stored image's bytes and media type for rendering or feed delivery."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT binary_data, media_type FROM image_blobs WHERE sha256=?",
                (storage_key,),
            ).fetchone()
        if not row:
            return None
        return bytes(row["binary_data"]), row["media_type"]

    def persist_rendered_cards(
        self,
        package: ContentPackage,
        png_by_page: dict[int, bytes],
    ) -> ContentPackage:
        """Store one verified 1308×1632 PNG per card and attach its content-addressed key."""
        expected_pages = {card.page for card in package.cards}
        if set(png_by_page) != expected_pages:
            raise ValueError("렌더 PNG 페이지가 카드 페이지와 일치하지 않습니다.")
        with self.connect() as connection:
            for index, card in enumerate(package.cards):
                binary_data = png_by_page[card.page]
                try:
                    with Image.open(io.BytesIO(binary_data)) as decoded:
                        width, height = decoded.size
                        image_format = decoded.format
                        decoded.verify()
                except Exception as exc:
                    raise ValueError(
                        f"{card.page}장 렌더 파일을 이미지로 읽을 수 없습니다."
                    ) from exc
                if image_format != "PNG" or (width, height) != OUTPUT_IMAGE_SIZE:
                    raise ValueError(
                        f"{card.page}장 렌더는 "
                        f"{OUTPUT_IMAGE_SIZE[0]}×{OUTPUT_IMAGE_SIZE[1]} PNG여야 합니다. "
                        f"현재 {image_format} {width}×{height}"
                    )
                if len(binary_data) > MAX_IMAGE_BYTES:
                    raise ValueError(f"{card.page}장 PNG가 20MB 제한을 초과합니다.")
                storage_key = hashlib.sha256(binary_data).hexdigest()
                connection.execute(
                    "INSERT INTO image_blobs "
                    "(sha256, media_type, file_size_bytes, binary_data, created_at) "
                    "VALUES (?, 'image/png', ?, ?, ?) ON CONFLICT(sha256) DO NOTHING",
                    (storage_key, len(binary_data), binary_data, _utc_now().isoformat()),
                )
                package.cards[index] = card.model_copy(
                    update={
                        "rendered_image_key": storage_key,
                        "rendered_width": width,
                        "rendered_height": height,
                    }
                )
        return package

    def update_rendered_card_refs(self, package: ContentPackage) -> None:
        """Attach preview-rendered keys to existing records without changing queue order/status."""
        if package.content_type in {"event", "news"}:
            set_card_image_labels(package)
        package_json = package.model_dump_json()
        with self.connect() as connection:
            for table in ("content_drafts", "feed_queue", "rejected_archive"):
                connection.execute(
                    f"UPDATE {table} SET package_json=? WHERE request_id=?",
                    (package_json, package.request_id),
                )
            for card in package.cards:
                connection.execute(
                    "UPDATE content_cards SET rendered_image_key=?, layout_json=?, overlay_json=?, image_explanation=?, eyebrow=? "
                    "WHERE request_id=? AND page=?",
                    (card.rendered_image_key, card.layout.model_dump_json(),
                     _card_overlay_json(card, package.images), card.image_explanation, card.eyebrow,
                     package.request_id, card.page),
                )
            if self.dialect == "sqlite":
                update_erd_rendered_refs(connection, package)

    def prior_cover_image_fingerprints(self, *, exclude_request_id: str) -> list[str]:
        """Return visual identities used on another content's first card only."""
        # Revalidate the Worker snapshot for every generation/revision. This is
        # cover-only history; it does not alter whole-content duplicate lookup.
        fingerprints: set[str] = {
            key for entry in load_cover_history() if entry.request_id != exclude_request_id
            for key in entry.visual_keys
        }
        with self.connect() as connection:
            rows = []
            for table in ("content_drafts", "feed_queue", "rejected_archive"):
                rows.extend(connection.execute(
                    f"SELECT request_id, package_json FROM {table} WHERE request_id<>?",
                    (exclude_request_id,),
                ).fetchall())
        for row in rows:
            try:
                stored = json.loads(row["package_json"])
                cards = sorted(stored.get("cards", []), key=lambda item: item.get("page", 0))
                if not cards:
                    continue
                cover = cards[0]
                cover_ids = set((cover.get("layout") or {}).get("supplemental_image_ids") or [])
                cover_ids.add(cover.get("image_id"))
                for payload in stored.get("images", []):
                    if payload.get("id") in cover_ids:
                        fingerprints.update(image_visual_keys(ImageAsset.model_validate(payload)))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        return sorted(fingerprints)

    def recent_copy_examples(
        self,
        *,
        exclude_request_id: str,
        limit: int = 6,
    ) -> list[dict[str, str]]:
        """Return recent cover/ending copy so the writer can avoid repeating its shape."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT request_id, topic, package_json FROM content_drafts "
                "WHERE request_id<>? ORDER BY updated_at DESC LIMIT ?",
                (exclude_request_id, max(limit * 4, limit)),
            ).fetchall()

        examples: list[dict[str, str]] = []
        for row in rows:
            try:
                stored_package = json.loads(row["package_json"])
                cards = stored_package.get("cards", [])
            except (TypeError, json.JSONDecodeError):
                continue
            if not cards:
                continue
            cards = sorted(cards, key=lambda card: card.get("page", 0))
            cover, ending = cards[0], cards[-1]

            def copy_text(card: dict[str, Any]) -> str:
                title = " ".join(card.get("title_lines", []))
                body = " ".join(card.get("body_sentences", []))
                return f"{title} {body}".strip()[:180]

            examples.append(
                {
                    "topic": row["topic"],
                    "cover": copy_text(cover),
                    "ending": copy_text(ending),
                    "editorial_angle": stored_package.get("editorial_angle", ""),
                    "cover_mode": stored_package.get("cover_mode", ""),
                    "ending_mode": stored_package.get("ending_mode", ""),
                }
            )
            if len(examples) >= limit:
                break
        return examples

    def find_duplicate_content(
        self,
        package: ContentPackage,
        *,
        retry_same_request: bool = False,
        exclude_returned_request: bool = False,
    ) -> dict[str, str] | None:
        """Find an existing same-work story before spending tokens on card generation."""
        with self.connect() as connection:
            source = package.sources[0] if package.sources else None
            if source and source.id == "anime_schedule_rss" and source.feed_entry_guid:
                legacy_id = f"crawl-{source_item_digest(source.id, str(source.url))[:14]}"
                queued = connection.execute(
                    "SELECT 1 FROM pipeline_jobs WHERE request_id=? AND stage='generate' "
                    "AND status IN ('pending', 'leased', 'retry', 'completed') LIMIT 1",
                    (legacy_id,),
                ).fetchone()
                if queued:
                    # An old package can be waiting without a draft. Older collectors
                    # sometimes preserved the episode headline only in candidate_attempt.
                    current_key = story_source_key(source.model_dump(mode="json"))
                    old_rows = connection.execute(
                        "SELECT record_kind,payload_json FROM agent_records WHERE "
                        "(record_kind='source' AND request_id=?) OR (record_kind='candidate_attempt' AND topic=?)",
                        (legacy_id, source.title),
                    ).fetchall()
                    for row in old_rows:
                        old = json.loads(row["payload_json"])
                        if row["record_kind"] == "candidate_attempt":
                            if old.get("request_id") != legacy_id:
                                continue
                            old = {
                                "source_id": old.get("source_id"),
                                "url": old.get("candidate_url"),
                                "title": old.get("candidate_title"),
                            }
                        if story_source_key(old) == current_key:
                            return {"request_id": legacy_id, "topic": source.title, "reason": "same_source_url"}
            rows = []
            for table in ("content_drafts", "feed_queue"):
                rows.extend(
                    connection.execute(
                        f"SELECT request_id, topic, package_json, status FROM {table}"
                    ).fetchall()
                )
            rows.extend(
                connection.execute(
                    "SELECT request_id, topic, package_json, 'rejected_archived' AS status "
                    "FROM rejected_archive"
                ).fetchall()
            )
        baseline_path = get_settings().duplicate_baseline_path
        if baseline_path and self.dialect == "sqlite":
            baseline = Path(baseline_path).expanduser().resolve()
            current = self.path.resolve() if self.path else None
            if baseline.is_file() and baseline != current:
                try:
                    database_stat = baseline.stat()
                    wal = Path(f"{baseline}-wal")
                    try:
                        wal_stat = wal.stat()
                        wal_mtime_ns, wal_size = wal_stat.st_mtime_ns, wal_stat.st_size
                    except OSError:
                        wal_mtime_ns, wal_size = 0, 0
                    rows.extend(
                        _load_duplicate_baseline_rows(
                            str(baseline),
                            database_stat.st_mtime_ns,
                            database_stat.st_size,
                            wal_mtime_ns,
                            wal_size,
                        )
                    )
                except OSError as exc:
                    raise RuntimeError(
                        f"중복 기준 SQLite 상태를 확인할 수 없습니다: {baseline}"
                    ) from exc
        seen: set[str] = set()
        for row in rows:
            request_id = str(row["request_id"])
            if (exclude_returned_request and request_id == package.request_id and row["status"] in {
                "needs_crawler_update", "expiry_unresolved_held", "generated_pending_review",
                "review_returned", "rejected_archived", "held_for_quality_review",
            }):
                continue
            if request_id in seen:
                continue
            seen.add(request_id)
            if "package" in row.keys():
                existing = row["package"]
            else:
                try:
                    existing = json.loads(row["package_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
            retryable_status = row["status"] in {
                "generated_pending_review",
                "needs_crawler_update",
                "rejected_archived",
                "review_returned",
                "held_for_quality_review",
            }
            if retry_same_request and retryable_status:
                if request_id == package.request_id:
                    continue
                retryable_duplicate_reasons = {
                    "same_source_url",
                    "same_work_and_near_identical_source_title",
                    "same_work_and_overlapping_core_facts",
                }
                if duplicate_reason(package, existing) in retryable_duplicate_reasons:
                    continue
            reason = duplicate_reason(package, existing)
            if reason:
                return {"request_id": request_id, "topic": str(row["topic"]), "reason": reason}
        return None

    def load_content_package(
        self,
        request_id: str,
        content_kind: str,
        content_type: str | None = None,
        *,
        for_crawler_repair: bool = False,
    ) -> ContentPackage:
        """Load generation inputs from crawler-owned records, never from discovery captures."""
        if content_kind not in {"information", "humor"}:
            raise ValueError("content_kind는 information 또는 humor여야 합니다.")
        # The crawler may append a canonical title while this long-running
        # generation process is alive. Refresh the derived indexes before
        # resolving the work ID stored with captured source evidence.
        refresh_work_catalog_caches()
        agent_type = content_kind
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT agent_type, record_kind, status, payload_json, topic, region, "
                "event_start, event_end, valid_until, expires_at FROM agent_records "
                "WHERE request_id=? AND agent_type IN (?, 'image') "
                "AND status NOT IN ('rejected', 'expired') "
                "ORDER BY created_at, record_id",
                (request_id, agent_type),
            ).fetchall()
        if not rows:
            raise ValueError(f"DB에 request_id={request_id!r} 자료가 없습니다.")

        sources = []
        facts = []
        images = []
        persisted_work_ids: list[int] = []
        persisted_work_evidence = []
        eligible_rows = []
        for row in rows:
            record_kind = row["record_kind"]
            payload = json.loads(row["payload_json"])
            if record_kind in {"source", "trend_source"}:
                sources.append(payload)
                for raw_work_id in payload.get("menu_work_ids", []):
                    try:
                        work_id = int(raw_work_id)
                    except (TypeError, ValueError):
                        continue
                    if work_id not in persisted_work_ids:
                        persisted_work_ids.append(work_id)
                persisted_work_evidence.extend(payload.get("work_match_evidence", []))
                eligible_rows.append(row)
            elif record_kind == "fact":
                facts.append(payload)
                eligible_rows.append(row)
            elif record_kind == "humor_idea" and content_kind == "humor":
                facts.append(payload)
                eligible_rows.append(row)
            elif record_kind == "image_asset":
                if payload.get("storage_key") and not self.get_image_bytes(payload["storage_key"]):
                    payload["download_status"] = "failed"
                    payload["download_error"] = "PostgreSQL 이미지 바이너리를 찾을 수 없습니다."
                images.append(payload)
                eligible_rows.append(row)

        if not sources:
            raise ValueError(
                "생성에 사용할 출처 자료가 없습니다. 발견 후보/원문 캡처는 검증 후 적재해야 합니다."
            )
        if not facts:
            raise ValueError(
                "생성 가능한 사실/아이디어가 없습니다. discovery_candidate와 "
                "official_page_capture는 검증된 콘텐츠 자료가 아닙니다."
            )
        # Refresh the captured source's approved asset CDN from the current
        # source registry. This lets an approved editorial publisher's own
        # image CDN be fetched without treating it as official artwork.
        configured_sources = {source.id: source for source in load_source_registry().sources}
        for source in sources:
            configured = configured_sources.get(source.get("id", ""))
            if configured and configured.status == "active":
                source["allowed_asset_hosts"] = sorted(
                    set(source.get("allowed_asset_hosts", [])) | set(configured.allowed_asset_hosts)
                )
        source_map = {source["id"]: source for source in sources}
        for fact in facts:
            missing = set(fact.get("source_ids", [])) - source_map.keys()
            if missing:
                raise ValueError(
                    f"팩트 {fact.get('id')}의 DB 출처가 없습니다: {', '.join(sorted(missing))}"
                )
        validate_generation_sources(sources, facts, content_kind)

        meta = eligible_rows[0]
        event_start = meta["event_start"]
        event_end = meta["event_end"]
        event_location = None
        event_country = None
        event_region = "unknown"
        if content_kind == "information" and facts:
            # Event metadata is reconstructed from verified crawler facts because
            # agent_records stores structured dates but venue/country metadata lives
            # in quote-backed fact details.
            from ani_menu_agent.extraction import (
                _infer_event_location_from_facts,
                _verified_event_dates_from_facts,
            )
            from ani_menu_agent.models import Fact

            fact_models = [Fact.model_validate(fact) for fact in facts]
            fact_start, fact_end = _verified_event_dates_from_facts(fact_models)
            event_start = event_start or fact_start
            event_end = event_end or fact_end
            evidence_text = "\n".join(
                str(fact.details.get("source_quote", "")) for fact in fact_models
            )
            event_location, event_country, event_region = _infer_event_location_from_facts(
                fact_models, evidence_text
            )
        from ani_menu_agent.models import WorkMatchEvidence
        from ani_menu_agent.work_catalog import load_work_catalog

        valid_work_ids = {int(row["menu_work_id"]) for row in load_work_catalog()}
        persisted_work_ids = [
            work_id for work_id in persisted_work_ids if work_id in valid_work_ids
        ]
        work_evidence = []
        seen_evidence = set()
        for raw_evidence in persisted_work_evidence:
            try:
                evidence = WorkMatchEvidence.model_validate(raw_evidence)
            except (TypeError, ValueError):
                continue
            if evidence.menu_work_id not in valid_work_ids:
                continue
            signature = (
                evidence.menu_work_id,
                evidence.basis,
                evidence.matched_value,
                evidence.evidence_url,
            )
            if signature not in seen_evidence:
                seen_evidence.add(signature)
                work_evidence.append(evidence)
        if work_evidence:
            evidence_ids = list(dict.fromkeys(item.menu_work_id for item in work_evidence))
            # The stored work evidence is authoritative only when its IDs agree
            # with the stored package mapping; reject stale or partial metadata.
            if persisted_work_ids and set(evidence_ids) == set(persisted_work_ids):
                persisted_work_ids = evidence_ids
            else:
                work_evidence = []
        package = ContentPackage(
            request_id=request_id,
            topic=meta["topic"],
            content_kind=content_kind,
            content_type=content_type,
            audience_region=meta["region"],
            event_start=event_start,
            event_end=event_end,
            event_location=event_location,
            event_country=event_country,
            event_region=event_region,
            sources=sources,
            facts=facts,
            images=images,
            menu_work_ids=persisted_work_ids,
            work_match_evidence=work_evidence,
        )
        if package.content_type == "goods":
            prepare_package_lifecycle(package, require_open_sale=True)
        try:
            attach_menu_work_ids(package, check_period_artwork=True)
        except UnconfirmedPeriodWorkError:
            if for_crawler_repair and rematch_returned_goods(package):
                return package
            raise
        if not package.menu_work_ids:
            raise ValueError(
                "대표 작품을 제목에서 menu_work_id로 매칭하지 못했습니다. "
                "작품 ID 없는 콘텐츠는 추천 피드에 적재하지 않습니다."
            )
        if not for_crawler_repair and package.content_type not in {"goods", "event"}:
            package.images = self._supplement_same_work_official_images(package)
        return package

    def load_generated_draft(self, request_id: str) -> ContentPackage:
        """Load the latest generated package for independent review or revision."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT package_json FROM content_drafts WHERE request_id=?",
                (request_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"No generated draft exists for request_id={request_id!r}.")
        package = ContentPackage.model_validate_json(row["package_json"])
        if package.content_type in {"news", "event", "goods"}:
            attach_menu_work_ids(package, check_period_artwork=True)
        if package.content_type == "goods":
            prepare_package_lifecycle(package, require_open_sale=True)
        return package

    def _supplement_same_work_official_images(
        self,
        package: ContentPackage,
        *,
        max_images: int = 48,
        local_only: bool = False,
    ) -> list[ImageAsset]:
        """Add reusable, provenance-checked public images for this exact work only.

        Text sources remain untouched: these images are visual assets, not factual
        citations. Assets must come from an active primary or editorial source,
        match its allowed page/CDN hosts, and resolve to a package work ID.
        """
        if not package.menu_work_ids or max_images < 1:
            return package.images
        period_art = package.content_type in {"event", "goods"}

        registry = load_source_registry()
        active_image_sources = {
            source.id: source
            for source in registry.sources
            if source.status == "active"
            and (
                source.role in {"primary", "editorial"}
                or (source.role == "reference" and source.category == "kitsu_anime_catalog")
            )
        }
        if not active_image_sources:
            return package.images

        usable_existing = [
            image for image in package.images if image.download_status in {"downloaded", "available"}
        ]
        existing_keys = {key for image in usable_existing for key in image_visual_keys(image)}
        image_rows_query = """
            SELECT ? AS asset_store,
                   image.request_id AS image_request_id,
                   image.payload_json AS image_payload,
                   source.payload_json AS source_payload,
                   (SELECT draft.content_type
                      FROM content_drafts AS draft
                     WHERE draft.request_id = image.request_id
                     LIMIT 1) AS origin_content_type
              FROM agent_records AS image
              LEFT JOIN agent_records AS source
                ON source.request_id = image.request_id
               AND source.record_kind = 'source'
               AND source.agent_type IN ('information', 'humor')
             WHERE image.agent_type = 'image'
               AND image.record_kind = 'image_asset'
               AND image.status NOT IN ('rejected', 'expired')
               AND (source.status IS NULL OR source.status NOT IN ('rejected', 'expired'))
        """
        def read_images(connection, store: str, dialect: str):
            query = image_rows_query
            params = [store]
            if period_art:
                # Period fallback requires exactly one recorded work ID. Restrict
                # the query before loading image/source payloads into memory.
                work_id_sql = (
                    "(image.payload_json::jsonb -> 'menu_work_ids' ->> 0)"
                    if dialect == "postgresql" else
                    "CASE WHEN json_valid(image.payload_json) THEN "
                    "CAST(json_extract(image.payload_json, '$.menu_work_ids[0]') AS TEXT) END"
                )
                placeholders = ",".join("?" for _ in package.menu_work_ids)
                query += f" AND {work_id_sql} IN ({placeholders})"
                params += [str(work_id) for work_id in package.menu_work_ids]
            return connection.execute(query + " ORDER BY image.created_at DESC, image.record_id", params).fetchall()

        rows = []
        try:
            with self.connect() as connection:
                rows.extend(read_images(connection, "workspace", self.dialect))
        except sqlite3.Error:
            pass

        # The generation workspace stays isolated. A configured duplicate-baseline
        # database is only an optional, read-only image reference library; only
        # source-proven assets resolving to this exact work are copied into the
        # new package and persisted by the current workspace.
        reference_path = os.environ.get("ANI_MENU_IMAGE_REFERENCE_PATH") or os.environ.get(
            "ANI_MENU_DUPLICATE_BASELINE_PATH", ""
        )
        if reference_path and not local_only:
            try:
                resolved_reference = Path(reference_path).resolve()
                current_path = self.path.resolve() if self.path else None
                if resolved_reference != current_path and resolved_reference.is_file():
                    reference_uri = f"{resolved_reference.as_uri()}?mode=ro"
                    with sqlite3.connect(reference_uri, uri=True) as connection:
                        connection.row_factory = sqlite3.Row
                        rows.extend(read_images(connection, "reference", "sqlite"))
            except (OSError, sqlite3.Error, ValueError):
                # A missing/unreadable reference library must not stop generation.
                pass
        if not rows:
            return package.images

        result = list(package.images)
        seen_ids = {image.id for image in usable_existing}
        source_work_cache: dict[tuple[str, str, str], list[int]] = {}
        for row in rows:
            if len(result) >= len(package.images) + max_images:
                break
            if row["image_request_id"] == package.request_id:
                continue
            try:
                image_payload = json.loads(row["image_payload"])
                image = ImageAsset.model_validate(image_payload)
            except (ValueError, TypeError):
                continue
            if image.menu_work_ids and not set(image.menu_work_ids).intersection(package.menu_work_ids):
                continue
            if period_art and (
                len(image.menu_work_ids) != 1 or image.asset_kind not in {
                    "catalog_poster", "catalog_cover", "official_key_visual", "character_art", "scene_still",
                }
            ):
                continue
            source_payload = image_payload.get("provenance_source") or row["source_payload"]
            if not source_payload:
                continue
            try:
                source = SourceEvidence.model_validate(
                    json.loads(source_payload)
                    if isinstance(source_payload, str)
                    else source_payload
                )
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
            configured = active_image_sources.get(source.id)
            if configured is None:
                continue
            if period_art and (
                source.url != image.source_url
                or urlparse(str(source.url)).hostname != urlparse(str(configured.url)).hostname
            ):
                continue
            source = source.model_copy(
                update={
                    "is_official": configured.role == "primary",
                    "role": configured.role,
                    "allowed_asset_hosts": configured.allowed_asset_hosts,
                    "publisher": configured.name,
                }
            )
            cache_key = (source.id, source.title, str(source.url))
            source_ids = source_work_cache.get(cache_key)
            if source_ids is None:
                source_package = ContentPackage(
                    request_id=f"image-source-{source.id}",
                    topic=source.title,
                    content_kind="information",
                    sources=[source],
                )
                source_ids = resolve_menu_work_ids(source_package)
                source_work_cache[cache_key] = source_ids
            # The same article can include art for several works. Never give
            # an image the ID of another asset or overwrite contradictory IDs.
            if image.menu_work_ids and source_ids and not set(image.menu_work_ids).intersection(source_ids):
                continue
            work_ids = image.menu_work_ids or source_ids
            if not set(package.menu_work_ids).intersection(work_ids):
                continue
            origin_content_type = row["origin_content_type"]
            if image.asset_kind == "unknown":
                image = _classify_legacy_reference_art(
                    image,
                    source,
                    source_role=configured.role,
                    origin_content_type=origin_content_type,
                )
                if image is None:
                    continue
            if row["asset_store"] == "reference":
                # A baseline storage key points into the other database. Keep
                # the public URL/provenance, but let the active workspace fetch
                # and persist its own binary instead of retaining a dangling key.
                image = image.model_copy(
                    update={
                        "storage_key": None,
                        "local_path": None,
                    }
                )
            matches_source = (
                image.public_official_source_matches([source])
                if configured.role == "primary"
                else image.public_editorial_source_matches([source])
            )
            if not matches_source:
                continue
            if image.download_status not in {"downloaded", "available"}:
                continue
            if image.official != (configured.role == "primary"):
                continue
            if image.rights_status == RightsStatus.NEEDS_REVIEW:
                allowed = (
                    POLICY.allow_public_official_image_risk
                    if image.official
                    else POLICY.allow_public_editorial_image_risk
                )
                if not allowed:
                    continue
                image = image.model_copy(
                    update={
                        "rights_status": (
                            RightsStatus.OFFICIAL_PUBLIC_RISK_ACCEPTED
                            if image.official
                            else RightsStatus.PUBLIC_EDITORIAL_RISK_ACCEPTED
                        ),
                        "rights_evidence_url": image.source_url,
                        "rights_checked_at": image.rights_checked_at or _utc_now().isoformat(),
                        "attribution_text": image.attribution_text.strip()
                        or f"이미지 출처: {source.publisher} · {source.title}",
                    }
                )
            if not image.eligible_for_editorial_use(
                [source],
                allow_risk_accepted=(
                    POLICY.allow_public_official_image_risk
                    or POLICY.allow_public_editorial_image_risk
                ),
            ):
                continue
            image = image.model_copy(update={"provenance_source": source, "menu_work_ids": work_ids})
            if period_art and not distinct_editorial_images([image], package.sources, package, card_role="ending"):
                continue
            if local_only and not image.storage_key and not (image.local_path and Path(image.local_path).is_file()):
                continue
            if (
                row["asset_store"] == "workspace"
                and image.storage_key
                and not self.get_image_bytes(image.storage_key)
            ):
                continue
            if row["asset_store"] == "reference":
                image = image.model_copy(update={"download_status": "pending"})
            keys = image_visual_keys(image)
            if image.id in seen_ids or existing_keys.intersection(keys):
                continue
            result.append(image)
            seen_ids.add(image.id)
            existing_keys.update(keys)
        return result

    def mark_request_status(self, request_id: str, status: str, *, connection=None) -> int:
        query = "UPDATE agent_records SET status=?, updated_at=? WHERE request_id=?"
        params = (status, _utc_now().isoformat(), request_id)
        if connection is not None:
            return connection.execute(query, params).rowcount
        with self.connect() as db:
            return db.execute(query, params).rowcount

    def persist_crawler_return(
        self, package: ContentPackage, *, issues: list[dict], trace: list[str],
        revision: int, usage_records: list[dict],
        review_failures: int = 0,
    ) -> None:
        status = "needs_crawler_update"
        image_exclusions = [
            exclusion for fact in package.facts if fact.fact_type == "source_page_capture"
            for exclusion in (fact.details.get("image_exclusions") or [])
        ]
        with self.connect() as connection:
            self.upsert_record(
                agent_type="crawler",
                record_id=f"crawler-return:{package.request_id}:{revision}",
                record_kind="crawler_return",
                package=package,
                payload={
                    "request_id": package.request_id,
                    "revision": revision,
                    "review_failures": review_failures,
                    "issues": issues,
                    "trace": trace,
                    "usage_records": usage_records,
                    "content_type": package.content_type,
                    **({"image_exclusions": image_exclusions} if image_exclusions else {}),
                    "evidence_snapshot": evidence_snapshot(package) if package.content_type in {"news", "event", "goods"} else None,
                },
                status=status,
                connection=connection,
            )
            self.mark_request_status(package.request_id, status, connection=connection)
            self._set_content_status(connection, package.request_id, status)

    def persist_discovery(self, items: list[dict[str, Any]], region_policy: str) -> int:
        count = 0
        now = _utc_now().isoformat()
        stored_publication_basis = (
            "(agent_records.payload_json::jsonb ->> 'publication_basis')" if self.dialect == "postgresql"
            else "json_extract(agent_records.payload_json, '$.publication_basis')"
        )
        with self.connect() as connection:
            for item in items:
                payload = dict(item)
                is_trend = item.get("source_role") == "trend"
                agent_type = "humor" if is_trend else "information"
                record_kind = "trend_source" if is_trend else "discovery_candidate"
                record_prefix = "trend" if is_trend else "discovery"
                status = "trend_only" if is_trend else item.get("status", "discovery_only")
                tamashii_product = (
                    item.get("source_id") == "src_tamashiiweb_com"
                    and is_tamashii_product_url(str(item.get("url") or ""))
                )
                confirmed_notice = (
                    item.get("publication_basis") == TAMASHII_TOPIC_LISTING and bool(item.get("published_at"))
                )
                refresh_product_publication = tamashii_product and (
                    confirmed_notice or item.get("published_at") is None
                )
                # A later pass may only see a shop tile. Keep the richer evidence
                # under the row's write lock, even if another collector just supplied it.
                keep_notice = (
                    f"COALESCE({stored_publication_basis}, '') = '{TAMASHII_TOPIC_LISTING}'"
                    if tamashii_product and not confirmed_notice else "FALSE"
                )
                prior = connection.execute(
                    "SELECT status, payload_json FROM agent_records "
                    "WHERE agent_type=? AND record_id=?",
                    (agent_type, f"{record_prefix}:{item['id']}"),
                ).fetchone()
                if prior and prior["status"] == "unresolved_work_id":
                    previous_payload = json.loads(prior["payload_json"])
                    if previous_payload.get("work_resolution"):
                        payload["work_resolution"] = previous_payload["work_resolution"]
                    status = "unresolved_work_id"
                connection.execute(
                    f"""
                    INSERT INTO agent_records (
                        agent_type, record_id, record_kind, request_id, topic, region,
                        event_start, event_end, valid_until, expires_at, status, payload_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(agent_type, record_id) DO UPDATE SET
                        topic=CASE WHEN {keep_notice} THEN agent_records.topic ELSE excluded.topic END,
                        region=excluded.region,
                        event_start=CASE WHEN ? AND NOT ({keep_notice}) THEN excluded.event_start ELSE agent_records.event_start END,
                        valid_until=excluded.valid_until,
                        expires_at=excluded.expires_at,
                        status=excluded.status,
                        payload_json=CASE WHEN {keep_notice} THEN agent_records.payload_json ELSE excluded.payload_json END,
                        updated_at=excluded.updated_at
                    """,
                    (
                        agent_type,
                        f"{record_prefix}:{item['id']}",
                        record_kind,
                        item["id"],
                        item["title"],
                        item.get("region", "global"),
                        item.get("published_at"),
                        now,
                        (_utc_now() + timedelta(days=30)).isoformat(),
                        f"{status}:{region_policy}",
                        json.dumps(payload, ensure_ascii=False),
                        now,
                        now,
                        refresh_product_publication,
                    ),
                )
                if is_trend and item.get("is_community_post"):
                    source_payload = {
                        "id": item["source_id"],
                        "title": item["title"],
                        "url": item["url"],
                        "publisher": "Mastodon public community post",
                        "is_official": False,
                        "published_at": item.get("published_at"),
                        "role": "trend",
                        "region": item.get("region", "global"),
                    }
                    idea_payload = {
                        "id": f"idea:{item['id']}",
                        "statement": str(item.get("summary", "")),
                        "source_ids": [item["source_id"]],
                        "verified": False,
                        "time_sensitive": False,
                        "fact_type": "community_opinion",
                        "details": {
                            "source_quote": str(item.get("summary", "")),
                            "source_url": str(item["url"]),
                            "attribution_policy": "paraphrase_without_author_identity",
                        },
                    }
                    for record_id, record_kind, idea in (
                        (
                            f"source:{item['id']}:{item['source_id']}",
                            "trend_source",
                            source_payload,
                        ),
                        (f"idea:{item['id']}", "humor_idea", idea_payload),
                    ):
                        connection.execute(
                            """
                            INSERT INTO agent_records (
                                agent_type, record_id, record_kind, request_id, topic, region,
                                event_start, event_end, valid_until, expires_at, status,
                                payload_json, created_at, updated_at
                            ) VALUES ('humor', ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'trend_only', ?, ?, ?)
                            ON CONFLICT(agent_type, record_id) DO UPDATE SET
                                topic=excluded.topic, region=excluded.region,
                                valid_until=excluded.valid_until, expires_at=excluded.expires_at,
                                status=excluded.status, payload_json=excluded.payload_json,
                                updated_at=excluded.updated_at
                            """,
                            (
                                record_id,
                                record_kind,
                                item["id"],
                                item["title"],
                                item.get("region", "global"),
                                item.get("published_at"),
                                now,
                                (_utc_now() + timedelta(days=30)).isoformat(),
                                json.dumps(idea, ensure_ascii=False),
                                now,
                                now,
                            ),
                        )
                count += 1
        return count

    def persist_character_birthday_references(
        self, items: list[dict[str, Any]]
    ) -> int:
        """Upsert reusable birthday facts separately from expiring discovery leads."""
        if not items:
            return 0
        now = _utc_now().isoformat()
        saved = 0
        with self.connect() as connection:
            for item in items:
                birthday_mmdd = str(item.get("birthday_mmdd") or "")
                if (
                    item.get("source_id") != "onnada"
                    or not item.get("character_name")
                    or not item.get("linked_work_title")
                    or not re.fullmatch(
                        r"(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])",
                        birthday_mmdd,
                    )
                ):
                    continue
                candidate_id = str(item.get("id") or "").strip()
                if not candidate_id:
                    continue
                payload = dict(item)
                payload["menu_work_ids"] = sorted(
                    {
                        int(value)
                        for value in item.get("linked_work_ids", [])
                        if int(value) > 0
                    }
                )
                payload["work_match_status"] = (
                    "matched" if payload["menu_work_ids"] else "unresolved"
                )
                record_id = f"birthday:{candidate_id}"
                connection.execute(
                    """
                    INSERT INTO agent_records (
                        agent_type, record_id, record_kind, request_id, topic, region,
                        event_start, event_end, valid_until, expires_at, status,
                        payload_json, created_at, updated_at
                    ) VALUES ('character', ?, 'character_birthday_reference', ?, ?, 'KR',
                              NULL, NULL, NULL, NULL, ?, ?, ?, ?)
                    ON CONFLICT(agent_type, record_id) DO UPDATE SET
                        topic=excluded.topic, status=excluded.status,
                        payload_json=excluded.payload_json, updated_at=excluded.updated_at
                    """,
                    (
                        record_id,
                        candidate_id,
                        f"{payload['linked_work_title']} — {payload['character_name']}",
                        payload["work_match_status"],
                        json.dumps(payload, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                saved += 1
        return saved

    def persist_candidate_attempt(
        self,
        content_type: str,
        candidate: dict[str, Any],
        outcome: dict[str, Any],
    ) -> None:
        """Keep a durable, non-expiring record that a candidate was processed."""
        candidate_id = str(candidate.get("id") or outcome.get("candidate_id") or "").strip()
        if not candidate_id:
            return
        now = _utc_now().isoformat()
        attempted_at = str(outcome.get("attempted_at") or now)
        payload = {
            "candidate_id": candidate_id,
            "candidate_title": str(candidate.get("title") or ""),
            "candidate_url": str(candidate.get("url") or ""),
            "feed_entry_guid": candidate.get("feed_entry_guid"),
            "source_id": str(candidate.get("source_id") or ""),
            "content_type": content_type,
            "status": str(outcome.get("status") or "unknown"),
            "attempt_count": int(outcome.get("attempt_count", 1)),
            "retry_count": int(outcome.get("retry_count", 0)),
            "retry_note": str(outcome.get("retry_note") or ""),
            "request_id": outcome.get("request_id"),
            "output": outcome.get("output"),
            "error": outcome.get("error"),
            "terminal_stage": str(outcome.get("terminal_stage") or "unknown"),
            "failure_stage": outcome.get("failure_stage"),
            "reason_codes": list(outcome.get("reason_codes") or []),
            "reason_messages": list(outcome.get("reason_messages") or [])[:8],
            "trace": list(outcome.get("trace") or []),
            "stage_timings_seconds": dict(outcome.get("stage_timings_seconds") or {}),
            "menu_work_ids": list(outcome.get("menu_work_ids") or []),
            "fact_count": int(outcome.get("fact_count") or 0),
            "image_count": int(outcome.get("image_count") or 0),
            "source_count": int(outcome.get("source_count") or 0),
            "work_match_audit": dict(outcome.get("work_match_audit") or {}),
            "captured_title": str(outcome.get("captured_title") or ""),
            "source_url": str(outcome.get("source_url") or candidate.get("url") or ""),
            "resolution_reason": str(outcome.get("reason") or ""),
            "structured_work_references": list(
                outcome.get("structured_work_references") or []
            )[:20],
            "outbound_links": list(outcome.get("outbound_links") or [])[:20],
            "attempted_at": attempted_at,
            "candidate_fingerprint": discovery_candidate_fingerprint(candidate),
        }
        with self.connect() as connection:
            previous_row = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE agent_type=? AND record_id=? AND record_kind='candidate_attempt'",
                (content_type, f"attempt:{candidate_id}"),
            ).fetchone()
            if previous_row is not None:
                previous_payload = json.loads(previous_row["payload_json"])
                history = list(previous_payload.get("attempt_history") or [])
                history.append(
                    {
                        key: previous_payload.get(key)
                        for key in (
                            "status",
                            "attempt_count",
                            "retry_count",
                            "retry_note",
                            "output",
                            "error",
                            "terminal_stage",
                            "failure_stage",
                            "reason_codes",
                            "reason_messages",
                            "work_match_audit",
                            "captured_title",
                            "source_url",
                            "resolution_reason",
                            "attempted_at",
                            "candidate_fingerprint",
                        )
                    }
                )
                payload["attempt_history"] = history
            connection.execute(
                """
                INSERT INTO agent_records (
                    agent_type, record_id, record_kind, request_id, topic, region,
                    expires_at, status, payload_json, created_at, updated_at
                ) VALUES (?, ?, 'candidate_attempt', ?, ?, ?, NULL, ?, ?, ?, ?)
                ON CONFLICT(agent_type, record_id) DO UPDATE SET
                    topic=excluded.topic, region=excluded.region,
                    status=excluded.status, payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                WHERE excluded.updated_at >= agent_records.updated_at
                """,
                (
                    content_type,
                    f"attempt:{candidate_id}",
                    candidate_id,
                    payload["candidate_title"] or candidate_id,
                    str(candidate.get("region") or "global"),
                    payload["status"],
                    json.dumps(payload, ensure_ascii=False),
                    attempted_at,
                    attempted_at,
                ),
            )

    def list_candidate_attempts(self, content_type: str) -> dict[str, dict[str, Any]]:
        """Load durable processing history keyed by the stable discovery candidate ID."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE agent_type=? AND record_kind='candidate_attempt'",
                (content_type,),
            ).fetchall()
        attempts = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            candidate_id = str(payload.get("candidate_id") or "")
            if candidate_id:
                attempts[candidate_id] = payload
        return attempts

    def list_character_birthday_references(
        self,
        *,
        month: int,
        menu_work_ids: list[int] | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Return this month's durable birthday records for the user's followed works."""
        if not 1 <= month <= 12:
            raise ValueError("month must be between 1 and 12")
        preferred = {int(value) for value in (menu_work_ids or [])}
        if not preferred:
            return []
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE agent_type='character' AND record_kind='character_birthday_reference' "
                "ORDER BY topic"
            ).fetchall()
        records = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            birthday = str(payload.get("birthday_mmdd") or "")
            if not birthday.startswith(f"{month:02d}-"):
                continue
            work_ids = {int(value) for value in payload.get("menu_work_ids", [])}
            if not preferred.intersection(work_ids):
                continue
            records.append(payload)
        records.sort(
            key=lambda item: (
                str(item.get("birthday_mmdd") or ""),
                str(item.get("linked_work_title") or "").casefold(),
                str(item.get("character_name") or "").casefold(),
            )
        )
        return records[: max(1, min(limit, 5000))]

    def mark_discovery_work_unresolved(self, candidate_id: str, reason: str) -> bool:
        """Keep an unresolved work title searchable instead of treating it as a dead lead."""
        return self.mark_discovery_candidate_work_resolution(
            candidate_id,
            reason,
            resolution_status="unresolved_work_id",
        )

    def mark_discovery_candidate_work_resolution(
        self,
        candidate_id: str,
        reason: str,
        *,
        resolution_status: str = "unresolved_work_id",
        work_match_audit: dict[str, Any] | None = None,
    ) -> bool:
        """Persist a candidate's scope/match decision and evidence for later review."""
        now = _utc_now().isoformat()
        with self.connect() as connection:
            row = connection.execute(
                "SELECT agent_type, record_id, payload_json FROM agent_records "
                "WHERE request_id=? AND record_kind='discovery_candidate' "
                "ORDER BY updated_at DESC LIMIT 1",
                (candidate_id,),
            ).fetchone()
            if row is None:
                return False
            payload = json.loads(row["payload_json"])
            payload["work_resolution"] = {
                "status": resolution_status,
                "reason": reason,
                "recorded_at": now,
                "work_match_audit": work_match_audit or {},
            }
            connection.execute(
                "UPDATE agent_records SET status=?, payload_json=?, updated_at=? "
                "WHERE agent_type=? AND record_id=?",
                (
                    resolution_status,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    row["agent_type"],
                    row["record_id"],
                ),
            )
            return True

    def load_discovery_candidate(self, candidate_id: str) -> dict[str, Any]:
        """Load one lead by its discovery ID; it remains unverified until recaptured."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE request_id=? AND record_kind='discovery_candidate' "
                "ORDER BY updated_at DESC LIMIT 1",
                (candidate_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"발견 후보를 찾을 수 없습니다: {candidate_id}")
        payload = json.loads(row["payload_json"])
        if payload.get("id") != candidate_id or not payload.get("url"):
            raise ValueError("DB 후보 레코드의 ID 또는 원문 URL이 올바르지 않습니다.")
        return payload

    def list_discovery_candidates(self, content_type: str) -> list[dict[str, Any]]:
        """Load unique durable leads for a type so retries need not refetch listings."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE record_kind='discovery_candidate' "
                "ORDER BY updated_at DESC"
            ).fetchall()
        candidates: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            candidate_id = str(payload.get("id") or "").strip()
            types = payload.get("content_types") or []
            if (
                candidate_id
                and payload.get("url")
                and content_type in types
                and candidate_id not in candidates
            ):
                candidates[candidate_id] = payload
        return list(candidates.values())

    def list_source_discovery_captures(self, limit: int = 1000) -> list[dict[str, Any]]:
        """Return captured candidate pages for discovering previously unregistered hosts."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE record_kind='official_page_capture' "
                "ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 5000)),),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def indexed_episode_page(self, key: str) -> tuple[str, dict]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT n.status, n.payload_json AS snapshot, p.payload_json AS page FROM agent_records n LEFT JOIN agent_records p "
                "ON p.agent_type=n.agent_type AND p.record_id=n.request_id AND p.record_kind='official_page_capture' "
                "WHERE n.agent_type='information' AND n.record_id=? AND n.record_kind='episode_evidence_notice'",
                (key,),
            ).fetchone()
        return (row["status"], json.loads(row["page"] or row["snapshot"])) if row else ("0" * 64, {})

    def record_episode_evidence(self, key, version, row, *, page_record_id=None, connection=None):
        # Normal captures already have a full record. For a page read on demand
        # retain just the quote, identifying metadata and image provenance.
        snapshot = {} if page_record_id else {k: row[k] for k in (
            "title", "source_id", "url", "menu_work_ids", "fetched_at", "episode_synopsis",
            "image_urls", "image_alt_text", "image_source_pages", "image_asset_kinds", "image_exclusions"
        ) if k in row}
        now = _utc_now()
        with nullcontext(connection) if connection is not None else self.connect() as db:
            db.execute(
                "INSERT INTO agent_records (agent_type,record_id,record_kind,request_id,topic,region,"
                "expires_at,status,payload_json,created_at,updated_at) "
                "VALUES ('information',?,'episode_evidence_notice',?,?,?,?,?,?,?,?) "
                "ON CONFLICT(agent_type,record_id) DO UPDATE SET request_id=excluded.request_id,"
                "status=excluded.status,payload_json=excluded.payload_json,expires_at=excluded.expires_at,"
                "updated_at=excluded.updated_at",
                (key, page_record_id or key, row["title"], row.get("region") or "global",
                 (now + timedelta(days=POLICY.default_event_retention_days)).isoformat(), version,
                 json.dumps(snapshot, ensure_ascii=False), now.isoformat(), now.isoformat()),
            )

    def stored_episode_capture(self, source_id: str, url: str, guid: str | None) -> dict:
        digest = source_item_digest(source_id, url, guid)
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM agent_records WHERE agent_type='information' AND record_id=?",
                (f"page:{digest[:16]}",),
            ).fetchone()
        return json.loads(row["payload_json"]) if row else {}

    def episode_source_records(self, titles: list[str], kind: str) -> list[dict]:
        """Look up saved episode pages or leads by catalog title, without loading the full crawl."""
        if not titles or kind not in {"official_page_capture", "discovery_candidate"}:
            return []
        patterns = [
            "%" + title.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            for title in titles
        ]
        matches = " OR ".join("LOWER(topic) LIKE ? ESCAPE '!'" for _ in patterns)
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT payload_json FROM agent_records WHERE record_kind=? AND ({matches}) "
                "AND status NOT IN ('rejected','expired') ORDER BY updated_at DESC, record_id LIMIT 60",
                (kind, *patterns),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def persist_source_candidate(self, candidate: dict[str, Any]) -> None:
        """Save a new-site lead separately from individual article candidates."""
        now = _utc_now().isoformat()
        payload = dict(candidate)
        candidate_id = str(payload["id"])
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_records (
                    agent_type, record_id, record_kind, request_id, topic, region,
                    expires_at, status, payload_json, created_at, updated_at
                ) VALUES ('information', ?, 'source_candidate', ?, ?, 'global', ?, ?, ?, ?, ?)
                ON CONFLICT(agent_type, record_id) DO UPDATE SET
                    topic=excluded.topic, status=excluded.status,
                    payload_json=excluded.payload_json, updated_at=excluded.updated_at
                """,
                (
                    candidate_id,
                    candidate_id,
                    str(payload.get("host") or candidate_id),
                    (_utc_now() + timedelta(days=3650)).isoformat(),
                    str(payload.get("status") or "pending_validation"),
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    def load_source_candidate(self, candidate_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM agent_records "
                "WHERE record_id=? AND record_kind='source_candidate' LIMIT 1",
                (candidate_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"출처 후보를 찾을 수 없습니다: {candidate_id}")
        return json.loads(row["payload_json"])

    def list_source_candidates(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT payload_json FROM agent_records WHERE record_kind='source_candidate'"
        )
        params: list[Any] = []
        if status:
            query += " AND status=?"
            params.append(status)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(limit, 1000)))
        with self.connect() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def persist_page_capture(
        self,
        capture: dict[str, Any],
        region: str,
        event_end: str | None = None,
        package: ContentPackage | None = None,
        *,
        connection=None,
        capture_request_id: str | None = None,
    ) -> None:
        """공식 페이지에서 가져온 원문 캡처를 미검증 상태로 적재합니다."""
        now = _utc_now().isoformat()
        page_url = str(capture["url"])
        event_start = capture.get("event_start")
        event_end = event_end or capture.get("event_end")
        digest = source_item_digest(capture.get("source_id", ""), page_url, capture.get("feed_entry_guid"))
        record_id = f"page:{digest[:16]}"
        crawl_request_id = capture_request_id or f"crawl-{digest[:14]}"
        current_image_ids = {
            str(image.get("id"))
            for image in capture.get("images", [])
            if isinstance(image, dict) and image.get("id")
        }
        title = str(capture.get("title") or page_url)
        with nullcontext(connection) if connection is not None else self.connect() as connection:
            # A retry can recapture fewer assets than an earlier run. Remove
            # stale per-request image records before extraction so old related-
            # article images cannot silently re-enter the new package.
            if current_image_ids:
                image_record_ids = [
                    f"image:{crawl_request_id}:{image_id}" for image_id in current_image_ids
                ]
                placeholders = ",".join("?" for _ in image_record_ids)
                connection.execute(
                    "DELETE FROM agent_records WHERE agent_type='image' "
                    "AND record_kind='image_asset' AND request_id=? "
                    f"AND record_id NOT IN ({placeholders})",
                    (crawl_request_id, *image_record_ids),
                )
            else:
                connection.execute(
                    "DELETE FROM agent_records WHERE agent_type='image' "
                    "AND record_kind='image_asset' AND request_id=?",
                    (crawl_request_id,),
                )
            connection.execute(
                """
                INSERT INTO agent_records (
                    agent_type, record_id, record_kind, request_id, topic, region,
                    event_start, event_end, expires_at, status, payload_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_type, record_id) DO UPDATE SET
                    topic=excluded.topic,
                    region=excluded.region,
                    event_start=CASE WHEN ? THEN excluded.event_start ELSE COALESCE(excluded.event_start, agent_records.event_start) END,
                    event_end=CASE WHEN ? THEN excluded.event_end ELSE COALESCE(excluded.event_end, agent_records.event_end) END,
                    expires_at=excluded.expires_at,
                    status=excluded.status,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    "information",
                    record_id,
                    "official_page_capture",
                    record_id,
                    title,
                    region,
                    event_start,
                    event_end,
                    _expiration(event_end)
                    or (
                        _utc_now() + timedelta(days=POLICY.default_event_retention_days)
                    ).isoformat(),
                    "unverified_capture",
                    json.dumps(capture, ensure_ascii=False),
                    now,
                    now,
                    "source_schedule" in capture, "source_schedule" in capture,
                ),
            )
            from ani_menu_agent.sources.episode_evidence import official_episode_signal

            if signal := official_episode_signal(capture):
                key, version = signal
                self.record_episode_evidence(key, version, capture, page_record_id=record_id, connection=connection)
            if self.dialect == "sqlite":
                erd_capture = dict(capture)
                erd_capture["record_id"] = record_id
                erd_capture["region"] = region
                erd_capture["expires_at"] = _expiration(event_end)
                if package:
                    erd_capture["menu_work_ids"] = list(package.menu_work_ids)
                    erd_capture["facts"] = [fact.model_dump(mode="json") for fact in package.facts]
                persist_erd_crawl_dataset(connection, erd_capture, package)

    def persist_generated_content(
        self,
        package: ContentPackage,
        status: str,
        quality_report: dict[str, Any] | None = None,
        usage_records: list[dict[str, Any]] | None = None,
    ) -> None:
        """Save the latest generated version and its card rows, including drafts under review."""
        attach_menu_work_ids(package, check_period_artwork=True)
        set_card_image_labels(package)
        package.status = status
        if package.content_type != "event":
            package.event_country = None
        prepare_package_lifecycle(package)
        now = _utc_now().isoformat()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO content_drafts (
                    request_id, topic, content_kind, content_type, status, package_json,
                    valid_until, purge_at, quality_score, quality_report_json,
                    event_start, event_end, event_location, event_country, event_region,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    topic=excluded.topic,
                    content_kind=excluded.content_kind,
                    content_type=excluded.content_type,
                    status=excluded.status,
                    package_json=excluded.package_json,
                    quality_score=excluded.quality_score,
                    quality_report_json=excluded.quality_report_json,
                    event_start=excluded.event_start,
                    event_end=excluded.event_end,
                    event_location=excluded.event_location,
                    event_country=excluded.event_country,
                    event_region=excluded.event_region,
                    updated_at=excluded.updated_at
                """,
                (
                    package.request_id,
                    package.topic,
                    package.content_kind.value,
                    package.content_type,
                    status,
                    package.model_dump_json(),
                    "" if "valid_until" in self._strict_draft_dates else None,
                    "" if "purge_at" in self._strict_draft_dates else None,
                    int(quality_report["total"]) if quality_report else None,
                    json.dumps(quality_report, ensure_ascii=False) if quality_report else None,
                    package.event_start,
                    package.event_end,
                    package.event_location,
                    package.event_country,
                    package.event_region,
                    now,
                    now,
                ),
            )
            if status != "ready_for_feed":
                connection.execute(
                    "UPDATE feed_queue SET status='held_for_quality_review' WHERE request_id=?",
                    (package.request_id,),
                )
            connection.execute(
                "DELETE FROM content_cards WHERE request_id=?", (package.request_id,)
            )
            self._replace_work_links(connection, package)
            for card in package.cards:
                connection.execute(
                    """
                    INSERT INTO content_cards (
                        request_id, page, role, eyebrow, title_lines_json, body_json,
                        fact_ids_json, menu_work_ids_json, image_id, visual_mode,
                        image_explanation, layout_json, rendered_image_key, overlay_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        package.request_id,
                        card.page,
                        card.role,
                        card.eyebrow,
                        json.dumps(card.title_lines, ensure_ascii=False),
                        json.dumps(card.body_sentences, ensure_ascii=False),
                        json.dumps(card.fact_ids, ensure_ascii=False),
                        json.dumps(card.menu_work_ids, ensure_ascii=False),
                        card.image_id,
                        card.visual_mode,
                        card.image_explanation,
                        card.layout.model_dump_json(),
                        card.rendered_image_key,
                        _card_overlay_json(card, package.images),
                    ),
                )
            if self.dialect == "sqlite":
                persist_erd_package(
                    connection,
                    package,
                    status,
                    quality_report,
                    usage_records=usage_records,
                )

    @staticmethod
    def _update_candidate_attempt_downstream_status(
        connection,
        request_id: str,
        status: str,
        updated_at: str,
        content_type: str | None = None,
    ) -> None:
        """Reflect downstream terminal/return status on its originating candidate."""
        if status not in {"ready_for_feed", "rejected_archived", "needs_crawler_update"}:
            return
        query = (
            "SELECT agent_type, record_id, payload_json FROM agent_records "
            "WHERE record_kind='candidate_attempt'"
        )
        params: tuple[str, ...] = ()
        if content_type:
            query += " AND agent_type=?"
            params = (content_type,)
        rows = connection.execute(query, params).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            if str(payload.get("request_id") or "") != request_id:
                continue
            payload.setdefault("generation_status", payload.get("status"))
            payload.setdefault("generation_terminal_stage", payload.get("terminal_stage"))
            payload["status"] = status
            payload["downstream_status"] = status
            payload["downstream_updated_at"] = updated_at
            payload["terminal_stage"] = {
                "ready_for_feed": "feed_queue",
                "rejected_archived": "review_archive",
                "needs_crawler_update": "crawler_return",
            }[status]
            connection.execute(
                "UPDATE agent_records SET status=?, payload_json=?, updated_at=? "
                "WHERE agent_type=? AND record_id=? AND record_kind='candidate_attempt'",
                (
                    status,
                    json.dumps(payload, ensure_ascii=False),
                    updated_at,
                    row["agent_type"],
                    row["record_id"],
                ),
            )


    def set_content_status(self, request_id: str, status: str) -> None:
        with self.connect() as connection:
            self._set_content_status(connection, request_id, status)

    def _set_content_status(self, connection, request_id: str, status: str) -> None:
        temporal_hold = status in {"stale_candidate_skipped", "expiry_unresolved_held", "work_id_unresolved_skipped"}
        where = "WHERE request_id=?"
        if temporal_hold:
            # Cancel this attempt, but leave an earlier handoff and its ERD
            # status alone. Only the backend decides when exposure ends.
            where += (" AND NOT EXISTS (SELECT 1 FROM feed_queue f "
                      "WHERE f.request_id=content_drafts.request_id AND f.status='ready')")
        updated = connection.execute(
            "UPDATE content_drafts SET status=?, updated_at=? " + where,
            (status, _utc_now().isoformat(), request_id),
        )
        if temporal_hold and not updated.rowcount:
            return
        if status in {"ready_for_feed", "rejected_archived", "needs_crawler_update"}:
            content_row = connection.execute(
                "SELECT content_type FROM content_drafts WHERE request_id=?", (request_id,)
            ).fetchone()
            self._update_candidate_attempt_downstream_status(
                connection, request_id, status, _utc_now().isoformat(),
                content_type=content_row["content_type"] if content_row else None,
            )
        if self.dialect == "sqlite":
            set_erd_content_status(connection, request_id, status)
        if temporal_hold:
            return
        # Hold an earlier approved revision when new evidence or a repair is needed.
        if status != "ready_for_feed":
            connection.execute(
                "UPDATE feed_queue SET status='held_for_quality_review' "
                "WHERE request_id=? AND status='ready'",
                (request_id,),
            )

    def archive_rejected(
        self,
        package: ContentPackage,
        review_failures: int,
        reasons: list[dict[str, Any]],
    ) -> None:
        now = _utc_now().isoformat()
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO rejected_archive (
                    request_id, topic, content_kind, content_type, review_failures,
                    reasons_json, package_json, archived_at, purge_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    review_failures=excluded.review_failures,
                    content_type=excluded.content_type,
                    reasons_json=excluded.reasons_json,
                    package_json=excluded.package_json,
                    archived_at=excluded.archived_at,
                    purge_at=excluded.purge_at
                """,
                (
                    package.request_id,
                    package.topic,
                    package.content_kind.value,
                    package.content_type,
                    review_failures,
                    json.dumps(reasons, ensure_ascii=False),
                    package.model_dump_json(),
                    now,
                    prepare_package_lifecycle(package).purge_at,
                ),
            )
            connection.execute(
                "UPDATE content_drafts SET status='rejected_archived', updated_at=? "
                "WHERE request_id=?",
                (now, package.request_id),
            )
            connection.execute(
                "UPDATE agent_records SET status='rejected' WHERE request_id=?",
                (package.request_id,),
            )
            self._update_candidate_attempt_downstream_status(
                connection, package.request_id, "rejected_archived", now, content_type=package.content_type,
            )
            if self.dialect == "sqlite":
                set_erd_content_status(connection, package.request_id, "rejected_archived", adopted=False)

    def enqueue_for_feed(self, package: ContentPackage) -> None:
        if package.content_type is None:
            raise ValueError("분류되지 않은 콘텐츠는 피드 대기열에 적재할 수 없습니다.")
        if package.content_type not in {item["code"] for item in self.active_content_types()}:
            raise ValueError(f"활성 콘텐츠 유형이 아닙니다: {package.content_type}")
        attach_menu_work_ids(package, check_period_artwork=True)
        set_card_image_labels(package)
        package.status = "ready_for_feed"
        if package.content_type != "event":
            package.event_country = None
        prepare_package_lifecycle(package, require_open_sale=True)
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO feed_queue (
                    request_id, topic, content_type, package_json, queued_at, status,
                    valid_until, purge_at, event_start, event_end, event_location,
                    event_country, event_region
                ) VALUES (?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    topic=excluded.topic, content_type=excluded.content_type,
                    package_json=excluded.package_json,
                    queued_at=excluded.queued_at, status='ready',
                    event_start=excluded.event_start, event_end=excluded.event_end,
                    event_location=excluded.event_location,
                    event_country=excluded.event_country, event_region=excluded.event_region
                """,
                (
                    package.request_id,
                    package.topic,
                    package.content_type,
                    package.model_dump_json(),
                    _utc_now().isoformat(),
                    package.feed_valid_until,
                    package.purge_at,
                    package.event_start,
                    package.event_end,
                    package.event_location,
                    package.event_country,
                    package.event_region,
                ),
            )
            connection.execute(
                "UPDATE content_drafts SET status='ready_for_feed', updated_at=?, "
                "package_json=? "
                "WHERE request_id=?",
                (_utc_now().isoformat(), package.model_dump_json(), package.request_id),
            )
            self._update_candidate_attempt_downstream_status(
                connection, package.request_id, "ready_for_feed", _utc_now().isoformat(), content_type=package.content_type,
            )
            if self.dialect == "sqlite":
                set_erd_content_status(
                    connection, package.request_id, "ready_for_feed", adopted=True,
                )
            self._replace_work_links(connection, package)
            for card in package.cards:
                connection.execute(
                    """
                    INSERT INTO content_cards (
                        request_id, page, role, eyebrow, title_lines_json, body_json,
                        fact_ids_json, menu_work_ids_json, image_id, visual_mode,
                        image_explanation, layout_json, rendered_image_key, overlay_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(request_id, page) DO UPDATE SET
                        role=excluded.role, eyebrow=excluded.eyebrow,
                        title_lines_json=excluded.title_lines_json,
                        body_json=excluded.body_json, fact_ids_json=excluded.fact_ids_json,
                        menu_work_ids_json=excluded.menu_work_ids_json,
                        image_id=excluded.image_id,
                        visual_mode=excluded.visual_mode,
                        image_explanation=excluded.image_explanation,
                        layout_json=excluded.layout_json,
                        rendered_image_key=excluded.rendered_image_key,
                        overlay_json=excluded.overlay_json
                    """,
                    (
                        package.request_id,
                        card.page,
                        card.role,
                        card.eyebrow,
                        json.dumps(card.title_lines, ensure_ascii=False),
                        json.dumps(card.body_sentences, ensure_ascii=False),
                        json.dumps(card.fact_ids, ensure_ascii=False),
                        json.dumps(card.menu_work_ids, ensure_ascii=False),
                        card.image_id,
                        card.visual_mode,
                        card.image_explanation,
                        card.layout.model_dump_json(),
                        card.rendered_image_key,
                        _card_overlay_json(card, package.images),
                    ),
                )

    @staticmethod
    def _replace_work_links(connection, package: ContentPackage) -> None:
        """Persist canonical work links in representative-first order."""
        connection.execute(
            "DELETE FROM content_work_links WHERE request_id=?", (package.request_id,)
        )
        for sort_order, menu_work_id in enumerate(package.menu_work_ids, start=1):
            connection.execute(
                "INSERT INTO content_work_links "
                "(request_id, menu_work_id, sort_order, is_primary) VALUES (?, ?, ?, ?)",
                (package.request_id, menu_work_id, sort_order, int(sort_order == 1)),
            )

    def active_feed_items(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Return the reviewed handoff queue; the backend controls feed visibility."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT request_id, topic, content_type, package_json, queued_at, status "
                "FROM feed_queue WHERE status='ready' AND content_type IS NOT NULL "
                "ORDER BY queued_at DESC"
            ).fetchall()
        hidden_package_fields = {
            "audience_region",
            "region_policy",
            "event_location",
            "event_region",
            "feed_valid_until",
            "purge_at",
            "retention_expires_at",
        }
        result = []
        for row in rows:
            package = json.loads(row["package_json"])
            if row["content_type"] != "event":
                package.pop("event_country", None)
            for field in hidden_package_fields:
                package.pop(field, None)
            detail_package = ContentPackage.model_validate(package)
            detail_markdown = render_detail_markdown(detail_package)
            article_body = package.get("detail_body", "")
            # The feed payload's display field is complete; retain the clean prose
            # separately for editors that need to re-render the article section.
            package["detail_body"] = detail_markdown
            package["detail_markdown"] = detail_markdown
            # Frontend detail view should use reader_text/markdown so source credits
            # and the AI disclosure are always shown after the article body.
            package["detail_article"] = {
                "body": detail_markdown,
                "article_body": article_body,
                "fact_ids": package.get("detail_fact_ids", []),
                "source_ids": package.get("detail_source_ids", []),
                "reader_text": detail_markdown,
                "markdown": detail_markdown,
            }
            if product_url := illustrated_product_url(detail_package):
                package["detail_article"]["product_url"] = product_url
            result.append(dict(row) | {"package": package})
        return result

    def cleanup_expired(self, now: datetime | None = None) -> int:
        cutoff = (now or _utc_now()).astimezone(UTC).isoformat()
        expired_assets: list[tuple[str, str, dict[str, Any]]] = []
        with self.connect() as connection:
            # Cache cleanup must spare source evidence for drafts and accepted
            # packages, including articles past their factual event/sale dates.
            expired_cache = (
                "expires_at IS NOT NULL AND expires_at <= ? "
                "AND NOT EXISTS (SELECT 1 FROM feed_queue f WHERE f.request_id=agent_records.request_id) "
                "AND NOT EXISTS (SELECT 1 FROM content_drafts d WHERE d.request_id=agent_records.request_id) "
                "AND NOT EXISTS (SELECT 1 FROM rejected_archive r WHERE r.request_id=agent_records.request_id) "
                "AND NOT EXISTS (SELECT 1 FROM pipeline_jobs j WHERE j.request_id=agent_records.request_id "
                "AND j.status IN ('pending','retry','leased'))"
            )
            rows = connection.execute(
                "SELECT request_id, record_id, payload_json FROM agent_records "
                "WHERE agent_type='image' AND " + expired_cache,
                (cutoff,),
            ).fetchall()
            expired_assets = [
                (row["request_id"], row["record_id"], json.loads(row["payload_json"]))
                for row in rows
            ]
            cursor = connection.execute(
                "DELETE FROM agent_records WHERE " + expired_cache,
                (cutoff,),
            )
            removed = cursor.rowcount
            candidate_keys = {
                payload["storage_key"]
                for _, _, payload in expired_assets if payload.get("storage_key")
            }
            referenced_keys: set[str] = set()
            image_rows = connection.execute(
                "SELECT payload_json FROM agent_records WHERE agent_type='image'"
            ).fetchall()
            for row in image_rows:
                key = json.loads(row["payload_json"]).get("storage_key")
                if key:
                    referenced_keys.add(key)
            for table in ("content_drafts", "feed_queue", "rejected_archive"):
                for row in connection.execute(f"SELECT package_json FROM {table}").fetchall():
                    package_payload = json.loads(row["package_json"])
                    referenced_keys.update(
                        image.get("storage_key")
                        for image in package_payload.get("images", [])
                        if image.get("storage_key")
                    )
                    referenced_keys.update(
                        card.get("rendered_image_key")
                        for card in package_payload.get("cards", [])
                        if card.get("rendered_image_key")
                    )
            if candidate_keys and self.dialect == "sqlite":
                for row in connection.execute(
                    "SELECT card_image_url AS url FROM content_card "
                    "UNION SELECT source_image_url FROM content_card "
                    "UNION SELECT thumbnail_url FROM content"
                ):
                    if row["url"] and row["url"].startswith("imageblob://"):
                        referenced_keys.add(row["url"].removeprefix("imageblob://"))
            for storage_key in candidate_keys - referenced_keys:
                removed += connection.execute(
                    "DELETE FROM image_blobs WHERE sha256=?", (storage_key,)
                ).rowcount
            for request_id, record_id, payload in expired_assets:
                image_id = record_id.split(":", 2)[-1]
                referenced = connection.execute(
                    "SELECT 1 FROM content_cards WHERE request_id=? AND image_id=? LIMIT 1",
                    (request_id, image_id),
                ).fetchone()
                still_collected = connection.execute(
                    "SELECT 1 FROM agent_records WHERE request_id=? AND record_id=? LIMIT 1",
                    (request_id, record_id),
                ).fetchone()
                local_path = payload.get("local_path", "")
                if referenced or still_collected or not local_path:
                    continue
                managed_root = (Path.cwd() / "data" / "assets").resolve()
                asset_path = (Path.cwd() / local_path).resolve()
                if asset_path.is_relative_to(managed_root) and asset_path.is_file():
                    asset_path.unlink()
            return removed

    def counts(self) -> dict[str, int]:
        with self.connect() as connection:
            records = connection.execute(
                "SELECT agent_type, COUNT(*) AS count FROM agent_records GROUP BY agent_type"
            ).fetchall()
            rejected = connection.execute(
                "SELECT COUNT(*) AS count FROM rejected_archive"
            ).fetchone()
            feed = connection.execute("SELECT COUNT(*) AS count FROM feed_queue").fetchone()
            cards = connection.execute("SELECT COUNT(*) AS count FROM content_cards").fetchone()
            drafts = connection.execute("SELECT COUNT(*) AS count FROM content_drafts").fetchone()
        result = {row["agent_type"]: int(row["count"]) for row in records}
        result["rejected"] = int(rejected["count"])
        result["feed_queue"] = int(feed["count"])
        result["content_cards"] = int(cards["count"])
        result["content_drafts"] = int(drafts["count"])
        return result

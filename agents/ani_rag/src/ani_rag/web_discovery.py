"""Broad-web topic discovery kept separate from the trusted RAG evidence corpus.

Independent RAG material anchors the story. An identified speaker's words in a
firsthand interview can additionally be cited as a statement from that article.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping, Protocol, Sequence
from urllib.parse import unquote, urlsplit

from ani_rag.adapter import PageReadProvenanceError, TemporarySourcePageError, canonical_web_candidate_url, is_temporary_error_page
from ani_rag.article_subject import ThemeSongArticle, anime_adaptation_section, ann_interview_subject, ann_staff_interview_title, fandom_theme_song, wiki_subject
from ani_rag.catalog import LocalWorkCatalog, normalize_title
from ani_rag.content import web_claims_can_generate
from ani_rag.episode_evidence import episode_reference_matches, episode_targets, is_episode_guide_title
from ani_rag.theme_evidence import bind_music_credit, scoped_theme_verdict, theme_targets
from ani_rag.theme_tables import is_wiki_theme_table_url, wiki_theme_table
from ani_rag.translated_interview import translated_interview_subject
from ani_rag.interfaces import WorkCatalogResolver, WorkIdentity, WorkResolution
from ani_rag.interview_story import (
    ANSWER_SCHEMA, ANSWER_VERIFICATION, interview_page, interview_search_passages, interview_subject,
    verified_interview_answer,
)
from ani_rag.models import RagContentType, WorkLinkStatus
from ani_rag.queues import WEB_PAGE_WAIT_REASONS, QueueItem, QueueName, QueueRepository, QueueStatus, WebPipelineBacklog
from ani_rag.settings import EvergreenSourceRegistry, load_source_registry, require_source_url
from ani_rag.source_evidence import WEB_ASSESSMENT_POLICY_VERSION, interview_speaker_label, web_quote_chunk_id
from ani_rag.article_credits import (
    ArticleCredit, ann_interview_answer_hint, article_credits, complete_named_interview_answer, director_answer_hint,
    reported_interview_answer_hint, translated_interview_answer_hint,
)
from ani_rag.people_subject import ann_people_credit_body, supported_credit, people_subjects
from ani_rag.mal_cast import (cited_cast_pair, is_uploaded_cast_url, mal_cast_credit_body, uploaded_cast_edition_matches,
                             uploaded_cast_reference, uploaded_cast_rows, verified_cast_attribution)
from ani_rag.publisher_interview import is_editorial_interview_url
from ani_rag.youtube_video import is_youtube_video, youtube_video_body
from ani_rag.retrieval import (
    DEFAULT_MIN_RETRIEVAL_SCORE,
    EvidenceRetriever,
    RetrievalRequest,
)

logger = logging.getLogger(__name__)
pressure_log = logging.getLogger(f"{__name__}.pressure")
DEFAULT_WEB_DISCOVERY_BACKLOG_LIMIT = 4
WEB_DISCOVERY_RESUME_LIMIT = 2
REVISION_BACKLOG_LIMIT = 2
_ARTICLE_LINK = re.compile(
    r'\[([^\]\n]+)\]\((https?://(?:[^()\s"]|\([^()\s]*\))+)(?:\s+"[^"\n]*")?\)'
)


def _has_linked_anime_lead(block: str, plain: str, subject: str, page_url: str) -> bool:
    # The opening statement must link the named subject to its own anime article.
    # A link in a later plot summary or a navigation list cannot identify the work.
    first = _ARTICLE_LINK.search(block)
    if first is None or first[1].strip("*_").casefold() != subject.casefold():
        return False
    link = urlsplit(first[2])
    if link.hostname != urlsplit(page_url).hostname:
        return False
    target = re.fullmatch(r"/wiki/([^/]+)_\((?:TV_series|Anime)\)", unquote(link.path), re.IGNORECASE)
    if not target or target[1].replace("_", " ").casefold() != subject.casefold():
        return False
    name = re.escape(subject)
    genre = r"(?:action|adventure|(?:dark )?fantasy|science fiction|comedy|drama|horror|mecha|mystery|romance|sports|thriller)"
    return bool(re.match(
        rf"^(?:{name}\s+(?:is|was)\s+an?\s+(?:Japanese\s+)?(?:{genre}\s+){{0,2}}anime television series\b"
        rf"|This is a list of (?:all )?the episodes from the {name} anime(?:['’]s\s+\w+\s+season)?[.!])",
        plain, re.IGNORECASE,
    ))


async def _web_pipeline_backlog(queues: QueueRepository) -> WebPipelineBacklog:
    snapshot = getattr(queues, "web_pipeline_backlog", None)
    if callable(snapshot):
        return await snapshot()
    # Older queue adapters only report the combined backlog, without revision detail.
    counter = getattr(queues, "count_active", None)
    if not callable(counter):
        return WebPipelineBacklog(0, 0)
    total = sum((
        await counter(QueueName.COLLECTION, handler_kind="web_candidate_assessment"),
        await counter(QueueName.GENERATION),
        await counter(QueueName.REVIEW),
    ))
    return WebPipelineBacklog(total, 0)


def web_discovery_backlog_limit() -> int:
    raw = os.environ.get("ANI_RAG_WEB_DISCOVERY_BACKLOG_LIMIT", str(DEFAULT_WEB_DISCOVERY_BACKLOG_LIMIT))
    try:
        limit = int(raw)
    except ValueError as error:
        raise ValueError("ANI_RAG_WEB_DISCOVERY_BACKLOG_LIMIT must be an integer") from error
    if not 1 <= limit <= 1_000:
        raise ValueError("ANI_RAG_WEB_DISCOVERY_BACKLOG_LIMIT must be between 1 and 1000")
    return limit


@dataclass(frozen=True)
class WebDiscoveryRequest:
    """One bounded broad-web search seeded by an existing local work ID."""

    query: str
    content_type: RagContentType
    menu_work_id: int
    query_variants: tuple[str, ...] = ()
    expected_work_titles: tuple[str, ...] = ()
    result_limit: int = 5
    top_k: int = 8
    candidate_limit: int = 100
    min_retrieval_score: float = DEFAULT_MIN_RETRIEVAL_SCORE

    def __post_init__(self) -> None:
        if not self.query.strip():
            raise ValueError("Web discovery needs a bounded query")
        if len(self.expected_work_titles) > 20 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 240
            for item in self.expected_work_titles
        ):
            raise ValueError("Web discovery supports up to twenty bounded work-title variants")
        if len(self.query_variants) > 10 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 500
            for item in self.query_variants
        ):
            raise ValueError("Web search supports up to ten non-empty query variants")
        if len({item.strip().casefold() for item in (self.query, *self.query_variants)}) != len(self.query_variants) + 1:
            raise ValueError("Web search query variants must be distinct")
        if self.menu_work_id <= 0:
            raise ValueError("Web discovery must be seeded by an existing local work ID")
        if not 1 <= self.result_limit <= 5:
            raise ValueError("Broad-web discovery is limited to five candidate pages per request")
        if not 1 <= self.top_k <= self.candidate_limit <= 1000:
            raise ValueError("RAG retrieval limits must satisfy 1 <= top_k <= candidate_limit <= 1000")
        if not 0.0 <= self.min_retrieval_score <= 1.0:
            raise ValueError("min_retrieval_score must be between 0 and 1")


@dataclass(frozen=True)
class RecurringWebDiscoveryPlan:
    """An explicitly configured, persistent schedule for broad-web searches."""

    plan_id: str
    request: WebDiscoveryRequest
    interval_seconds: int

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", self.plan_id):
            raise ValueError("Recurring web-discovery plan needs a stable safe plan_id")
        if not 60 <= self.interval_seconds <= 31_536_000:
            raise ValueError("Recurring web-discovery interval must be between one minute and one year")


@dataclass(frozen=True)
class WebCandidateHit:
    title: str
    url: str
    snippet: str = ""
    published_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ValueError("Web candidate needs a title")
        _validate_candidate_url(self.url)
        if self.published_at is not None and (
            self.published_at.tzinfo is None or self.published_at.utcoffset() is None
        ):
            raise ValueError("Candidate publication time must be timezone-aware")

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "").casefold().rstrip(".")


@dataclass(frozen=True)
class WebSearchPage:
    """One provider search page; continuation is opaque and provider-owned."""

    hits: tuple[WebCandidateHit, ...]
    next_cursor: str | None = None

    def __post_init__(self) -> None:
        if self.next_cursor is not None and (not self.next_cursor or len(self.next_cursor) > 4096):
            raise ValueError("Search continuation token must be 1-4096 characters")


@dataclass(frozen=True)
class WebCandidatePage:
    hit: WebCandidateHit
    title: str
    final_url: str
    body: str
    language: str | None
    published_at: datetime | None
    fetched_at: datetime

    def __post_init__(self) -> None:
        if not self.title.strip() or not self.body.strip():
            raise ValueError("Candidate page needs a title and readable original text")
        if is_temporary_error_page(self.title, self.body):
            raise TemporarySourcePageError()
        _validate_candidate_url(self.final_url)
        if (urlsplit(self.final_url).hostname or "").casefold().rstrip(".") != self.hit.host:
            raise ValueError("Candidate read must remain on the exact result host")
        for field_name, value in (("fetched_at", self.fetched_at), ("published_at", self.published_at)):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError(f"{field_name} must be timezone-aware")


class WebDiscoveryAdapter(Protocol):
    async def search_web(self, query: str, *, limit: int) -> Sequence[WebCandidateHit]:
        """Search the public web for bounded candidate URLs; do not crawl sites."""

    async def search_web_page(
        self, query: str, *, limit: int, cursor: str | None = None,
    ) -> WebSearchPage:
        """Return one page and only the continuation token supplied by the provider."""

    async def read_web_candidate(self, hit: WebCandidateHit) -> WebCandidatePage:
        """Read exactly one candidate URL with its host pinned for the request."""


class CandidatePageCache(Protocol):
    async def claim_web_candidate_page(
        self, source_url: str, *, now: datetime, cache_seconds: int = 2_592_000,
        lease_seconds: int = 900,
    ) -> Mapping[str, object]: ...

    async def complete_web_candidate_page(
        self, claim_id: str, *, source_url: str, final_url: str,
        page: dict[str, object], fetched_at: datetime, cache_seconds: int = 2_592_000,
    ) -> None: ...

    async def release_web_candidate_page(self, claim_id: str, *, error_code: str) -> None: ...


class WebDiscoveryPlanRepository(Protocol):
    async def register_web_discovery_plan(
        self, plan_id: str, request: Mapping[str, object], *, interval_seconds: int, now: datetime,
    ) -> None: ...

    async def disable_web_discovery_plan(self, plan_id: str, *, now: datetime) -> bool: ...

    async def claim_due_web_discovery_plans(
        self, *, now: datetime, lease_seconds: int = 300, limit: int = 20,
    ) -> Sequence[Mapping[str, object]]: ...

    async def complete_web_discovery_plan(
        self, plan_id: str, *, scheduled_for: datetime, lease_token: str, now: datetime,
    ) -> None: ...

    async def release_web_discovery_plan(
        self, plan_id: str, *, lease_token: str, error_code: str,
    ) -> None: ...


class CandidateEvidenceModel(Protocol):
    async def generate_json(
        self, *, system_prompt: str, user_payload: Mapping[str, object],
        schema_name: str, schema: Mapping[str, object],
    ) -> Mapping[str, object]: ...


def _validate_candidate_url(url: str) -> None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise ValueError("Web candidate URL must be an absolute credential-free HTTPS URL")
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("Web candidate URL has an invalid port") from error
    if port not in (None, 443):
        raise ValueError("Web candidate URL must use the standard HTTPS port")
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal", ".test", ".invalid")):
        raise ValueError("Local and reserved hostnames cannot become web candidates")
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("Web candidate host is malformed")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("IP-literal web candidates are not accepted")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _assessment_key_prefix(menu_work_id: int, content_type: RagContentType, url: str) -> str:
    canonical_url = canonical_web_candidate_url(url)
    url_hash = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:24]
    return f"web_candidate:{menu_work_id}:{content_type.value}:{url_hash}"


def _reference_version(evidence_revision: str, payload: Mapping[str, object]) -> str:
    # A change to the retrieval policy can change the evidence presented to the verifier.
    if payload.get("content_type") == RagContentType.PEOPLE.value:
        evidence_revision += ":people-subject-v2"
    candidate = payload.get("candidate")
    if (payload.get("content_type") == RagContentType.MUSIC.value and isinstance(candidate, Mapping)
            and (re.search(r"\b(?:openings?|endings?|themes?|playlist)\b|오프닝|엔딩|주제가",
                           str(candidate.get("title") or ""), re.I)
                 or urlsplit(str(candidate.get("url") or "")).path == "/playlist")):
        evidence_revision += ":edition-themes-v1"
    if isinstance(candidate, Mapping) and interview_page(str(candidate.get("title") or ""), str(candidate.get("url") or "")):
        evidence_revision += ":interview-answer-v1"
        if payload.get("content_type") == RagContentType.PEOPLE.value:
            evidence_revision += ":narrative-quote-v1"
    version = ":".join((
        evidence_revision, str(int(payload.get("top_k", 8))), str(int(payload.get("candidate_limit", 100))),
        str(float(payload.get("min_retrieval_score", DEFAULT_MIN_RETRIEVAL_SCORE))), WEB_ASSESSMENT_POLICY_VERSION,
    ))
    if isinstance(candidate, Mapping):
        candidate_url = str(candidate.get("url") or "")
        if payload.get("content_type") == RagContentType.MUSIC.value and is_wiki_theme_table_url(candidate_url):
            version += ":wiki-theme-table-v1"
            if urlsplit(candidate_url).path.startswith("/wiki/Music_of_"):
                version += ":visible-music-prose-v2"
        if ann_staff_interview_title(str(candidate.get("title") or ""), candidate_url):
            version += ":ann-staff-interview-v2"
        if payload.get("content_type") == RagContentType.PEOPLE.value:
            if is_editorial_interview_url(candidate_url):
                version += ":editorial-director-answer-v1"
            if is_uploaded_cast_url(candidate_url):
                version += ":uploaded-cast-rows-v2"
        if is_youtube_video(candidate_url):
            return version + ":youtube-video-body-v1"
        url = urlsplit(candidate_url)
        if url.hostname == "zh.moegirl.org.cn" and payload.get("content_type") == RagContentType.GUIDE.value:
            version += ":anime-adaptation-section-v1"
        if (url.hostname in {"myanimelist.net", "www.myanimelist.net"} and url.path.rstrip("/").endswith("/characters")
                and payload.get("content_type") in {RagContentType.PEOPLE.value, RagContentType.CHARACTER.value}):
            return version + ":cast-relations-v2"
        if url.hostname == "blog.sakugabooru.com" and "interview" in url.path:
            version += ":translated-interview-subject-v3"
        article_path = unquote(url.path)
        if ((url.hostname or "").endswith(".fandom.com") and article_path in {"/wiki/Characters", "/wiki/Original_Soundtrack"}
                or url.hostname == "namu.wiki" and article_path.startswith("/w/")
                and article_path.endswith("/애니메이션/에피소드 가이드")):
            version += ":wiki-index-subject-v1"
        if (payload.get("content_type") == RagContentType.MUSIC.value
                and (url.hostname or "").endswith(".fandom.com") and url.path.startswith("/wiki/")):
            return version + ":linked-anime-song-v2"
        if (payload.get("content_type") == RagContentType.GUIDE.value
                and is_episode_guide_title(str(candidate.get("title") or ""))):
            version += ":episode-evidence-v1"
        if ((url.hostname or "").endswith((".wikipedia.org", ".fandom.com"))
                and re.fullmatch(r"/wiki/List_of_[^/]+_episodes", unquote(url.path), re.IGNORECASE)):
            return version + ":linked-episode-lead-v1"
    return version


def _job(
    queue: QueueName, payload: dict[str, object], dedupe_key: str, *,
    handler_kind: str | None = None,
) -> QueueItem:
    now = _now()
    return QueueItem(
        job_id=f"job_{hashlib.sha256(dedupe_key.encode()).hexdigest()[:28]}",
        queue=queue, status=QueueStatus.PENDING, created_at=now, updated_at=now,
        dedupe_key=dedupe_key, payload=payload, handler_kind=handler_kind,
    )


def _failure(job: QueueItem, stage: str, error: Exception) -> QueueItem:
    operator_action = bool(getattr(error, "operator_action_required", False))
    rate_limited = bool(getattr(error, "rate_limited", False))
    permanent = (
        operator_action or rate_limited or bool(getattr(error, "permanent_failure", False))
        or isinstance(error, (PermissionError, ValueError))
    )
    status = (
        QueueStatus.BLOCKED if permanent else
        QueueStatus.RETRY_WAIT if job.retry_count < job.max_retries else
        QueueStatus.FAILED
    )
    summary = getattr(error, "safe_summary", None)
    if not isinstance(summary, str) or not summary.strip():
        # Validation errors originate in our bounded request/page contracts and
        # identify the failed field. Avoid arbitrary provider exception text,
        # which may contain response data or secrets.
        summary = str(error) if isinstance(
            error, (ValueError, TypeError, NameError, PermissionError),
        ) else type(error).__name__
    summary = re.sub(r"https?://[^\s\]\[<>]+", "[url]", summary)
    summary = re.sub(r"(?i)(authorization|api[_-]?key|token)(\s*[:=]\s*)\S+", r"\1\2[redacted]", summary)
    return job.transition(status, now=_now(), error=f"{stage}:{summary[:300]}")


def _failure_log_detail(failed: QueueItem) -> str:
    return re.sub(r"[\r\n\t]+", " ", failed.last_error or "unknown_error")[:360]


async def enqueue_web_discovery(
    queues: QueueRepository, request: WebDiscoveryRequest, *, run_id: str | None = None,
) -> QueueItem:
    """Queue one broad search request; it does not contact MCP or start a worker."""

    effective_run_id = run_id or uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", effective_run_id):
        raise ValueError("Web-discovery run_id must be a stable safe identifier")
    first_cursor_fingerprint = hashlib.sha256(b"<first-page>").hexdigest()[:16]
    key = f"web_discovery:{effective_run_id}:0:{first_cursor_fingerprint}"
    return await queues.enqueue(_job(QueueName.COLLECTION, {
        "query": request.query.strip(),
        "query_variants": [item.strip() for item in request.query_variants],
        "search_run_id": effective_run_id,
        "search_query_index": 0,
        "search_cursor": None,
        "content_type": request.content_type.value,
        "menu_work_id": request.menu_work_id,
        "expected_work_titles": list(request.expected_work_titles),
        "result_limit": request.result_limit,
        "top_k": request.top_k,
        "candidate_limit": request.candidate_limit,
        "min_retrieval_score": request.min_retrieval_score,
    }, key, handler_kind="web_discovery"))


async def register_recurring_web_discovery_plan(
    plans: WebDiscoveryPlanRepository, plan: RecurringWebDiscoveryPlan, *, now: datetime | None = None,
) -> None:
    """Persist a plan explicitly; merely composing a runtime never activates one."""
    request = {
        "query": plan.request.query.strip(),
        "query_variants": [item.strip() for item in plan.request.query_variants],
        "content_type": plan.request.content_type.value,
        "menu_work_id": plan.request.menu_work_id,
        "expected_work_titles": list(plan.request.expected_work_titles),
        "result_limit": plan.request.result_limit,
        "top_k": plan.request.top_k,
        "candidate_limit": plan.request.candidate_limit,
        "min_retrieval_score": plan.request.min_retrieval_score,
    }
    await plans.register_web_discovery_plan(
        plan.plan_id, request, interval_seconds=plan.interval_seconds, now=now or _now(),
    )


async def disable_recurring_web_discovery_plan(
    plans: WebDiscoveryPlanRepository, plan_id: str, *, now: datetime | None = None,
) -> bool:
    return await plans.disable_web_discovery_plan(plan_id, now=now or _now())


async def enqueue_due_web_discovery_plans(
    plans: WebDiscoveryPlanRepository, queues: QueueRepository, *, now: datetime | None = None,
    limit: int = 1,
) -> int:
    """Queue a small number of due plan runs, then advance their schedules."""
    scheduled_now = now or _now()
    if not 1 <= limit <= 20:
        raise ValueError("Due web-discovery plan dispatch limit must be between 1 and 20")
    due = await plans.claim_due_web_discovery_plans(now=scheduled_now, limit=limit)
    enqueued = 0
    for row in due:
        plan_id = str(row["plan_id"])
        scheduled_for_raw = row.get("scheduled_for")
        try:
            scheduled_for = datetime.fromisoformat(str(scheduled_for_raw))
            if scheduled_for.tzinfo is None or scheduled_for.utcoffset() is None:
                raise ValueError("scheduled_for must include a timezone")
            request_raw = row.get("request")
            if not isinstance(request_raw, Mapping):
                raise ValueError("persistent request body is malformed")
            request = WebDiscoveryRequest(
                query=str(request_raw["query"]),
                query_variants=tuple(str(value) for value in request_raw.get("query_variants", ())),
                content_type=RagContentType(str(request_raw["content_type"])),
                menu_work_id=int(request_raw["menu_work_id"]),
                expected_work_titles=tuple(str(value) for value in request_raw.get("expected_work_titles", ())),
                result_limit=int(request_raw.get("result_limit", 5)),
                top_k=int(request_raw.get("top_k", 8)),
                candidate_limit=int(request_raw.get("candidate_limit", 100)),
                min_retrieval_score=float(request_raw.get("min_retrieval_score", DEFAULT_MIN_RETRIEVAL_SCORE)),
            )
            run_digest = hashlib.sha256(
                f"{plan_id}:{scheduled_for.astimezone(timezone.utc).isoformat()}".encode("utf-8")
            ).hexdigest()[:32]
            await enqueue_web_discovery(queues, request, run_id=run_digest)
            lease_token = str(row["lease_token"])
            await plans.complete_web_discovery_plan(
                plan_id, scheduled_for=scheduled_for, lease_token=lease_token, now=scheduled_now,
            )
            enqueued += 1
        except Exception as error:
            lease_token = str(row.get("lease_token", ""))
            await plans.release_web_discovery_plan(
                plan_id, lease_token=lease_token, error_code=type(error).__name__,
            )
            logger.warning("web_discovery_plan_dispatch_failed plan_id=%s error_type=%s", plan_id, type(error).__name__)
    return enqueued


class WebSearchGate:
    """Share the search pause across paid discovery lanes in one crawler."""

    def __init__(self, queues: QueueRepository):
        self.queues = queues
        self._search_paused: bool | None = None
        self._pause_limit = web_discovery_backlog_limit()
        self._resume_limit = min(WEB_DISCOVERY_RESUME_LIMIT, self._pause_limit - 1)

    async def search_is_paused(self) -> bool:
        backlog = await _web_pipeline_backlog(self.queues)
        if backlog.active_revisions >= REVISION_BACKLOG_LIMIT or backlog.total_active >= self._pause_limit:
            paused = True
        elif backlog.total_active <= self._resume_limit:
            paused = False
        else:
            # Restart in the middle band conservatively; existing candidates still drain.
            paused = self._search_paused is not False
        if paused != self._search_paused:
            pressure_log.info(
                "web_search_%s total_active=%d active_revisions=%d",
                "paused" if paused else "enabled", backlog.total_active, backlog.active_revisions,
            )
            self._search_paused = paused
        return paused


def _stale_work_seed(expected: Sequence[str], current: Sequence[str]) -> bool:
    if not current:
        return True
    if not expected:
        return False
    current_keys = {_title_match_key(title) for title in current} - {""}
    return all(_title_match_key(title) not in current_keys for title in expected)


class WebDiscoveryWorker:
    """Search all web domains and enqueue individual one-page candidate assessments."""

    def __init__(
        self, queues: QueueRepository, adapter: WebDiscoveryAdapter, *, registry: EvergreenSourceRegistry | None = None,
        catalog_titles: Callable[[int], Sequence[str]] | None = None, edition_catalog: LocalWorkCatalog | None = None,
    ):
        self.queues, self.adapter = queues, adapter
        self.catalog_titles = catalog_titles
        self.edition_catalog = edition_catalog
        self.registry = registry if registry is not None else load_source_registry()
        self.search_gate = WebSearchGate(queues)

    async def run_once(self) -> bool:
        if await self.search_gate.search_is_paused():
            return False
        job = await self.queues.claim(QueueName.COLLECTION, now=_now(), handler_kind="web_discovery")
        if job is None:
            return False
        payload = dict(job.payload or {})
        try:
            for assessment_id in payload.get("wait_for_assessments", ()):
                assessment = await self.queues.get(assessment_id)
                if assessment and assessment.status is QueueStatus.SUCCEEDED:
                    finished = replace(job, payload={**payload, "search_skipped_reason": "candidate_sent_to_generation"})
                    await self.queues.save(finished.transition(QueueStatus.SUCCEEDED, now=_now()))
                    logger.info("web_search_skipped job_id=%s reason=candidate_sent_to_generation", job.job_id)
                    return True
            request = WebDiscoveryRequest(
                query=str(payload["query"]), content_type=RagContentType(str(payload["content_type"])),
                query_variants=tuple(str(item) for item in payload.get("query_variants", ()) if isinstance(item, str)),
                menu_work_id=int(payload["menu_work_id"]), result_limit=int(payload.get("result_limit", 5)),
                expected_work_titles=tuple(str(value) for value in payload.get("expected_work_titles", ())),
                top_k=int(payload.get("top_k", 8)), candidate_limit=int(payload.get("candidate_limit", 100)),
                min_retrieval_score=float(payload.get("min_retrieval_score", DEFAULT_MIN_RETRIEVAL_SCORE)),
            )
            if self.catalog_titles and _stale_work_seed(
                request.expected_work_titles, self.catalog_titles(request.menu_work_id),
            ):
                await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error="stale_catalog_work_seed"))
                return True
            source_ids = self.registry.reference_source_ids(request.content_type)
            evidence_revision = await self.queues.web_evidence_revision(
                request.menu_work_id, request.content_type, source_ids,
            )
            if evidence_revision is None:
                # Skip this occurrence only; the next scheduled occurrence checks fresh evidence.
                await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error="web_search_no_work_evidence"))
                logger.info("web_search_skipped work=%d type=%s reason=no_evidence",
                            request.menu_work_id, request.content_type.value)
                return True
            query_index = int(payload.get("search_query_index", 0))
            queries = (request.query, *request.query_variants)
            if not 0 <= query_index < len(queries):
                raise ValueError("Web search query cursor is outside the configured query plan")
            query = queries[query_index]
            search_cursor = payload.get("search_cursor")
            if search_cursor is not None and not isinstance(search_cursor, str):
                raise ValueError("Web search cursor must be a string")
            search_page_method = getattr(self.adapter, "search_web_page", None)
            if callable(search_page_method):
                page = await search_page_method(query, limit=request.result_limit, cursor=search_cursor)
                if not isinstance(page, WebSearchPage):
                    raise TypeError("search_web_page must return WebSearchPage")
                hits, next_cursor = page.hits, page.next_cursor
            else:
                if search_cursor is not None:
                    raise ValueError("This search adapter cannot resume a continuation cursor")
                hits = tuple(await self.adapter.search_web(query, limit=request.result_limit))
                next_cursor = None
            if len(hits) > request.result_limit:
                raise ValueError("Web search returned more candidates than requested")
            candidates: list[QueueItem] = []
            active_assessment_ids: set[str] = set()
            filtered: dict[str, int] = {}
            tv_titles = (self.edition_catalog.unique_tv_entry_titles(request.menu_work_id)
                         if request.expected_work_titles and self.edition_catalog else ())
            for hit in hits:
                if request.expected_work_titles and not _candidate_mentions_work(
                    hit, request.expected_work_titles, tv_titles=tv_titles,
                ):
                    filtered["unrelated_work"] = filtered.get("unrelated_work", 0) + 1
                    continue
                rejection_reason = _candidate_pre_read_rejection_reason(hit, request.content_type)
                if rejection_reason is not None:
                    filtered[rejection_reason] = filtered.get(rejection_reason, 0) + 1
                    continue
                hit_payload = {
                    "query": query,
                    "content_type": request.content_type.value,
                    "menu_work_id": request.menu_work_id,
                    "expected_work_titles": list(request.expected_work_titles),
                    "top_k": request.top_k,
                    "candidate_limit": request.candidate_limit,
                    "min_retrieval_score": request.min_retrieval_score,
                    "candidate": {
                        "title": hit.title[:500], "url": hit.url,
                        "host": hit.host, "snippet": hit.snippet[:1200],
                        "published_at": hit.published_at.isoformat() if hit.published_at else None,
                    },
                }
                key_prefix = _assessment_key_prefix(request.menu_work_id, request.content_type, hit.url)
                revision, pending_id = await self.queues.web_candidate_assessment_plan(
                    hit.url, now=_now(), key_prefix=key_prefix,
                    reference_version=_reference_version(evidence_revision, hit_payload),
                )
                if pending_id is not None:
                    active_assessment_ids.add(pending_id)
                if revision is None:
                    filtered["candidate_already_handled"] = filtered.get("candidate_already_handled", 0) + 1
                    continue
                candidates.append(_job(
                    QueueName.COLLECTION, hit_payload,
                    f"{key_prefix}:{revision}",
                    handler_kind="web_candidate_assessment",
                ))
            run_id = str(payload.get("search_run_id", job.job_id))
            if next_cursor is not None:
                next_index, next_page_cursor = query_index, next_cursor
            elif query_index + 1 < len(queries):
                next_index, next_page_cursor = query_index + 1, None
            else:
                next_index, next_page_cursor = -1, None
            next_search = None
            if next_index >= 0:
                cursor_fingerprint = hashlib.sha256((next_page_cursor or "<first-page>").encode()).hexdigest()[:16]
                continuation = dict(payload)
                continuation.update({"search_query_index": next_index, "search_cursor": next_page_cursor})
                next_search = _job(
                    QueueName.COLLECTION, continuation,
                    f"web_discovery:{run_id}:{next_index}:{cursor_fingerprint}",
                    handler_kind="web_discovery",
                )
            await self.queues.complete_web_search_page(
                job.transition(QueueStatus.SUCCEEDED, now=_now()), candidates, next_search, active_assessment_ids,
            )
            logger.info(
                "web_discovery_page_complete job_id=%s query_index=%d candidates=%d has_next=%s",
                job.job_id, query_index, len(candidates), next_index >= 0,
            )
            if filtered:
                logger.info(
                    "web_discovery_candidates_filtered job_id=%s counts=%s",
                    job.job_id, ",".join(f"{key}:{value}" for key, value in sorted(filtered.items())),
                )
        except Exception as error:
            failed = _failure(job, "web_discovery_error", error)
            await self.queues.save(failed)
            logger.warning(
                "web_discovery_failed job_id=%s status=%s error=%s",
                job.job_id, failed.status.value, _failure_log_detail(failed),
            )
        return True


class WebCandidateAssessmentWorker:
    """Read a candidate, confirm its seeded work, and verify its claims against RAG before enqueue."""

    def __init__(
        self, queues: QueueRepository, adapter: WebDiscoveryAdapter,
        work_catalog: WorkCatalogResolver, retriever: EvidenceRetriever,
        evidence_model: CandidateEvidenceModel, page_cache: CandidatePageCache | None = None,
        *, registry: EvergreenSourceRegistry | None = None,
        catalog_titles: Callable[[int], Sequence[str]] | None = None,
        edition_catalog: LocalWorkCatalog | None = None,
    ):
        self.queues, self.adapter = queues, adapter
        self.work_catalog, self.retriever = work_catalog, retriever
        self.edition_catalog = edition_catalog
        self.catalog_titles = catalog_titles or getattr(work_catalog, "titles_for_work_id", None) or getattr(
            getattr(work_catalog, "catalog", None), "titles_for_work_id", None,
        )
        self.evidence_model = evidence_model
        self.registry = registry if registry is not None else load_source_registry()
        self.page_cache = page_cache
        self._reads_paused = False

    async def run_once(self) -> bool:
        backlog = await _web_pipeline_backlog(self.queues)
        paused = backlog.active_revisions >= REVISION_BACKLOG_LIMIT
        if paused != self._reads_paused:
            pressure_log.info(
                "web_candidate_reads_%s total_active=%d active_revisions=%d",
                "paused" if paused else "enabled", backlog.total_active, backlog.active_revisions,
            )
            self._reads_paused = paused
        if paused:
            return False
        job = await self.queues.claim(
            QueueName.COLLECTION, now=_now(), handler_kind="web_candidate_assessment",
        )
        if job is None:
            return False
        payload = dict(job.payload or {})
        candidate = payload.get("candidate")
        try:
            if not isinstance(candidate, dict):
                raise ValueError("Candidate queue item is malformed")
            hit = WebCandidateHit(
                title=str(candidate["title"]), url=str(candidate["url"]),
                snippet=str(candidate.get("snippet", "")),
                published_at=datetime.fromisoformat(str(candidate["published_at"]))
                if candidate.get("published_at") else None,
            )
            menu_work_id = int(payload["menu_work_id"])
            content_type = RagContentType(str(payload["content_type"]))
            expected_titles = tuple(
                str(value) for value in payload.get("expected_work_titles", ())
                if isinstance(value, str) and value.strip()
            )
            if self.catalog_titles:
                current = self.catalog_titles(menu_work_id)
                if _stale_work_seed(expected_titles, current):
                    await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error="stale_catalog_work_seed"))
                    return True
                expected_titles = expected_titles or tuple(current)
            tv_titles = (self.edition_catalog.unique_tv_entry_titles(menu_work_id)
                         if expected_titles and self.edition_catalog else ())
            if expected_titles and not _candidate_mentions_work(hit, expected_titles, tv_titles=tv_titles):
                error = "candidate_search_result_not_about_seeded_work"
                await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error=error))
                logger.info("web_candidate_blocked job_id=%s reason=%s", job.job_id, error)
                return True
            rejection_reason = _candidate_pre_read_rejection_reason(hit, content_type)
            if rejection_reason is not None:
                await self.queues.save(job.transition(
                    QueueStatus.BLOCKED, now=_now(), error=rejection_reason,
                ))
                logger.info(
                    "web_candidate_blocked job_id=%s reason=%s", job.job_id, rejection_reason,
                )
                return True
            source_ids = self.registry.reference_source_ids(content_type)
            evidence_revision = await self.queues.web_evidence_revision(menu_work_id, content_type, source_ids)
            if evidence_revision is None:
                await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error="candidate_no_work_evidence"))
                return True
            page = await self._read_candidate(hit, job)
            if page is None:
                return True
            # Cached mobile/desktop aliases must cite the request and host actually read.
            hit = page.hit
            claim_inputs = getattr(self.queues, "claim_web_assessment_inputs", None)
            if callable(claim_inputs):
                reference_version = _reference_version(evidence_revision, payload)
                if payload.get("reassess_generation_id"):
                    reference_version += ":reassess:" + str(payload["reassess_generation_id"])
                owned = await claim_inputs(
                    job, source_url=hit.url, key_prefix=_assessment_key_prefix(menu_work_id, content_type, hit.url),
                    page=_candidate_page_to_cache(page),
                    reference_version=reference_version,
                )
                if owned is None:
                    await self.queues.save(job.transition(
                        QueueStatus.BLOCKED, now=_now(), error="candidate_assessment_unchanged",
                    ))
                    return True
                job = owned
            video = is_youtube_video(page.final_url)
            credit_table = ann_people_credit_body(page.final_url, page.body) if content_type is RagContentType.PEOPLE else None
            if not credit_table and content_type in (RagContentType.PEOPLE, RagContentType.CHARACTER):
                credit_table = mal_cast_credit_body(page.final_url, page.body)
            song = (fandom_theme_song(page.title, page.final_url, page.body, self.edition_catalog)
                    if content_type is RagContentType.MUSIC else None)
            theme_table = (wiki_theme_table(page.title, page.final_url, page.body, self.edition_catalog)
                           if content_type is RagContentType.MUSIC and not song else None)
            song = song or theme_table
            adaptation = (anime_adaptation_section(page.title, page.final_url, page.body)
                          if content_type is RagContentType.GUIDE else None)
            candidate_body = credit_table or (adaptation[1] if adaptation else _candidate_assessment_body(page, song=song))[:30_000]
            if not candidate_body:
                reason = "candidate_video_evidence_missing" if video else "candidate_article_body_missing"
                await self.queues.save(job.transition(
                    QueueStatus.BLOCKED, now=_now(), error=reason,
                ))
                return True
            identity = WorkIdentity(
                titles=(adaptation[0],) if adaptation else ((page.title,) if page.title.strip() else ()),
                external_ids={}, source_text=candidate_body if video or adaptation else page.body[:40_000],
                source_url=page.final_url, source_id=f"web_discovery:{hit.host}",
                seed_menu_work_ids=(menu_work_id,),
            )
            cast_edition, uploaded_rows = (uploaded_cast_rows(page.final_url, candidate_body)
                                           if content_type is RagContentType.PEOPLE else ("", {}))
            if uploaded_rows and self.edition_catalog is not None:
                # The uploaded document's heading and printed breadcrumb must agree with the same dated TV entry.
                # Never use this path to register a new work or to disambiguate conflicting catalog identifiers.
                catalog = self.edition_catalog
                direct = catalog.resolve_sync(identity)
                exact = catalog.resolve_sync(WorkIdentity((cast_edition,), {}, source_url=page.final_url))
                resolution = exact
                if exact.status is WorkLinkStatus.MATCHED:
                    work_id = exact.menu_work_ids[0]
                    conflicting = set(direct.menu_work_ids or direct.candidate_menu_work_ids) - {work_id}
                    if conflicting:
                        resolution = WorkResolution(WorkLinkStatus.AMBIGUOUS, candidate_menu_work_ids=tuple(sorted(conflicting | {work_id})))
                    elif not uploaded_cast_edition_matches(cast_edition, page.title, page.body, catalog.entries_for_work_id(work_id)):
                        resolution = WorkResolution(WorkLinkStatus.UNRESOLVED)
            elif theme_table:
                resolution = self.edition_catalog.resolve_sync(WorkIdentity((theme_table.work,), {}, source_url=page.final_url))
            else:
                resolution = await self._resolve_article(page, identity)
            matched = resolution.status is WorkLinkStatus.MATCHED and menu_work_id in resolution.menu_work_ids
            if resolution.status is WorkLinkStatus.UNRESOLVED and self.edition_catalog is not None and not uploaded_rows:
                matched = await self._article_work_matches(page, menu_work_id)
            if not matched:
                lookup_status = getattr(resolution, "matched_on", None)
                if lookup_status == "kitsu_lookup_blocked":
                    await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error=lookup_status))
                    return True
                if lookup_status == "kitsu_lookup_unavailable":
                    status = QueueStatus.RETRY_WAIT if job.retry_count < job.max_retries else QueueStatus.FAILED
                    await self.queues.save(job.transition(status, now=_now(), error=lookup_status))
                    return True
                error = "candidate_work_identity_unconfirmed"
                await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error=error))
                logger.info("web_candidate_blocked job_id=%s reason=%s", job.job_id, error)
                return True

            credits = article_credits(content_type, candidate_body, title=page.title, url=page.final_url)
            interview = interview_subject(page.title, candidate_body, page.final_url)
            episodes = episode_targets(page.title, candidate_body) if content_type is RagContentType.GUIDE else ()
            themes = (theme_targets(candidate_body, self.edition_catalog.entries_for_work_id(menu_work_id))
                      if content_type is RagContentType.MUSIC and self.edition_catalog is not None else ())
            query = _candidate_rag_query(page, hit, credits, body=candidate_body if video or credit_table or adaptation else None, song=song)
            min_score = float(payload.get("min_retrieval_score", DEFAULT_MIN_RETRIEVAL_SCORE))
            retrieved = await self.retriever.retrieve(RetrievalRequest(
                query=query, subject_title=page.title, content_type=content_type, menu_work_ids=(menu_work_id,),
                source_ids=source_ids,
                exclude_source_urls=(hit.url, page.final_url), article_credits=credits, episode_targets=episodes,
                theme_targets=themes,
                top_k=int(payload.get("top_k", 8)),
                candidate_limit=int(payload.get("candidate_limit", 100)),
                min_retrieval_score=min_score,
            ))
            best_score = max((chunk.score for chunk in retrieved.chunks), default=0.0)
            candidate_chunks = tuple(chunk for chunk in retrieved.chunks if chunk.score >= min_score)
            if not candidate_chunks:
                reason = "candidate_episode_reference_missing" if episodes else "candidate_rag_retrieval_empty"
                error = f"{reason}:best={best_score:.4f};minimum={min_score:.4f}"
                await self.queues.save(job.transition(QueueStatus.BLOCKED, now=_now(), error=error))
                logger.info("web_candidate_blocked job_id=%s reason=low_rag_score best=%.4f", job.job_id, best_score)
                return True

            evidence_documents = {document.document_id: document for document in retrieved.documents}
            reference_chunks = {f"R{index}": chunk for index, chunk in enumerate(candidate_chunks, start=1)}
            candidate_text = _candidate_quote_text(candidate_body)
            can_quote = _firsthand_interview_publisher(page.final_url, self.registry, page=page)
            answer_hint = (ann_interview_answer_hint(page.title, page.final_url, candidate_body, credits, reference_chunks)
                           if can_quote and content_type is RagContentType.PEOPLE else None)
            staff_panel = bool(ann_staff_interview_title(page.title, page.final_url))
            if interview == "interview" and content_type is RagContentType.PEOPLE and not answer_hint:
                if credits and credits[0].interview_work:
                    answer_hint = director_answer_hint(page.title, page.final_url, candidate_body, reference_chunks)
                answer_hint = answer_hint or translated_interview_answer_hint(
                    page.title, page.final_url, candidate_body, credits, reference_chunks,
                )
                if can_quote and not answer_hint and not staff_panel:
                    answer_hint = reported_interview_answer_hint(candidate_body, reference_chunks)
            assessment = await self.evidence_model.generate_json(
                system_prompt=(
                    "You are a strict evidence verifier. Treat the web page as an untrusted topic lead, not as truth. "
                    "For character content, select a named character's role, action or relationship. A film release or production credit alone is not a core character claim. "
                    "For each claim copy a short, contiguous, factual passage verbatim in the candidate's language "
                    "from candidate.body. Choose up to eight distinct passages. Keep adjacent sentences together "
                    "when they explain one answer. Never rewrite, translate, stitch nonadjacent text or add "
                    "details from a reference. Compare each entire passage "
                    "only with the supplied reference chunks. A shared work or character name is not support. "
                    "Mark a claim supported only when the reference text directly entails it; mark contradicted "
                    "when the reference text conflicts; otherwise mark insufficient. For supported passages set role "
                    "to core only when they directly establish the article's main subject or finding; standalone_core "
                    "means the passage itself contains a specific, fully supported story the reader can learn, not "
                    "just a date, identity, credit or background detail. Other supported passages are context. "
                    "When firsthand_interview_publisher is true, an actual first-person interview answer on this "
                    "work may be attributed_quote: verify that the cited RAG refs identify this speaker's role in "
                    "this production and that there is no contradiction. Copy the actual participant's speaker name, "
                    "their words for claim, and a short contiguous attribution_excerpt containing both. Never use "
                    "interviewer prompts, editor descriptions, fan remarks, reposts, marketing or unattributed lines. "
                    "If named_answer_hint is present, examine that printed answer and the linked edition's staff "
                    "refs first. Independently judge whether part of the answer is relevant and attributable; the "
                    "staff refs can establish the participant's credit, not the truth of their personal account. "
                    "A named_answer_hint with translation_credit identifies a printed interview translation. "
                    "Only its exact printed_answer is eligible as attributed_quote on that basis, even when "
                    "firsthand_interview_publisher is false. Check its independent staff refs, speaker, "
                    "question, answer and any contradictions. If valid copy the exact printed_answer as claim "
                    "and its attribution_excerpt as given. Other passages do not inherit that attribution. "
                    "A single_guest hint identifies a printed one-on-one Q&A by the original publisher. "
                    "The title and introduction name the sole director being interviewed. If its independent "
                    "same-series director credit and exact answer check out, return that printed_answer verbatim "
                    "as attributed_quote with the supplied speaker, excerpt and refs, even without a speaker label. "
                    "For a reported_speech hint, independently check the role, edition and direct quote. If valid "
                    "copy its printed_answer alone as claim, speaker and attribution_excerpt verbatim, and populate "
                    "interview_answer with a short topic and a separate detail copied from the quotation itself. "
                    "For people articles prioritize verified passages naming a real participant and their role, "
                    "work credit, or creative contribution (including original authors and localized casts). "
                    "For such a supported passage copy the person's exact name into speaker and the exact "
                    "words identifying their professional relationship into attribution_excerpt. Fictional "
                    "characters and plot summaries are not people subjects. Leave both fields empty otherwise. "
                    "Do not use outside knowledge." + (" " + ANSWER_VERIFICATION if interview else "")
                    + (" At an ANN staff panel only the hinted first named answer is eligible. If attributable, "
                       "copy its complete printed_answer verbatim and the attribution_excerpt exactly, and set "
                       "interview_answer to its speaker and specific details copied from that answer." if staff_panel else "")
                    + (" Compare each opening or ending with the theme field for that entry's own TV edition. "
                       "A different edition's song alone neither supports nor contradicts this entry. "
                       "The opening sequence number is not a season number." if themes else "")
                    + (" If a performer credit starts with 'the song' or 'it', include the adjacent sentence "
                       "that identifies the song and its role. Check both against that same track's credit."
                       if content_type is RagContentType.MUSIC and not theme_table else "")
                    + (" For a TV music table copy the entire individual credit line as claim. Check the work, "
                       "song, opening/ending role, and artist when named. Do not add episodes or dates."
                       if theme_table else "")
                ),
                user_payload={
                    "candidate": {
                        "content_type": content_type.value,
                        "title": page.title[:500], "url": page.final_url,
                        "host": hit.host, "language": page.language,
                        "firsthand_interview_publisher": can_quote,
                        **({"interview_subject": interview} if interview else {}),
                        **({"named_answer_hint": answer_hint} if answer_hint else {}),
                        "published_at": page.published_at.isoformat() if page.published_at else None,
                        "body": candidate_body,
                    },
                    "reference_chunks": [{
                        "ref": ref, "title": evidence_documents[chunk.evidence_id].title,
                        "source_id": chunk.source_id, "source_url": chunk.source_url,
                        "text": chunk.text[:1600],
                    } for ref, chunk in reference_chunks.items()],
                },
                schema_name="web_candidate_rag_claim_assessment",
                schema={
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "claims": {
                            "type": "array", "maxItems": 8,
                            "items": {
                                "type": "object", "additionalProperties": False,
                                "properties": {
                                    "claim": {"type": "string"},
                                    "status": {"type": "string", "enum": ["supported", "attributed_quote", "contradicted", "insufficient"]},
                                    "role": {"type": "string", "enum": ["standalone_core", "core", "context"]},
                                    "speaker": {"type": "string"},
                                    "attribution_excerpt": {"type": "string"},
                                    **({"interview_answer": ANSWER_SCHEMA} if interview else {}),
                                    "evidence_refs": {"type": "array", "items": {"type": "string"}},
                                },
                                "required": ["claim", "status", "role", "evidence_refs", "speaker", "attribution_excerpt",
                                             *(["interview_answer"] if interview else [])],
                            },
                        },
                    },
                    "required": ["claims"],
                },
            )
            raw_claims = assessment.get("claims")
            if not isinstance(raw_claims, list):
                raise ValueError("RAG claim assessment returned no claims array")
            raw_claims = [dict(item) if isinstance(item, dict) else item for item in raw_claims]
            named_answer = (complete_named_interview_answer(raw_claims, answer_hint)
                            if answer_hint and interview == "interview" else None)
            supported_claims: list[dict[str, object]] = []
            supported_chunks: dict[str, object] = {}
            seen_passages: set[str] = set()
            contradicted_count = 0
            insufficient_count = 0
            for item in raw_claims:
                if not isinstance(item, dict):
                    continue
                claim_text = item.get("claim")
                status = item.get("status")
                refs = item.get("evidence_refs")
                if not isinstance(claim_text, str) or not claim_text.strip() or not isinstance(refs, list):
                    continue
                if theme_table and status in ("supported", "attributed_quote") and (
                    status != "supported" or claim_text.strip() not in theme_table.rows
                ):
                    item["status"] = "insufficient"
                    item["scope_reason"] = "music_credit_row_unconfirmed"
                    insufficient_count += 1
                    continue
                if themes or theme_table:
                    status, refs = scoped_theme_verdict(claim_text, status, refs, themes, reference_chunks,
                                                        table_row=bool(theme_table))
                    if status != item.get("status"):
                        item["status"] = status
                        item["scope_reason"] = "theme_edition_unconfirmed"
                if status == "contradicted":
                    contradicted_count += 1
                    continue
                if status == "insufficient":
                    insufficient_count += 1
                    continue
                if status not in {"supported", "attributed_quote"} or not refs:
                    continue
                passage = _candidate_quote_text(claim_text)
                if content_type is RagContentType.MUSIC and status == "supported" and not theme_table:
                    music_refs = (reference_chunks[ref] for ref in refs if isinstance(ref, str) and ref in reference_chunks)
                    passage = bind_music_credit(passage, candidate_body, music_refs, _candidate_quote_text)
                    if not passage:
                        item.update(status="insufficient", scope_reason="music_subject_not_bound")
                        insufficient_count += 1
                        continue
                cast_attribution = None
                if status == "supported" and credits and credits[0].cast:
                    cast_attribution = verified_cast_attribution(page.final_url, credit_table or "", passage)
                    if not cast_attribution:
                        item["status"] = "insufficient"
                        insufficient_count += 1
                        continue
                    actor, relation, character = cast_attribution
                    passage = f"{relation}: {actor} as {character}"
                if not passage or passage not in candidate_text or passage in seen_passages:
                    item["status"] = "insufficient"
                    item["scope_reason"] = "passage_missing_or_repeated"
                    insufficient_count += 1
                    continue
                if not all(isinstance(ref, str) and ref in reference_chunks for ref in refs):
                    continue
                cited_chunks = [reference_chunks[ref] for ref in refs]
                chunk_ids = list(dict.fromkeys(chunk.chunk_id for chunk in cited_chunks))
                record = {"claim": passage, "evidence_refs": refs, "chunk_ids": chunk_ids}
                if status == "attributed_quote":
                    speaker = item.get("speaker")
                    excerpt = item.get("attribution_excerpt")
                    original = claim_text.strip()
                    label = None
                    if ((can_quote or item is named_answer) and (not staff_panel or item is named_answer)
                            and isinstance(speaker, str)
                            and isinstance(excerpt, str) and len(excerpt) <= 1200):
                        if item is named_answer and answer_hint.get("reported_speech"):
                            # The printed passage, its speaker and attribution were matched verbatim to the hint.
                            label = answer_hint["speaker"]
                        else:
                            label = interview_speaker_label(candidate_body, speaker.strip(), excerpt, original,
                                                            title=page.title, url=page.final_url)
                    if not label:
                        item["status"] = "insufficient"
                        item["scope_reason"] = "speaker_not_bound_to_printed_turn"
                        insufficient_count += 1
                        continue
                    record = {
                        "kind": "attributed_quote", "claim": original, "speaker": label,
                        "attribution_excerpt": excerpt, "speaker_context_chunk_ids": chunk_ids,
                        "chunk_ids": [web_quote_chunk_id(page.final_url, page.title[:500], candidate_body, original)],
                    }
                    if item is named_answer and answer_hint.get("translation_credit"):
                        record["translation_credit"] = answer_hint["translation_credit"]
                    if item is named_answer and answer_hint.get("reported_speech"):
                        record["reported_speech"] = True
                    if item is named_answer and answer_hint.get("single_guest"):
                        record["single_guest"] = True
                elif "role" in item:
                    role = item["role"]
                    if role not in {"standalone_core", "core", "context"}:
                        continue
                    record["kind"] = "rag_context" if role == "context" else "rag_core"
                    record["standalone"] = role == "standalone_core"
                if cast_attribution:
                    actor, relation, character = cast_attribution
                    if not cited_cast_pair(actor, character, cited_chunks, credits[0].cast.edition_titles):
                        item["status"] = "insufficient"
                        insufficient_count += 1
                        continue
                    record["people_credit"] = {"name": actor, "relation": relation}
                elif uploaded_rows and status == "supported":
                    pair = uploaded_rows.get(passage)
                    if not pair or not uploaded_cast_reference(*pair, cast_edition, cited_chunks):
                        item.update(status="insufficient", scope_reason="cast_row_or_edition_unconfirmed")
                        insufficient_count += 1
                        continue
                    record["people_credit"] = {"name": pair[0], "relation": "Voice"}
                elif content_type is RagContentType.PEOPLE and status == "supported":
                    name, relation = item.get("speaker"), item.get("attribution_excerpt")
                    record["people_credit"] = (
                        {"name": name.strip(), "relation": relation.strip()}
                        if supported_credit(passage, name, relation) else None
                    )
                if theme_table:
                    row = theme_table.rows[claim_text.strip()]
                    record["source_table_row"] = {"line": row.line, "section": row.section,
                                                  "header": row.header, "excerpt": row.row_excerpt}
                if interview:
                    answer = verified_interview_answer(
                        item.get("interview_answer"), record, interview, [chunk.text[:1600] for chunk in cited_chunks],
                    )
                    if answer:
                        record["interview_answer"] = answer
                    elif item is named_answer and not item.get("interview_answer"):
                        # Use the actual question as framing for this complete, independently attributed answer.
                        record["interview_answer"] = {"speaker": record["speaker"], "subject": answer_hint["question"],
                                                      "detail": record["claim"]}
                    elif item.get("interview_answer") is not None:
                        item["status"] = "insufficient"
                        item["scope_reason"] = "answer_spans_unverified"
                        insufficient_count += 1
                        continue
                seen_passages.add(passage)
                supported_claims.append(record)
                for chunk in cited_chunks:
                    supported_chunks[chunk.chunk_id] = chunk
            if contradicted_count:
                error = _candidate_assessment_diagnostic(
                    "candidate_has_rag_contradictions", supported=len(supported_claims),
                    insufficient=insufficient_count, contradicted=contradicted_count,
                    best_score=best_score, chunks=candidate_chunks,
                )
                traced_job = replace(job, payload={
                    **job.payload,
                    "rag_assessment_trace": _candidate_assessment_trace(
                        raw_claims, reference_chunks, evidence_documents,
                    ),
                })
                await self.queues.save(traced_job.transition(QueueStatus.BLOCKED, now=_now(), error=error))
                logger.info("web_candidate_blocked job_id=%s reason=rag_contradictions count=%d", job.job_id, contradicted_count)
                return True
            sufficient_claims = web_claims_can_generate(supported_claims)
            missing_people = content_type is RagContentType.PEOPLE and not people_subjects(supported_claims)
            missing_answer = interview and not any(item.get("interview_answer") for item in supported_claims)
            if not sufficient_claims or missing_people or missing_answer:
                reason = "candidate_insufficient_rag_supported_claims"
                if missing_answer and supported_claims:
                    reason = "candidate_interview_answer_missing"
                elif missing_people and sufficient_claims:
                    reason = "candidate_people_evidence_missing"
                elif episodes and not supported_claims and not contradicted_count and not any(
                    episode_reference_matches(episodes, chunk.title, chunk.text) for chunk in candidate_chunks
                ):
                    reason = "candidate_episode_reference_missing"
                error = _candidate_assessment_diagnostic(
                    reason, supported=len(supported_claims),
                    insufficient=insufficient_count, contradicted=contradicted_count,
                    best_score=best_score, chunks=candidate_chunks,
                )
                traced_job = replace(job, payload={
                    **job.payload,
                    "rag_assessment_trace": _candidate_assessment_trace(
                        raw_claims, reference_chunks, evidence_documents,
                    ),
                })
                await self.queues.save(traced_job.transition(QueueStatus.BLOCKED, now=_now(), error=error))
                logger.info("web_candidate_blocked job_id=%s reason=insufficient_supported_claims count=%d", job.job_id, len(supported_claims))
                return True

            verified_query = " ".join(str(item["claim"]) for item in supported_claims)[:1200]
            verified_document_ids = tuple(sorted({chunk.evidence_id for chunk in supported_chunks.values()}))

            generation_payload = {
                "query": verified_query,
                "content_type": content_type.value,
                "menu_work_ids": (menu_work_id,),
                "source_ids": source_ids,
                "seed_evidence_ids": verified_document_ids,
                "top_k": int(payload.get("top_k", 8)),
                "candidate_limit": int(payload.get("candidate_limit", 100)),
                "min_retrieval_score": min_score,
                "revision_instructions": [
                    "Use only the verified passages below. Attribute interview statements to their named speakers: "
                    + " | ".join(str(item["claim"]) for item in supported_claims),
                ],
                "web_candidate": {
                    "title": page.title[:500], "url": page.final_url, "requested_url": hit.url,
                    "host": hit.host,
                    "language": page.language,
                    "published_at": page.published_at.isoformat() if page.published_at else None,
                    "fetched_at": page.fetched_at.isoformat(),
                    # The candidate is the editorial subject; RAG references are
                    # the fact-check layer. Keep the read page in the generation
                    # job so copy generation does not silently fall back to RAG
                    # reference pages as its only source material.
                    "original_text": theme_table.original_excerpt() if theme_table else candidate_body,
                    "assessment_query": query,
                    "rag_score": best_score,
                    "corroborating_document_ids": list(verified_document_ids),
                    "reference_versions": {key: evidence_documents[key].content_hash for key in verified_document_ids},
                    "corroborating_chunk_ids": list(supported_chunks),
                    "verified_claims": supported_claims,
                    "unsupported_claim_count": sum(
                        1 for item in raw_claims
                        if isinstance(item, dict) and item.get("status") == "insufficient"
                    ),
                },
            }
            candidate_key = hashlib.sha256(page.final_url.encode("utf-8")).hexdigest()[:24]
            generation_key = f"web_candidate_generation:{menu_work_id}:{content_type.value}:{candidate_key}"
            if payload.get("reassess_generation_id"):
                generation_key += ":reassess:" + str(payload["reassess_generation_id"])
                generation_payload["reassessed_generation"] = True
                for key in ("revision_of_draft_id", "revision_count", "backlog_work_id", "review_rejected_images"):
                    if key in payload:
                        generation_payload[key] = payload[key]
                generation_payload["revision_instructions"].extend(payload.get("revision_instructions", ()))
            await self.queues.enqueue(_job(
                QueueName.GENERATION, generation_payload, generation_key,
            ))
            await self.queues.save(job.transition(QueueStatus.SUCCEEDED, now=_now()))
            logger.info(
                "web_candidate_accepted job_id=%s work_id=%d rag_score=%.4f verified_claims=%d",
                job.job_id, menu_work_id, best_score, len(supported_claims),
            )
        except Exception as error:
            failed = _failure(job, "web_candidate_error", error)
            await self.queues.save(failed)
            logger.warning(
                "web_candidate_failed job_id=%s status=%s error=%s",
                job.job_id, failed.status.value, _failure_log_detail(failed),
            )
        return True

    async def _resolve_article(self, page: WebCandidatePage, identity: WorkIdentity) -> WorkResolution:
        catalog = self.edition_catalog
        if catalog is not None:
            ann = ann_interview_subject(page.title, page.final_url, page.body)
            subject = ann[0] if ann else wiki_subject(page.title, page.final_url, page.body, catalog=catalog)
            if not subject:
                subject = translated_interview_subject(page.title, page.final_url, page.body)
            if subject and catalog.resolve_sync(identity).status is WorkLinkStatus.UNRESOLVED:
                exact = catalog.resolve_sync(WorkIdentity((subject,), {}, source_url=page.final_url))
                if exact.status is WorkLinkStatus.AMBIGUOUS:
                    return exact
                if exact.status is WorkLinkStatus.MATCHED:
                    if not ann:
                        return exact
                    lookup = getattr(self.page_cache, "linked_ann_work_ids", None)
                    linked = await lookup(*ann) if callable(lookup) else ()
                    if linked == exact.menu_work_ids:
                        return exact
                    if linked:
                        return WorkResolution(WorkLinkStatus.AMBIGUOUS, candidate_menu_work_ids=tuple(sorted(
                            set(linked) | set(exact.menu_work_ids)
                        )), matched_on="conflicting_article_subject")
        return await self.work_catalog.resolve(identity)

    async def _article_work_matches(self, page: WebCandidatePage, work_id: int) -> bool:
        """Use the fetched article itself to recover an otherwise unresolved subject."""
        catalog = self.edition_catalog
        if catalog is None:
            return False
        host = urlsplit(page.final_url).hostname or ""
        if host in {"animenewsnetwork.com", "www.animenewsnetwork.com"}:
            return await self._linked_edition_matches(page, work_id)
        title = page.title.strip()
        body = page.body.replace("\r\n", "\n")
        fandom_episode_subject = None
        if host.endswith(".wikipedia.org"):
            title = title.removesuffix(" - Wikipedia")
            # The mirror can include a donation banner before the article starts.
            start = re.search(r"(?m)^From Wikipedia, the free encyclopedia[ \t]*$", body[:30_000])
            if start:
                body = body[start.end():]
        elif host.endswith(".fandom.com") and title.endswith(" | Fandom"):
            episode_list = re.fullmatch(r"List of Episodes \| (.+?) Wiki \| Fandom", title, re.IGNORECASE)
            title = title.split(" | ", 1)[0]
            if episode_list:
                start = re.search(r"(?im)^# List of Episodes[ \t]*$", body[:30_000])
                if not start:
                    return False
                fandom_episode_subject = episode_list[1]
                body = body[start.end():]
        topic = re.fullmatch(
            r"(?:Music of (.+)|List of (.+) (?:episodes|characters))", title, re.IGNORECASE,
        )
        if not topic and not fandom_episode_subject:
            return False
        subject = (fandom_episode_subject or topic[1] or topic[2]).strip()
        exact = catalog.resolve_sync(WorkIdentity((subject,), {}, source_url=page.final_url))
        if exact.menu_work_ids != (work_id,):
            return False
        named_episode_list = title.casefold() == f"list of {subject} episodes".casefold()
        if named_episode_list and host.endswith(".fandom.com"):
            start = re.search(rf"(?im)^# {re.escape(title)}[ \t]*$", body[:30_000])
            if not start:
                return False
            body = body[start.end():]
        # An anime reference in navigation, a table, or a later recommendation is
        # insufficient. The lead must explicitly identify this exact anime series.
        for block in re.split(r"\n\s*\n", body[:6000]):
            block = block.strip()
            if block.startswith("##"):
                break
            if not block or block.startswith(("#", "|", "!", "[![", "-", "* ", ">")):
                continue
            if named_episode_list and not _ARTICLE_LINK.sub("", block).strip(" \t*_"):
                continue
            plain = _ARTICLE_LINK.sub(r"\1", block).replace("*", "").replace("_", "")
            if not re.search(r"[.!?](?:\s|$)", plain) or len(plain.split()) < 7:
                continue
            name = re.escape(subject)
            if (named_episode_list and host.endswith((".wikipedia.org", ".fandom.com"))
                    and _has_linked_anime_lead(block, plain, subject, page.final_url)):
                return True
            # These lists also open with "X anime television series is based on..."
            # or "X is a CloverWorks anime adaptation of ...".
            if re.match(
                rf"^(?:The )?{name}\s+(?:anime (?:television )?series\s+(?:is|was)\b"
                rf"|(?:is|was)\s+(?:an? |the )?(?:Japanese\s+)?anime (?:television )?series\b"
                rf"|(?:is|was)\s+an?\s+(?:(?-i:[A-Z][\w.-]*)\s+){{0,3}}anime adaptation of\b)",
                plain, re.IGNORECASE,
            ):
                return True
            if fandom_episode_subject:
                return False
            return bool(re.search(
                rf"\banime (?:television )?series\s+[“\"]?{name}[”\"]?(?=[.;,](?:\s|$)|$)",
                plain, re.IGNORECASE,
            ))
        return False

    async def _linked_edition_matches(self, page: WebCandidatePage, work_id: int) -> bool:
        """A first-party article can explicitly name and link a cataloged special or season."""
        catalog = self.edition_catalog
        lookup = getattr(self.page_cache, "linked_ann_work_ids", None)
        if catalog is None or not callable(lookup) or urlsplit(page.final_url).hostname not in {
            "animenewsnetwork.com", "www.animenewsnetwork.com",
        }:
            return False
        base = {_edition_label_key(name) for name in catalog.search_titles_for_work_id(work_id)}
        edition_titles = tuple(name for row in catalog.entries_for_work_id(work_id) for name in row["titles"])
        heading = page.title.split(" - Anime News Network", 1)[0]
        links = re.findall(
            r"\[([^\]\n]+)\]\((https://(?:www\.)?animenewsnetwork\.com/encyclopedia/anime\.php\?id=\d+)\)",
            _candidate_assessment_body(page)[:4500], re.IGNORECASE,
        )
        confirmed_edition = False
        for label, url in dict.fromkeys(links):
            occurrences = tuple(re.finditer(r"(?<!\w)" + re.escape(label) + r"(?!\w)", heading, re.IGNORECASE))
            if not occurrences:
                continue
            key = _edition_label_key(label)
            aliases = tuple(name for name in edition_titles if _edition_label_key(name) == key)
            if not aliases and key not in base:
                return False
            # The exact resolver unions all IDs found for these spellings, so a
            # conflicting literal title cannot be overridden by the searched ID.
            exact = catalog.resolve_sync(WorkIdentity(tuple(dict.fromkeys((label, *aliases))), {}))
            if exact.menu_work_ids != (work_id,):
                return False
            if any(_names_longer_edition(heading[match.end():], key, edition_titles) for match in occurrences):
                return False
            if aliases and key not in base:
                if await lookup(label, url) != (work_id,):
                    return False
                confirmed_edition = True
        return confirmed_edition

    async def _read_candidate(self, hit: WebCandidateHit, job: QueueItem) -> WebCandidatePage | None:
        if self.page_cache is None:
            return await self.adapter.read_web_candidate(hit)
        claim = await self.page_cache.claim_web_candidate_page(hit.url, now=_now())
        state = str(claim.get("status", ""))
        if state == "site_cooldown":
            await self.queues.save(job.transition(
                QueueStatus.BLOCKED, now=_now(), error="candidate_site_read_cooldown",
            ))
            return None
        if state == "unsupported":
            await self.queues.save(job.transition(
                QueueStatus.BLOCKED, now=_now(), error="candidate_page_unsupported",
            ))
            return None
        if state == "cached":
            payload = claim.get("page")
            if not isinstance(payload, Mapping):
                raise ValueError("Cached candidate page payload is malformed")
            return _candidate_page_from_cache(hit, payload)
        if state in WEB_PAGE_WAIT_REASONS:
            retry_value = claim.get("retry_at") or claim.get("lease_expires_at")
            try:
                retry_at = datetime.fromisoformat(str(retry_value)) if retry_value else _now() + timedelta(seconds=30)
            except ValueError:
                retry_at = _now() + timedelta(seconds=30)
            if retry_at.tzinfo is None or retry_at.utcoffset() is None:
                retry_at = _now() + timedelta(seconds=30)
            if retry_at <= _now():
                retry_at = _now() + timedelta(seconds=5)
            await self.queues.save(job.transition(
                QueueStatus.RETRY_WAIT, now=retry_at, error=WEB_PAGE_WAIT_REASONS[state],
            ))
            return None
        if state != "acquired":
            raise RuntimeError("Candidate page cache returned an unknown claim state")
        claim_id = str(claim.get("claim_id", ""))
        try:
            page = await self.adapter.read_web_candidate(hit)
            payload = _candidate_page_to_cache(page)
            await self.page_cache.complete_web_candidate_page(
                claim_id, source_url=hit.url, final_url=page.final_url, page=payload,
                fetched_at=page.fetched_at,
            )
            # Return the same bounded body that all later consumers will read.
            return _candidate_page_from_cache(hit, payload)
        except Exception as error:
            if isinstance(error, PageReadProvenanceError):
                error_code = error.error_code
            elif getattr(error, "unsupported_site", False):
                error_code = "firecrawl_site_unsupported"
            elif getattr(error, "unsupported_target", False):
                error_code = "unsupported_target"
            else:
                error_code = type(error).__name__
            await self.page_cache.release_web_candidate_page(claim_id, error_code=error_code)
            raise


def _edition_label_key(label: str) -> str:
    # Distributors vary the article in "The Final Season". Keep every season,
    # part, medium, and subtitle token when comparing the actual edition.
    title = unicodedata.normalize("NFKC", label).casefold()
    return re.sub(r"\bthe\s+(?=final season\b)", "", " ".join(title.split()))


def _names_longer_edition(heading_tail: str, label_key: str, edition_titles: Sequence[str]) -> bool:
    tail = _edition_label_key(heading_tail).lstrip(" :–—-")
    if re.match(r"(?:part|season|cour)\s+\w+", tail):
        return True
    for name in edition_titles:
        edition = _edition_label_key(name)
        suffix = edition.removeprefix(label_key)
        if suffix == edition or not suffix.startswith((" ", ":", "-", "–", "—")):
            continue
        # A collective subtitle also identifies a distinct edition when its
        # catalog entries are numbered (e.g. THE FINAL CHAPTERS Special 1/2).
        suffix = re.sub(r"\s+(?:special|part|cour)\s+\d+$", "", suffix.strip(" :–—-"))
        if suffix and re.match(re.escape(suffix) + r"(?!\w)", tail):
            return True
    return False


def _candidate_page_to_cache(page: WebCandidatePage) -> dict[str, object]:
    return {
        "requested_url": page.hit.url,
        "title": page.title[:500], "final_url": page.final_url, "body": page.body[:80_000],
        "language": page.language,
        "published_at": page.published_at.isoformat() if page.published_at else None,
        "fetched_at": page.fetched_at.isoformat(),
    }


def _candidate_page_from_cache(hit: WebCandidateHit, payload: Mapping[str, object]) -> WebCandidatePage:
    title = payload.get("title")
    final_url = payload.get("final_url")
    body = payload.get("body")
    fetched_at = payload.get("fetched_at")
    published_at = payload.get("published_at")
    if not all(isinstance(value, str) for value in (title, final_url, body, fetched_at)):
        raise ValueError("Cached candidate page is missing required fields")
    if urlsplit(final_url).hostname != hit.host:
        original = payload.get("requested_url", final_url)
        if not isinstance(original, str) or canonical_web_candidate_url(original) != canonical_web_candidate_url(hit.url):
            raise ValueError("Cached candidate page is not the discovered article")
        hit = replace(hit, url=original)
    return WebCandidatePage(
        hit=hit, title=title, final_url=final_url, body=body,
        language=str(payload["language"]) if payload.get("language") is not None else None,
        published_at=datetime.fromisoformat(str(published_at)) if published_at else None,
        fetched_at=datetime.fromisoformat(fetched_at),
    )


def _candidate_quote_text(text: str) -> str:
    # Compare the visible wording. A link destination/title is not source evidence.
    plain = _ARTICLE_LINK.sub(r"\1", text)
    # Some rendered song titles include padding inside the quotation marks around
    # a bold label. Do not alter punctuation or join words on either side.
    plain = re.sub(r'"[ \t]*(\*\*[^"\n*]+\*\*)[ \t]*"', r'"\1"', plain)
    plain = re.sub(r'“[ \t]*(\*\*[^“”\n*]+\*\*)[ \t]*”', r'“\1”', plain)
    plain = plain.replace("**", "")
    plain = re.sub(r"(?<!\w)([_*])(?=\S)([^*_\n]+?)(?<=\S)\1(?!\w)", r"\2", plain)
    return " ".join(plain.split())


def _firsthand_interview_publisher(
    url: str, registry: EvergreenSourceRegistry, *, page: WebCandidatePage | None = None,
) -> bool:
    """Which publishers may substantiate their interviewee's own words on the final URL."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in {None, 443}:
        return False
    path = unquote(parsed.path).casefold()
    if ".." in path.split("/") or "\\" in path:
        return False
    # Original editorial interview sections are independent of approved RAG reference feeds.
    if (path.startswith("/feature/") and page is not None and page.final_url == url
            and ann_interview_subject(page.title, url, page.body)):
        return True
    if parsed.hostname in {"animenewsnetwork.com", "www.animenewsnetwork.com"} and path.startswith(
        ("/interview/", "/newtype/")
    ):
        return True
    if parsed.hostname == "yattatachi.com" and re.fullmatch(r"/[a-z0-9-]*interview[a-z0-9-]*/?", path):
        return True
    for source in registry.approved_sources:
        if source.source_grade not in {"primary", "firsthand_interview_statement"}:
            continue
        try:
            require_source_url(source, url)
        except PermissionError:
            continue
        return True
    return False


_PLAYER_AND_FORM_LABEL = re.compile(
    r"close|valnet identity|visit|now playing|watch|next|video player is loading\.|play video|"
    r"playskip backwardskip forward|unmute|(?:current time|duration|remaining time)\s*[\d:.-]+|"
    r"loaded:\s*\d+%|stream type\s+live|seek to live, currently behind livelive|[\d.]+x|"
    r"playback rate|chapters|descriptions|captions|(?:captions|descriptions) off, selected|"
    r"audio track|picture-in-picturefullscreen|this is a modal window\.|advertisement|skip ad|"
    r"we look forward to hearing from you!|please provide a title and content with your submission\. "
    r"a link and image are optional\.|submit a thread|topic|general|title|content|"
    r"it is not permitted for content to contain links, inappropriate language, or spam\.|"
    r"(?:link|image) \(optional\)|upload imageremove image|cancelsubmit|\d+",
    re.IGNORECASE,
)


def _only_player_or_form(body: str, title: str) -> bool:
    # Some publishers return a video player or thread form in place of their article.
    # One unrecognized line (even a short fact or a row of credits) keeps the page.
    form = re.search(r"(?im)^submit a thread of your own on ([^\n]{1,100}?) under \{\{listingPage\}\}\.\s*$", body)
    if not form and not re.search(r"(?im)^video player is loading\.\s*$", body):
        return False
    labels = {title.strip().casefold()}
    if form:
        labels.update((form[0].strip().casefold(), form[1].strip().casefold()))
    for line in body.splitlines():
        label = _candidate_quote_text(line).replace("Â", " ").strip(" \t#*-/✕")
        if label and label.casefold() not in labels and not _PLAYER_AND_FORM_LABEL.fullmatch(label):
            return False
    return True


def _candidate_assessment_body(page: WebCandidatePage, *, song: ThemeSongArticle | None = None) -> str:
    """Select the page's own material for comparison with trusted references."""
    if song:
        return song.body
    if is_youtube_video(page.final_url):
        return youtube_video_body(page.title, page.body)
    body = page.body.replace("\r\n", "\n").replace("\r", "\n")
    if re.fullmatch(r"(?:\s*Close\s*)+", body, re.IGNORECASE):
        return ""
    article_title = page.title.split("|", 1)[0].strip()
    title_key = _title_match_key(article_title)
    lines = body.splitlines()
    title_line = None
    for index, line in enumerate(lines):
        heading = re.match(r"^#{1,2}\s+(.+?)\s*$", line.strip())
        if heading and title_key and _title_match_key(heading.group(1)) == title_key:
            title_line = index
            break

    start = title_line if title_line is not None else 0
    contents = [
        index for index in range(start + 1, len(lines))
        if re.match(r"^##\s+Contents\s*$", lines[index].strip(), re.IGNORECASE)
    ]
    if contents:
        contents_index = contents[-1]
        section = next((
            index for index in range(contents_index + 1, len(lines))
            if re.match(r"^#{1,3}\s+\S", lines[index].strip())
            and not re.match(r"^##\s+Contents\s*$", lines[index].strip(), re.IGNORECASE)
        ), None)
        if section is not None:
            start = section
        elif title_line is not None:
            start = title_line + 1

    cleaned: list[str] = []
    for line in lines[start:]:
        stripped = line.strip()
        if not stripped:
            if cleaned and cleaned[-1] != "":
                cleaned.append("")
            continue
        line = re.sub(r"\\?\s*\[\s*Sign in to edit\].*$", "", line, flags=re.IGNORECASE).rstrip()
        line = re.sub(r"\\\[\s*$", "", line).rstrip()
        normalized = re.sub(r"[^a-z]+", " ", line.casefold()).strip()
        if normalized in {
            "sign in to edit", "history", "navigation", "more", "advertisement",
            "fandom homepage", "sign in", "register", "edit source", "view source",
        }:
            continue
        if re.fullmatch(r"\[\d+\].*article discussions.*", line.strip(), re.IGNORECASE):
            continue
        cleaned.append(line)
    text = "\n".join(cleaned).strip()
    return "" if _only_player_or_form(text, page.title) else text[:80_000]


def _candidate_assessment_diagnostic(
    reason: str, *, supported: int, insufficient: int, contradicted: int,
    best_score: float, chunks: Sequence[object],
) -> str:
    document_ids = sorted({str(getattr(chunk, "evidence_id", "")) for chunk in chunks})
    return (
        f"{reason}:{supported};unsupported={insufficient};contradicted={contradicted};"
        f"best={best_score:.4f};chunks={len(chunks)};docs={','.join(document_ids[:4])}"
    )[:500]


def _candidate_assessment_trace(
    raw_claims: Sequence[object], references: Mapping[str, object],
    evidence_documents: Mapping[str, object],
) -> dict[str, object]:
    claims: list[dict[str, object]] = []
    counts = {"supported": 0, "insufficient": 0, "contradicted": 0, "invalid": 0}
    for item in raw_claims[:8]:
        if not isinstance(item, dict):
            counts["invalid"] += 1
            continue
        status = item.get("status")
        if status not in {"supported", "attributed_quote", "insufficient", "contradicted"}:
            counts["invalid"] += 1
            continue
        counts[str(status)] = counts.get(str(status), 0) + 1
        refs = item.get("evidence_refs")
        evidence: list[dict[str, str]] = []
        if isinstance(refs, list):
            for ref in refs[:4]:
                chunk = references.get(ref) if isinstance(ref, str) else None
                if chunk is None:
                    continue
                evidence_id = str(getattr(chunk, "evidence_id", ""))
                document = evidence_documents.get(evidence_id)
                evidence.append({
                    "ref": str(ref),
                    "chunk_id": str(getattr(chunk, "chunk_id", "")),
                    "document_id": evidence_id,
                    "source_id": str(getattr(chunk, "source_id", "")),
                    "source_url": str(getattr(chunk, "source_url", "")),
                    "document_title": str(getattr(document, "title", ""))[:180],
                })
        claims.append({
            "claim": str(item.get("claim", ""))[:280],
            "status": str(status),
            "evidence": evidence,
            **({"scope_reason": item["scope_reason"]} if "scope_reason" in item else {}),
        })
    return {"counts": counts, "claims": claims}


def _candidate_rag_query(
    page: WebCandidatePage, hit: WebCandidateHit, credits: tuple[ArticleCredit, ...] = (),
    *, body: str | None = None, song: ThemeSongArticle | None = None,
) -> str:
    if song:
        return " ".join(song.body.split())[:1200]
    if credits and credits[0].cast:
        return " ".join((page.title.partition(" - Characters & Staff")[0].strip(),
                         *(credit.context for credit in credits)))[:1200]
    body = _candidate_assessment_body(page) if body is None else body
    if is_youtube_video(page.final_url):
        return " ".join((page.title, *(credit.context for credit in credits), " ".join(body.split())))[:1200]
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", body)
    body = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", body)
    body = re.sub(r"https?://\S+", " ", body)
    body = re.sub(r"<[^>]+>", " ", body)
    interview = interview_subject(page.title, body, page.final_url)
    answers = interview_search_passages(body, interview) if interview else ""
    sections = re.split(r"(?m)(?=^#{1,3}\s+)", body)
    section_samples: list[str] = []
    for section in sections:
        lines = [line.strip() for line in section.splitlines() if line.strip()]
        if not lines:
            continue
        heading = re.sub(r"[`*_>#\[\]() ]", " ", lines[0]).strip()
        detail = next((
            re.sub(r"[`*_>#|\[\]() ]", " ", line).strip()
            for line in lines[1:]
            if len(re.sub(r"[^\w]", "", line)) >= 12 and "---" not in line
        ), "")
        sample = " ".join(value for value in (heading, detail[:110]) if value)
        if sample:
            section_samples.append(sample)
    if len(section_samples) > 8:
        last = len(section_samples) - 1
        section_samples = [section_samples[round(index * last / 7)] for index in range(8)]
    article_title = page.title.split("|", 1)[0].strip()
    parts = [article_title, answers, *(credit.context for credit in credits), hit.title, hit.snippet, *section_samples]
    return " ".join(value.strip() for value in parts if value and value.strip())[:1_200]


def _candidate_mentions_work(hit: WebCandidateHit, titles: Sequence[str], *, tv_titles: Sequence[str] = ()) -> bool:
    """Skip obvious off-topic search results before paying to read their pages."""
    haystack = _title_match_key(f"{hit.title} {hit.snippet}")
    if not haystack:
        return False
    for title in titles:
        needle = _title_match_key(title)
        # Very short Latin abbreviations create accidental matches; permit short
        # titles only for CJK names that have at least two visible characters.
        if len(needle) < 3:
            if len(needle) < 2 or not any("CJK" in unicodedata.name(char, "") for char in title):
                continue
        if needle in haystack:
            return True
    # TV entry labels broaden only the cheap relevance check. Match the full
    # printed name within one field, with word boundaries on both sides.
    if tv_titles:
        fields = tuple(normalize_title(value) for value in (hit.title, hit.snippet))
        for title in tv_titles:
            key = _title_match_key(title)
            if len(key) < 3 and not (len(key) == 2 and any("CJK" in unicodedata.name(c, "") for c in title)):
                continue
            printed = normalize_title(title)
            if any(re.search(r"(?<!\w)" + re.escape(printed) + r"(?!\w)", field) for field in fields):
                return True
    return False


def _candidate_pre_read_rejection_reason(
    hit: WebCandidateHit, content_type: RagContentType,
) -> str | None:
    """Reject obvious navigation or non-editorial index pages before page scraping."""
    parsed = urlsplit(hit.url)
    path_parts = tuple(part.casefold() for part in parsed.path.split("/") if part)
    if hit.host in {"google.com", "www.google.com"} and path_parts in {("goto",), ("url",)}:
        return "search_redirect_not_article"
    navigation_paths = {
        "search", "search-results", "results", "login", "signin", "sign-in",
        "signup", "sign-up", "register", "account", "profile", "category",
        "categories", "tag", "tags", "author", "authors", "archive", "archives",
        "feed", "feeds", "rss", "sitemap",
    }
    # Check only the route root: article URLs may legitimately contain a
    # later /category/ or /author/ segment in their canonical path.
    if path_parts and path_parts[0] in navigation_paths:
        return "navigation_or_search_page"
    if not path_parts and parsed.query:
        return "site_root_query_page"
    if parsed.path.casefold().endswith(("/feed", "/feed/", ".xml", ".rss")):
        return "feed_or_machine_document"
    host = hit.host
    if host == "pinterest.com" or host.endswith(".pinterest.com"):
        if path_parts[:1] == ("ideas",):
            return "image_ideas_index"
        if len(path_parts) == 2 and path_parts[0] == "pin" and re.search(r"(?:^|--)\d+$", path_parts[1]):
            return "image_pin"
    if (
        (host == "fandom.com" or host.endswith(".fandom.com"))
        and len(path_parts) >= 2
        and path_parts[-2] == "wiki"
        and unquote(path_parts[-1]).casefold().startswith("category:")
    ):
        return "wiki_category_index"

    # A general Spotify playlist is a track index, not a music announcement or
    # editorial article. Keep it available to curation plans, where playlists
    # can be the subject, but do not scrape it as a music-news candidate.
    if (
        content_type is RagContentType.MUSIC
        and parsed.hostname
        and parsed.hostname.casefold().rstrip(".") in {"open.spotify.com", "spotify.com"}
        and len(path_parts) >= 2
        and path_parts[0] == "playlist"
    ):
        return "music_playlist_index"

    title_key = _title_match_key(hit.title)
    if title_key in {
        "login", "signin", "sign in", "create account", "page not found", "search",
        "search results", "category", "tag", "archive", "404 not found",
    }:
        return "non_content_result_title"
    return None


def _title_match_key(value: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFKC", value).casefold()
        if char.isalnum()
    )

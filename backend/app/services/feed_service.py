import asyncio
import base64
import binascii
from datetime import datetime, timedelta, timezone
import logging
import struct

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import ApiError
from app.models import SearchLog
from app.repositories import catalog_repository as catalog_repo
from app.repositories import content_repository as content_repo
from app.repositories import carousel_repository as carousel_repo
from app.repositories import onboarding_catalog_repository as work_search_repo
from app.repositories import recommendation_repository as recommendation_repo
from app.schemas.feed import (
    ContentDetail,
    ContentSlideResponse,
    ContentSourceResponse,
    DetailReaction,
    FeedCard,
    FeedResponse,
    FeedSearchResponse,
    FeedSection,
    MyReaction,
    ShareInfo,
    WorkSuggestion,
    WorkSuggestionsResponse,
)
from app.services.cursor import decode_cursor, encode_cursor
from app.services.feed_ranking import FeedSlot, mix_groups, order_feed
from app.services import rag_presentation
from app.services.rag_presentation import clean_reader_copy, clean_slide_lines

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
# 한 방문의 홈 피드 카드 수: 추천 순위 300위까지, 추천이 없을 때 비상 목록도 300장까지. 모델 하루 추천 수
# (model/scripts/daily_recommend.py TOP_N) 와 같은 값. 추천 뒤에 최신순 글을 더 잇지 않음 (11/25 결정)
FEED_CARDS = 300
# 끝까지 본 글 (카드 마지막 장 · 본문 80% 이상)은 본 날 포함 이 날 수 동안 피드에서 뺌 (모델 service.REREAD_DAYS 와 같은 값)
REREAD_DAYS = 14
# cursor 가 담을 수 있는 남은 글 수. 새 스냅샷은 FEED_CARDS 까지지만, 11/25 전에 만든 cursor (추천 100 + 최신순 500)
# 도 풀리게 600 그대로 둠 (cursor 엔 기한이 없음). IDs are packed once, separately from the JSON header,
# so even BIGINT IDs stay below a 7 KB query value.
MAX_SNAPSHOT_ITEMS = 600
MAX_FEED_CURSOR_LENGTH = 7000
MAX_CURSOR_HEADER_LENGTH = 512
MAX_CONTENT_ID = 2**63 - 1
# A new account opens Home about a second after onboarding, while the recommender
# (deploy/checking/recommend.sh) looks for new accounts every second. Waiting up
# to about 3 s for that first round keeps even the first visit in ranked order.
NEW_ACCOUNT_WINDOW = timedelta(minutes=1)
FIRST_ROUND_POLLS = 12
FIRST_ROUND_POLL_SECONDS = 0.25
# Home work search: matched works and cards per query, and works suggested while typing.
SEARCH_WORKS = 10
SEARCH_CARDS = 50
SUGGEST_WORKS = 3


def preference_value(value: str | None) -> str | None:
    return {"O": "positive", "X": "negative"}.get(value)


def content_notices(content) -> list[dict[str, str]]:
    notices = []
    if content.judgment_status == "needs_review":
        notices.append({"code": "REVIEW_REQUIRED", "message": "검토 필요"})
    basis = content.ai_judgment_basis if isinstance(content.ai_judgment_basis, dict) else {}
    if basis.get("preview") is True:
        notices.append({"code": "DEV_PREVIEW", "message": "개발용 미리보기"})
    if carousel_repo.is_carousel(content):
        notices.append({"code": "AI_GENERATED", "message": "AI가 생성한 콘텐츠입니다."})
    return notices


def slide_image_url(content_id: int, topic_id: int, page: int) -> str:
    return f"/api/v1/contents/{content_id}/slides/{page}/image?topicId={topic_id}"


def _is_agent_copy(content) -> bool:
    return content.production_type == "ai" and getattr(content, "source_draft_id", None) is not None


async def _slides(db: AsyncSession, content) -> list[ContentSlideResponse]:
    if not carousel_repo.is_carousel(content):
        return []
    rag = rag_presentation.is_rag_copy(content)
    agent = _is_agent_copy(content)
    slides = []
    for row in await carousel_repo.list_slides(db, content.content_id):
        opening = agent and row.page == 1
        titles = clean_slide_lines(row.title_lines, rag=rag, opening=opening)
        if not titles and agent:
            # An older card may contain just a greeting or a citation; the app requires a title line.
            titles = [clean_reader_copy(content.title, rag=rag, opening=True) or "카드뉴스"]
        slides.append(ContentSlideResponse(
            image_url=slide_image_url(content.content_id, content.topic_id, row.page),
            page=row.page, role=row.role,
            eyebrow=clean_reader_copy(row.eyebrow, rag=rag, opening=opening),
            title_lines=titles,
            body_sentences=clean_slide_lines(row.body_sentences, rag=rag, opening=opening),
            layout=row.layout_json, width=row.image_width, height=row.image_height,
        ))
    return slides


async def require_active_tap(db: AsyncSession, user_id: int, topic_id: int):
    topic = await catalog_repo.get_active_topic(db, topic_id)
    tap = await catalog_repo.get_tap(db, user_id, topic_id)
    if topic is None or tap is None:
        raise ApiError(404, "TOPIC_NOT_FOUND", "활성 Topic을 찾을 수 없습니다.")
    return tap


async def _source_or_none(db: AsyncSession, content_id: int):
    result = await content_repo.get_primary_source(db, content_id)
    if result is None:
        return None
    source, site = result
    name = site.media_name if site else (source.source_title or "출처 미상")
    return source.source_url, name


async def _state(db: AsyncSession, user_id: int, tap_id: int, content_id: int):
    reaction = await content_repo.get_reaction(db, user_id, tap_id, content_id)
    saved = await content_repo.get_saved_item(db, user_id, tap_id, content_id)
    if saved is not None and saved.status == "deleted":
        saved = None
    return reaction, saved


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _kst_day_start(moment: datetime) -> datetime:
    """Start of the service day (Asia/Seoul, no daylight saving) as a UTC time."""
    local = moment.astimezone(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc)


def _reason_text(reason) -> str | None:
    text = reason.get("text") if isinstance(reason, dict) else None
    return text if isinstance(text, str) and text.strip() else None


def _cursor_version(cursor: str):
    try:
        return decode_cursor(cursor.partition(".")[0], expected={}).get("v")
    except ApiError:
        return None


async def _card(
    db: AsyncSession,
    content,
    *,
    topic_id: int,
    tap_id: int,
    user_id: int,
    recommendation_id: int | None = None,
    reason: str | None = None,
) -> FeedCard | None:
    source = await _source_or_none(db, content.content_id)
    if source is None:
        return None
    reaction, saved = await _state(db, user_id, tap_id, content.content_id)
    rag = rag_presentation.is_rag_copy(content)
    agent = _is_agent_copy(content)
    return FeedCard(
        id=content.content_id,
        topic_id=topic_id,
        recommendation_id=recommendation_id,
        title=clean_reader_copy(content.title, rag=rag, opening=agent),
        production_type=content.production_type,
        summary=clean_reader_copy(content.summary, rag=rag, opening=agent) if content.summary else content.summary,
        image_url=content.image_url,
        slides=await _slides(db, content),
        source_name=source[1],
        source_url=source[0],
        published_at=content.published_at,
        saved=saved is not None,
        saved_item_id=saved.saved_item_id if saved else None,
        recommendation_reason=reason,
        subtopic_names=await content_repo.list_content_subtopic_names(db, content.content_id),
        is_promotional=content.is_sponsored,
        notices=content_notices(content),
        my_reaction=MyReaction(
            liked=bool(reaction and reaction.is_liked),
            preference=preference_value(reaction.ox_feedback) if reaction else None,
        ),
    )


def _feed_response(
    topic_id: int,
    cards: list[FeedCard],
    next_cursor: str | None,
    *,
    cursor: str | None,
    subtopic_id: int | None = None,
    selected_subtopic=None,
) -> FeedResponse:
    sections = []
    if cards:
        sections = [
            FeedSection(
                id=f"subtopic:{subtopic_id}" if selected_subtopic else "recommended",
                type="subtopic" if selected_subtopic else "recommended",
                title=selected_subtopic.subtopic_name if selected_subtopic else "추천 콘텐츠",
                subtopic_id=subtopic_id,
                contents=cards,
            )
        ]
    empty_reason = None
    if not cards and cursor is None:
        empty_reason = "NO_CONTENT_IN_SUBTOPIC" if subtopic_id else "NO_CONTENT_IN_TOPIC"
    return FeedResponse(
        selected_topic_id=topic_id,
        sections=sections,
        next_cursor=next_cursor,
        empty_reason=empty_reason,
    )


def _snapshot_cursor(context: dict, remaining_ids: list[int]) -> str:
    """The cursor carries positions only, never content or authorization data."""
    packed = struct.pack(f">{len(remaining_ids)}Q", *remaining_ids)
    ids = base64.urlsafe_b64encode(packed).rstrip(b"=").decode("ascii")
    return encode_cursor(context) + "." + ids


def _decode_snapshot_cursor(cursor: str, context: dict) -> tuple[dict, list[int]]:
    try:
        header, encoded_ids = cursor.split(".")
        if len(header) > MAX_CURSOR_HEADER_LENGTH or not encoded_ids or len(encoded_ids) > MAX_SNAPSHOT_ITEMS * 8 * 4 // 3:
            raise ValueError("bad cursor size")
        payload = decode_cursor(header, expected=context)
        as_of = datetime.fromisoformat(payload["asOf"])
        round_id = payload["roundId"]           # null = 비상 목록 (추천 없음)
        if as_of.tzinfo is None or (
                round_id is not None and (type(round_id) is not int or not 0 < round_id <= MAX_CONTENT_ID)):
            raise ValueError("bad snapshot context")
        packed = base64.b64decode(encoded_ids + "=" * (-len(encoded_ids) % 4), altchars=b"-_", validate=True)
        if not packed or len(packed) % 8 or len(packed) > MAX_SNAPSHOT_ITEMS * 8:
            raise ValueError("bad packed IDs")
        ids = [value for (value,) in struct.iter_unpack(">Q", packed)]
        if len(ids) != len(set(ids)) or any(not 0 < value <= MAX_CONTENT_ID for value in ids):
            raise ValueError("bad content IDs")
        return {**context, "roundId": round_id, "asOf": as_of.isoformat()}, ids
    except (KeyError, TypeError, ValueError, binascii.Error, struct.error) as exc:
        raise ApiError(422, "INVALID_CURSOR", "유효하지 않은 cursor입니다. 피드를 새로 불러와 주세요.") from exc


def _recent(moment: datetime | None, as_of: datetime) -> bool:
    if moment is None:
        return False
    if moment.tzinfo is None:               # SQLite fixtures lose timezone metadata
        moment = moment.replace(tzinfo=timezone.utc)
    return as_of - moment <= NEW_ACCOUNT_WINDOW


async def _first_round(db: AsyncSession, user_id: int, tap_id: int, as_of: datetime, service_dates: list):
    """A new account's first round, or the first after a My Page taste edit (which drops
    the recent rounds), waited for up to about 3 s; None 이면 그 방문은 비상 목록."""
    if not _recent(await recommendation_repo.onboarding_completed_at(db, user_id), as_of) and not _recent(
            await recommendation_repo.taste_edited_at(db, tap_id), as_of):
        return None
    for _ in range(FIRST_ROUND_POLLS):
        await _sleep(FIRST_ROUND_POLL_SECONDS)
        round_ = await recommendation_repo.latest_round(db, tap_id, service_dates)
        if round_ is not None:
            return round_
    return None


async def _ranked_slots(db: AsyncSession, round_id: int, topic_id: int) -> list[FeedSlot]:
    return [
        FeedSlot(content_id, item_id, _reason_text(reason))
        for content_id, item_id, reason in await recommendation_repo.ranked_items(db, round_id, topic_id, FEED_CARDS)
    ]


async def _visit_order(db: AsyncSession, user_id: int, topic_id: int, tap, as_of: datetime, negative: set[int]):
    """첫 쪽에서 정하는 이 방문의 순서 → (추천 라운드, 추천 줄, 순서).

    오늘 (없으면 어제) 추천 순위 FEED_CARDS 위까지만 쓰고 뒤에 다른 글을 잇지 않는다. 추천이 없거나 (계산기가 멈춘 날,
    가입 직후 첫 계산 전) 보이는 추천 글이 하나도 없으면 비상 목록이라 라운드는 None, 추천 줄은 빈 목록.
    """
    today = as_of.astimezone(KST).date()
    service_dates = [today, today - timedelta(days=1)]
    round_ = await recommendation_repo.latest_round(db, tap.tap_id, service_dates)
    if round_ is None:
        round_ = await _first_round(db, user_id, tap.tap_id, as_of, service_dates)
    fully_read = await recommendation_repo.fully_read_content_ids(
        db, tap.tap_id, _kst_day_start(as_of) - timedelta(days=REREAD_DAYS - 1), as_of,
    )
    rules = {
        "fully_read": fully_read, "negative": negative,
        "shown_today": await recommendation_repo.shown_content_ids(db, tap.tap_id, _kst_day_start(as_of), as_of),
    }
    if round_ is not None:
        ranked = await _ranked_slots(db, round_.recommendation_round_id, topic_id)
        ordered = order_feed(ranked, [], **rules, main_work=await recommendation_repo.main_works(
            db, [slot.content_id for slot in ranked]))
        if ordered:
            return round_, ranked, ordered
    # 비상 목록: 최신 글을 Q3 묶음이 돌아가며 나오게 섞어 FEED_CARDS 장. 숨김 · 뒤로 보내기는 추천 피드와 같음
    candidates = await recommendation_repo.latest_typed_contents(
        db, topic_id, as_of, FEED_CARDS, exclude=fully_read | negative)
    mixed = mix_groups(candidates, FEED_CARDS)
    return None, [], order_feed([], mixed, **rules, main_work=await recommendation_repo.main_works(db, mixed))


async def _snapshot_feed(
    db: AsyncSession, user_id: int, topic_id: int, tap, *, cursor: str | None, limit: int
) -> FeedResponse:
    """Freeze the visit's order; always recheck current visibility and dislikes.

    첫 쪽에서 _visit_order 로 정한 순서 (추천 또는 비상 목록) 를 cursor 에 담는다. cursor 의 roundId 가 null 이면
    비상 목록. Later pages consume the remaining IDs, so changed reactions or hidden cards
    cannot shift an offset. An old v2 cursor has no recoverable order and must restart.
    """
    context = {"v": 3, "userId": user_id, "topicId": topic_id, "subtopicId": None}
    ranked: list[FeedSlot] = []
    if cursor is None:
        as_of = _now()
        negative = await recommendation_repo.negative_content_ids(db, user_id, tap.tap_id)
        round_, ranked, ordered = await _visit_order(db, user_id, topic_id, tap, as_of, negative)
        context.update(roundId=round_.recommendation_round_id if round_ else None, asOf=as_of.isoformat())
        remaining_ids = [slot.content_id for slot in ordered[:FEED_CARDS]]
    else:
        context, remaining_ids = _decode_snapshot_cursor(cursor, context)
        if context["roundId"] is not None:      # 비상 목록 cursor 는 라운드 확인 · 추천 줄 읽기를 건너뜀
            round_ = await recommendation_repo.get_round(db, context["roundId"], tap.tap_id)
            if round_ is None:
                raise ApiError(422, "INVALID_CURSOR", "유효하지 않은 cursor입니다. 피드를 새로 불러와 주세요.")
            ranked = await _ranked_slots(db, round_.recommendation_round_id, topic_id)
        negative = await recommendation_repo.negative_content_ids(db, user_id, tap.tap_id)
    # All metadata comes from the caller's round, not from the cursor. Public
    # Topic membership is checked again even if a caller rewrites packed IDs.
    ranked_by_id = {slot.content_id: slot for slot in ranked}
    position = 0
    cards: list[FeedCard] = []
    while position < len(remaining_ids) and len(cards) < limit:
        batch = remaining_ids[position:position + limit]
        contents = await recommendation_repo.contents_by_id(db, batch, topic_id)
        for content_id in batch:
            position += 1
            content = contents.get(content_id)
            if content is None or content_id in negative:
                continue
            slot = ranked_by_id.get(content_id, FeedSlot(content_id))
            card = await _card(
                db, content, topic_id=topic_id, tap_id=tap.tap_id, user_id=user_id,
                recommendation_id=slot.recommendation_item_id, reason=slot.reason,
            )
            if card is not None:
                cards.append(card)
            if len(cards) == limit:
                break
    next_cursor = _snapshot_cursor(context, remaining_ids[position:]) if position < len(remaining_ids) else None
    return _feed_response(topic_id, cards, next_cursor, cursor=cursor)


async def suggest_works(db: AsyncSession, user_id: int, topic_id: int, *, q: str, limit: int = SUGGEST_WORKS) -> WorkSuggestionsResponse:
    """Works suggested while typing in Home search: the onboarding Q1 match (name or
    alias contains q, spaces ignored, active works in id order), with or without cards."""
    await require_active_tap(db, user_id, topic_id)
    query = q.strip()
    works = await work_search_repo.search_works(db, topic_id, query=query, after_id=None, limit=limit) if query else []
    return WorkSuggestionsResponse(selected_topic_id=topic_id, query=query,
                                   works=[WorkSuggestion(entity_id=work.entity_id, name=work.name) for work in works])


async def _log_search(db: AsyncSession, row: SearchLog) -> None:
    """Keep the search for later analysis. A search still answers if this fails; what was searched is never logged."""
    try:
        db.add(row)
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        logger.warning("검색 기록을 저장하지 못했습니다.")


async def search_feed(
    db: AsyncSession, user_id: int, topic_id: int, *, q: str, work_id: int | None = None,
) -> FeedSearchResponse:
    """Cards for Home's search results: about works whose name or alias contains q,
    or only about work_id when a suggested work was picked.

    Ordered by today's (else yesterday's) ranking, then newest; "그만볼래요"
    cards stay hidden. Cards carry no recommendation id, and Home logs no
    impression for them: searching shows interest, so it never counts as a skip.
    """
    tap = await require_active_tap(db, user_id, topic_id)
    query = q.strip()
    if work_id is not None:
        works = await work_search_repo.find_active_works(db, topic_id, [work_id])
    else:
        works = await work_search_repo.search_works(db, topic_id, query=query, after_id=None, limit=SEARCH_WORKS) if query else []
    names = {work.entity_id: work.name for work in works}
    found = await recommendation_repo.work_contents(db, topic_id, list(names)) if names else []
    negative = await recommendation_repo.negative_content_ids(db, user_id, tap.tap_id) if found else set()
    rank = {}
    if found:
        today = _now().astimezone(KST).date()
        round_ = await recommendation_repo.latest_round(db, tap.tap_id, [today, today - timedelta(days=1)])
        if round_ is not None:
            ranked = await recommendation_repo.ranked_items(db, round_.recommendation_round_id, topic_id)
            rank = {content_id: position for position, (content_id, _, _) in enumerate(ranked)}
    found = sorted((row for row in found if row[0].content_id not in negative),
                   key=lambda row: rank.get(row[0].content_id, len(rank)))   # stable: unranked stay newest first
    cards = []
    for content, entity_id in found[:SEARCH_CARDS]:
        card = await _card(db, content, topic_id=topic_id, tap_id=tap.tap_id, user_id=user_id,
                           reason=f"‘{names[entity_id]}’ 검색 결과예요")
        if card is not None:
            cards.append(card)
    response = FeedSearchResponse(selected_topic_id=topic_id, query=query, works=[work.name for work in works], contents=cards)
    if query:
        await _log_search(db, SearchLog(
            user_id=user_id, tap_id=tap.tap_id, search_text=query,
            picked_work_id=work_id if work_id in names else None, matched_work_ids=list(names),
            result_count=len(cards), data_source=settings.event_data_source,
        ))
    return response


async def get_feed(
    db: AsyncSession,
    user_id: int,
    topic_id: int,
    *,
    subtopic_id: int | None,
    cursor: str | None,
    limit: int,
) -> FeedResponse:
    if cursor is not None and len(cursor) > MAX_FEED_CURSOR_LENGTH:
        raise ApiError(422, "INVALID_CURSOR", "유효하지 않은 cursor입니다.")
    tap = await require_active_tap(db, user_id, topic_id)
    selected_subtopic = None
    if subtopic_id is not None:
        selected_subtopic = await catalog_repo.get_subtopic(db, subtopic_id)
        if selected_subtopic is None or selected_subtopic.topic_id != topic_id:
            raise ApiError(422, "SUBTOPIC_TOPIC_MISMATCH", "Subtopic이 Topic에 속하지 않습니다.")
    elif cursor is None or _cursor_version(cursor) in {2, 3}:
        return await _snapshot_feed(db, user_id, topic_id, tap, cursor=cursor, limit=limit)
    # 최신순: Subtopic 피드, 그리고 11/25 전 비상 목록 (최신순) 의 v1 cursor (배포 때 스크롤하던 방문이 이어지게)
    context = {"v": 1, "userId": user_id, "topicId": topic_id, "subtopicId": subtopic_id}
    after = None
    if cursor is not None:
        payload = decode_cursor(cursor, expected=context)
        try:
            stamp = datetime.fromisoformat(payload["publishedAt"])
            content_id = payload["contentId"]
            if stamp.tzinfo is None or not isinstance(content_id, int) or isinstance(content_id, bool) or content_id <= 0:
                raise ValueError("bad position")
            after = (stamp, content_id)
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError(422, "INVALID_CURSOR", "유효하지 않은 cursor입니다.") from exc
    rows = await content_repo.list_public_contents(
        db, topic_id, subtopic_id=subtopic_id, after=after, limit=limit + 1
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    cards: list[FeedCard] = []
    for content in page:
        card = await _card(db, content, topic_id=topic_id, tap_id=tap.tap_id, user_id=user_id)
        if card is not None:
            cards.append(card)
    next_cursor = None
    if has_more and page:
        last = page[-1]
        stamp = last.published_at or last.created_at
        next_cursor = encode_cursor(
            {**context, "publishedAt": stamp.isoformat(), "contentId": last.content_id}
        )
    return _feed_response(
        topic_id, cards, next_cursor,
        cursor=cursor, subtopic_id=subtopic_id, selected_subtopic=selected_subtopic,
    )


async def get_content_detail(
    db: AsyncSession, user_id: int, topic_id: int, content_id: int
) -> ContentDetail:
    tap = await require_active_tap(db, user_id, topic_id)
    content = await content_repo.get_public_content(db, content_id, topic_id)
    if content is None:
        raise ApiError(404, "CONTENT_NOT_FOUND", "콘텐츠를 찾을 수 없습니다.")
    source = await _source_or_none(db, content_id)
    if source is None:
        raise ApiError(404, "CONTENT_NOT_FOUND", "콘텐츠 출처를 찾을 수 없습니다.")
    reaction, saved = await _state(db, user_id, tap.tap_id, content_id)
    is_original_ai = _is_agent_copy(content)
    sources = [
        ContentSourceResponse(url=row.source_url, title=row.source_title,
                              publisher=site.media_name if site else None,
                              role=row.source_role, citation_order=row.citation_order)
        for row, site in await content_repo.list_content_sources(db, content_id)
    ]
    body = content.body if is_original_ai else None
    title, excerpt = content.title, content.summary
    image_sources = None
    rag = rag_presentation.is_rag_copy(content)
    if rag:
        body, sources, image_sources = rag_presentation.rag_detail(content, sources)
    elif is_original_ai and body:
        body = clean_reader_copy(body, rag=False, opening=True)
    return ContentDetail(
        content_id=content_id,
        topic_id=topic_id,
        title=clean_reader_copy(title, rag=rag, opening=is_original_ai),
        image_url=content.image_url,
        slides=await _slides(db, content),
        production_type=content.production_type,
        source_url=source[0],
        sources=sources,
        image_sources=image_sources,
        publisher=source[1],
        published_at=content.published_at,
        display_mode="full_body" if is_original_ai else "link_excerpt",
        excerpt=clean_reader_copy(excerpt, rag=rag, opening=is_original_ai) if excerpt else excerpt,
        body=body,
        content_type=content.content_type,
        subtopic_ids=await content_repo.list_content_subtopic_ids(db, content_id),
        subtopic_names=await content_repo.list_content_subtopic_names(db, content_id),
        notices=content_notices(content),
        is_promotional=content.is_sponsored,
        share=ShareInfo(url=source[0]),
        my_reaction=DetailReaction(
            liked=bool(reaction and reaction.is_liked),
            preference=preference_value(reaction.ox_feedback) if reaction else None,
            bookmarked=saved is not None,
        ),
    )


async def get_content_slide_image(
    db: AsyncSession, user_id: int, topic_id: int, content_id: int, page: int
) -> bytes:
    await require_active_tap(db, user_id, topic_id)
    content = await content_repo.get_public_content(db, content_id, topic_id)
    if content is None or not carousel_repo.is_carousel(content):
        raise ApiError(404, "CONTENT_NOT_FOUND", "콘텐츠를 찾을 수 없습니다.")
    if await _source_or_none(db, content_id) is None:
        raise ApiError(404, "CONTENT_NOT_FOUND", "콘텐츠 출처를 찾을 수 없습니다.")
    image = await carousel_repo.get_slide_image(db, content_id, page)
    if image is None:
        raise ApiError(404, "CONTENT_NOT_FOUND", "콘텐츠 이미지를 찾을 수 없습니다.")
    return bytes(image)

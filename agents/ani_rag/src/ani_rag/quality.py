"""Deterministic publication gates; semantic review is a separate service."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
import re
from urllib.parse import urlsplit

from ani_rag.content import ContentDraft, ImageAsset
from ani_rag.models import EvidenceDocument, EvidenceType, RagContentType, WorkLinkStatus
from ani_rag.people_subject import people_subjects
from ani_rag.excerpt_citations import cited_excerpt_index
from ani_rag.retrieval import EvidenceChunk, document_chunk_sources

MIN_CARDS = 2
MAX_CARDS = 10
_SURVEY_RESULT = re.compile(
    r"득표(?:율|\s*\d)|투표율|응답자(?:의|가)?\s*\d|"
    r"(?:투표|설문|조사).{0,24}(?:\d+\s*(?:위|등|표|%)|과반|최다|절반|가장\s*많)|"
    r"(?:poll|survey).{0,25}(?:won|ranked|\d+\s*%)", re.I,
)
_SOURCE_META_COPY = re.compile(
    r"(?:kitsu|wikidata|위키데이터|자료|원문|출처|검색 결과|데이터베이스|\bdb\b)"
    r".{0,24}(?:확인|기록|표기|포함|수록|검색|나타나)|"
    r"(?:이름|원문 표기).{0,16}(?:확인|기록|되어 있|포함|등장)",
    re.IGNORECASE,
)
# Editorial requests addressed to the writer, distinct from a character looking
# for evidence within the story. The reviewer handles less explicit cases.
_EDITORIAL_EVIDENCE_COPY = re.compile(
    r"(?:캐릭터|인물|작품|회차|성우|곡)\s*(?:별\s*|소개(?:에\s*필요한)?\s*)"
    r"(?:근거|자료)(?:가|를|부터)?\s*(?:더\s*필요|보완해|보태\s*줘|보내\s*줘)"
    r"|(?:소개|카피|상세글|본문|원고)(?:를|을)?\s*(?:만들|작성할|쓸)\s*수\s*없.{0,45}"
    r"(?:근거|자료)(?:를|가)?\s*(?:보완|보내|보태|부탁|필요)"
)
# These are writer-facing instructions about internal reference handles, even
# when the writer left them outside the usual parenthesized citation format.
_INTERNAL_REFERENCE_NOTE = re.compile(
    r"(?<![A-Za-z0-9_])C\d+(?:은|는|이|가)?\s*내부\s*(?:핸들|참조\s*ID|식별자)"
    r"|(?:실제\s*)?(?:본문|카피|원고|카드)에(?:는|서)?\s*(?:refs?|C\d+)(?:를|을|는)?\s*"
    r"(?:안\s*써야|쓰지\s*(?:말|마)|넣지\s*(?:말|마))", re.IGNORECASE,
)
# A Japanese particle attached directly to Korean, followed by a Japanese
# predicate and punctuation leading back into Korean. A name/title alone does
# not establish a language slip. Other cases are left to semantic review.
_JAPANESE_CLAUSE_SPLICE = re.compile(
    r"(?<=[가-힣])(?:を|が|に|は|で)[ぁ-ゖァ-ヺ一-鿿]{1,32}?"
    r"(?:ると|たら|ので|けど|から|ます|です|して|した)[、。]\s*(?=[가-힣])"
)
_FOREIGN_QUOTE_OR_TITLE = re.compile(
    r'「[^」\n]*」|『[^』\n]*』|《[^》\n]*》|〈[^〉\n]*〉|“[^”\n]*”|‘[^’\n]*’|"[^"\n]*"|\'[^\'\n]*\''
)


@dataclass(frozen=True)
class QualityIssue:
    code: str
    message: str
    blocking: bool = True


def web_gate_document_ids(basis: Mapping[str, object]) -> set[str]:
    """The actual corroborators selected by the web verifier, excluding search hits."""
    ids: set[str] = set()
    for key in ("web_discovery_candidate", "primary_web_source"):
        record = basis.get(key)
        if not isinstance(record, Mapping):
            continue
        selected = record.get("corroborating_document_ids")
        if isinstance(selected, (list, tuple)):
            ids.update(value for value in selected if isinstance(value, str) and value)
    return ids


def validate_carousel_readability(draft: ContentDraft) -> tuple[QualityIssue, ...]:
    """Flag incomplete reader copy and recognizable writing artifacts."""
    issues: list[QualityIssue] = []
    if not MIN_CARDS <= len(draft.cards) <= MAX_CARDS:
        issues.append(QualityIssue("CAROUSEL_CARD_COUNT", "Carousel must contain 2 to 10 pages."))
    if draft.cards:
        if draft.cards[0].role != "cover":
            issues.append(QualityIssue("CAROUSEL_COVER_MISSING", "The first page must be the cover."))
        if draft.cards[-1].role != "ending":
            issues.append(QualityIssue("CAROUSEL_ENDING_MISSING", "The last page must be the ending."))
    for page, card in enumerate(draft.cards, start=1):
        if not card.headline.strip():
            issues.append(QualityIssue(
                "CARD_HEADLINE_UNREADABLE",
                f"Page {page} headline is empty.",
            ))
        if not card.body.strip():
            issues.append(QualityIssue(
                "CARD_BODY_UNREADABLE",
                f"Page {page} body is empty.",
            ))
    reader_copy = "\n".join(
        [draft.detail_body]
        + [part for card in draft.cards for part in (card.headline, card.body)]
    )
    if any(_EDITORIAL_EVIDENCE_COPY.search(part) for part in (draft.title, draft.summary or "", reader_copy)):
        issues.append(QualityIssue(
            "EDITORIAL_EVIDENCE_REQUEST",
            f"‘{draft.title}’ 초안이 독자에게 집필 자료를 요청하고 있어. "
            "소개할 대상과 그 대상에 관한 핵심 주장을 뒷받침하는 원문 구절을 확보해줘.",
        ))
    if _SOURCE_META_COPY.search(reader_copy):
        issues.append(QualityIssue(
            "SOURCE_METADATA_AS_COPY",
            "Reader-facing copy describes source lookup or metadata instead of the subject; rewrite it as useful content.",
        ))
    fields = [("제목", draft.title), ("요약", draft.summary or ""), ("상세글", draft.detail_body)]
    for page, card in enumerate(draft.cards, 1):
        fields.extend(((f"{page}번 카드 제목", card.headline), (f"{page}번 카드 본문", card.body)))
    for location, copy in fields:
        if note := _INTERNAL_REFERENCE_NOTE.search(copy):
            issues.append(QualityIssue(
                "INTERNAL_EDITORIAL_NOTE_LEAK",
                f"{location}에서 ‘{note.group()}’ 문구가 들어간 집필 메모를 없애고 독자에게 전할 내용만 남겨줘.",
            ))
        if clause := _JAPANESE_CLAUSE_SPLICE.search(_FOREIGN_QUOTE_OR_TITLE.sub(" ", copy)):
            issues.append(QualityIssue(
                "MIXED_LANGUAGE_COPY",
                f"{location}에서 ‘{clause.group().strip()}’ 부분을 자연스러운 한국어로 번역해줘.",
            ))
    # Empty copy, malformed carousel structure, and source-workflow text are
    # deterministic defects. The independent reviewer must not pass them by score.
    return tuple(issues)


def validate_draft(
    draft: ContentDraft,
    evidence: dict[str, EvidenceDocument],
    images: dict[str, ImageAsset],
    retrieved_chunks: dict[str, EvidenceChunk],
    retrieval_id: str | None = None,
    web_gate_work_ids: Mapping[str, tuple[int, ...]] | None = None,
) -> tuple[QualityIssue, ...]:
    issues: list[QualityIssue] = []
    if retrieval_id is not None and draft.retrieval_id != retrieval_id:
        issues.append(QualityIssue("RETRIEVAL_ID_MISMATCH", "Draft must retain the retrieval run that supplied its evidence."))
    if len(draft.cards) < MIN_CARDS:
        issues.append(QualityIssue("CAROUSEL_TOO_SHORT", f"At least {MIN_CARDS} cards are required."))
    if len({card.card_id for card in draft.cards}) != len(draft.cards):
        issues.append(QualityIssue("DUPLICATE_CARD_ID", "Card IDs must be unique."))
    image_ids = [asset_id for card in draft.cards for asset_id in card.source_asset_ids]
    seen_sources: set[tuple[str, str]] = set()
    reused = False
    for image_id in image_ids:
        asset = images.get(image_id)
        keys = asset.source_identity_keys if asset else {("asset_id", image_id)}
        if not seen_sources.isdisjoint(keys):
            reused = True
        seen_sources.update(keys)
    if reused:
        issues.append(QualityIssue("IMAGE_REUSED", "A carousel cannot reuse the same image asset."))
    if not draft.source_footer.strip() or not draft.ai_disclosure.strip():
        issues.append(QualityIssue("SOURCE_OR_AI_FOOTER_MISSING", "Detail output needs source attribution and AI disclosure."))

    required_ids = set(draft.evidence_ids)
    all_claims = [claim for card in draft.cards for claim in card.claims] + list(draft.detail_claims)
    work_ids = set(draft.menu_work_ids)
    if work_ids:
        cited_ids = {doc for claim in all_claims for doc in claim.evidence_ids}
        for doc in sorted(cited_ids):
            item = evidence.get(doc)
            # Explicitly work-independent material can supply background. Its
            # presence cannot establish a work ID (checked separately below).
            if item and item.work_link_status is WorkLinkStatus.NOT_APPLICABLE:
                continue
            if (not item or item.work_link_status is not WorkLinkStatus.MATCHED
                    or work_ids.isdisjoint(item.menu_work_ids)):
                observed = sorted(item.menu_work_ids) if item else []
                state = item.work_link_status.value if item else "missing"
                issues.append(QualityIssue(
                    "CITED_WORK_LINK_UNCONFIRMED",
                    f"Recheck cited document {doc} for works {sorted(work_ids)}. "
                    f"Current work link is {state}, IDs {observed}.",
                ))
        for doc in sorted(web_gate_document_ids(draft.ai_judgment_basis)):
            linked = (web_gate_work_ids or {}).get(doc)
            if linked is None:
                item = evidence.get(doc)
                linked = item.menu_work_ids if item and item.work_link_status is WorkLinkStatus.MATCHED else ()
            if work_ids.isdisjoint(linked):
                issues.append(QualityIssue(
                    "WEB_EVIDENCE_WORK_LINK_UNCONFIRMED",
                    f"Recheck web corroborator {doc} for works {sorted(work_ids)}. "
                    f"Current matched work IDs are {sorted(linked)}.",
                ))
    for card in draft.cards:
        if not card.claims:
            issues.append(QualityIssue("CARD_CLAIMS_UNSTRUCTURED", f"Card {card.card_id!r} has no claim-to-evidence links."))
    if not draft.detail_claims:
        issues.append(QualityIssue("DETAIL_CLAIMS_UNSTRUCTURED", "Detail article has no claim-to-evidence links."))
    kitsu_records: dict[str, dict[tuple[str, int | None], str]] = {}
    for chunk_id in draft.retrieved_chunk_ids:
        chunk = retrieved_chunks.get(chunk_id)
        if chunk is None:
            issues.append(QualityIssue("RETRIEVED_CHUNK_MISSING", f"Retrieved chunk {chunk_id!r} is not available."))
        elif chunk.evidence_id not in required_ids:
            issues.append(QualityIssue("RETRIEVED_CHUNK_EVIDENCE_UNATTACHED", f"Chunk {chunk_id!r} belongs to evidence outside the draft."))
        else:
            source = evidence.get(chunk.evidence_id)
            source_text = None
            source_locator = None
            if (source and source.source_id == "kitsu_anime_catalog" and chunk.source_kind == "body"
                    and chunk.locator.startswith("kitsu:")):
                # Kitsu profiles and synopses are sliced from one structured record,
                # while older indexes retain offsets into the raw JSON body.
                if source.document_id not in kitsu_records:
                    kitsu_records[source.document_id] = {
                        (locator, index): text for kind, locator, index, text in document_chunk_sources(source)
                        if kind == "body"
                    }
                source_locator = chunk.locator.rsplit(":", 1)[0]
                source_text = kitsu_records[source.document_id].get((source_locator, chunk.source_index))
            elif source and chunk.source_kind == "body":
                source_text = source.body
                source_locator = "body"
            elif source and chunk.source_kind == "excerpt":
                original = cited_excerpt_index(source.document_id, source.excerpts, chunk.source_index,
                                               chunk.locator, chunk.start_offset, chunk.end_offset, chunk.text)
                if original is not None:
                    source_text = source.excerpts[original].text
                    source_locator = source.excerpts[original].locator or f"excerpt:{chunk.source_index}"
            if (source is None or source_text is None or chunk.content_type is not source.content_type
                    or chunk.source_id != source.source_id or chunk.source_url != source.source_url
                    or chunk.title != source.title or chunk.language != source.language
                    or chunk.published_at != source.published_at or chunk.menu_work_ids != source.menu_work_ids
                    or not 0 <= chunk.start_offset < chunk.end_offset <= len(source_text)
                    or chunk.locator != f"{source_locator}:{chunk.start_offset}-{chunk.end_offset}"
                    or source_text[chunk.start_offset:chunk.end_offset].strip() != chunk.text):
                issues.append(QualityIssue("RETRIEVED_CHUNK_ORIGIN_MISMATCH", f"Chunk {chunk_id!r} does not match its preserved source document."))
    web = draft.ai_judgment_basis.get("web_discovery_candidate") or {}
    if draft.content_type is RagContentType.PEOPLE and isinstance(web, Mapping) and web:
        if not people_subjects(web.get("verified_claims", ())):
            issues.append(QualityIssue("PEOPLE_EVIDENCE_MISSING",
                "참여자 이름과 작품에서 맡은 일 또는 해당 참여자의 인터뷰 발언을 확인할 원문 근거를 보완해줘."))
    quote_speakers = {
        chunk_id: entry.get("speaker") for entry in web.get("verified_claims", ())
        if isinstance(entry, dict) and entry.get("kind") == "attributed_quote"
        for chunk_id in entry.get("chunk_ids", ())
    } if isinstance(web, Mapping) else {}
    for claim in all_claims:
        linked_evidence_ids: set[str] = set()
        for evidence_id in claim.evidence_ids:
            if evidence_id not in evidence:
                issues.append(QualityIssue("CLAIM_EVIDENCE_MISSING", f"Claim references unknown evidence {evidence_id!r}."))
            elif evidence_id not in required_ids:
                issues.append(QualityIssue("CLAIM_EVIDENCE_NOT_ATTACHED", f"Evidence {evidence_id!r} is not attached to this draft."))
        for chunk_id in claim.evidence_chunk_ids:
            chunk = retrieved_chunks.get(chunk_id)
            if chunk is None:
                issues.append(QualityIssue("CLAIM_CHUNK_MISSING", f"Claim references unknown retrieved chunk {chunk_id!r}."))
            elif chunk.evidence_id not in claim.evidence_ids:
                issues.append(QualityIssue("CLAIM_CHUNK_SOURCE_MISMATCH", f"Chunk {chunk_id!r} does not belong to the claim's cited evidence."))
            else:
                linked_evidence_ids.add(chunk.evidence_id)
                if chunk.source_id.startswith("web_discovery:"):
                    speaker = quote_speakers.get(chunk_id)
                    if not speaker or not claim.attribution or speaker.casefold() != claim.attribution.strip().casefold():
                        issues.append(QualityIssue(
                            "INTERVIEW_SPEAKER_UNCONFIRMED",
                            f"근거에 맞춰 주장 ‘{claim.text[:120]}’을 고쳐줘. "
                            f"해당 구절은 {speaker or '화자 미확인'}의 발언 ‘{chunk.text[:200]}’이야. "
                            "답변을 옮길 때만 이 근거와 원문 화자명을 attribution에 써. "
                            "발행 정보·개인 감상은 이 구절의 사실 주장에서 빼고, 틀린 사람 이름으로 대체하지 마.",
                        ))
        if not set(claim.evidence_ids) <= linked_evidence_ids:
            issues.append(QualityIssue("CLAIM_SOURCE_WITHOUT_CHUNK", "Each cited evidence document needs a linked supporting retrieval chunk."))
    if not all_claims and (draft.title or draft.detail_body):
        issues.append(QualityIssue("CLAIMS_NOT_STRUCTURED", "All factual copy must be represented as evidence-linked claims."))

    for evidence_id in required_ids:
        if evidence_id not in evidence:
            issues.append(QualityIssue("DRAFT_EVIDENCE_MISSING", f"Draft evidence {evidence_id!r} is not available."))
    required_source_urls = {
        evidence[evidence_id].source_url for evidence_id in required_ids if evidence_id in evidence
    }
    required_image_urls = {
        url for image_id in image_ids if image_id in images
        for url in (images[image_id].source_url, images[image_id].source_page_url)
        if url
    }
    if any(url not in draft.source_footer for url in required_source_urls | required_image_urls):
        issues.append(QualityIssue("SOURCE_FOOTER_INCOMPLETE", "Detail footer must include every source and image provenance URL."))
    resolved_work_ids = {
        work_id for evidence_id in required_ids if evidence_id in evidence
        for work_id in evidence[evidence_id].menu_work_ids
    }
    if draft.content_type in {RagContentType.CHARACTER, RagContentType.GUIDE} and not draft.menu_work_ids:
        issues.append(QualityIssue("DRAFT_WORK_LINK_MISSING", "Character and guide drafts need an explicit resolved work ID."))
    if set(draft.menu_work_ids) - resolved_work_ids:
        issues.append(QualityIssue("DRAFT_WORK_LINK_UNSUPPORTED", "Draft work IDs must come from resolved evidence links."))
    if draft.content_type in {RagContentType.CHARACTER, RagContentType.GUIDE}:
        for evidence_id in required_ids:
            item = evidence.get(evidence_id)
            if item and item.work_link_status is not WorkLinkStatus.MATCHED:
                issues.append(QualityIssue("WORK_ID_UNRESOLVED", f"{draft.content_type.value} evidence needs a confirmed work link."))
    for image_id in image_ids:
        asset = images.get(image_id)
        if asset is None:
            issues.append(QualityIssue("IMAGE_ASSET_MISSING", f"Image asset {image_id!r} is unavailable."))
        elif not asset.source_url or not asset.source_id:
            issues.append(QualityIssue("IMAGE_PROVENANCE_INCOMPLETE", f"Image asset {image_id!r} needs a source ID and image URL."))
        elif any(urlsplit(url).scheme not in {"http", "https"} or not urlsplit(url).hostname for url in (asset.source_url, asset.source_page_url) if url):
            issues.append(QualityIssue("IMAGE_PROVENANCE_URL_INVALID", f"Image asset {image_id!r} has an invalid provenance URL."))
        elif asset.work_link_status != "matched" or not asset.menu_work_ids:
            issues.append(QualityIssue("IMAGE_WORK_LINK_UNRESOLVED", f"Image asset {image_id!r} has no confirmed work relation."))
        elif draft.menu_work_ids and not set(asset.menu_work_ids).intersection(draft.menu_work_ids):
            issues.append(QualityIssue("IMAGE_WORK_MISMATCH", f"Image asset {image_id!r} is not linked to the draft work."))
    for card in draft.cards:
        if not card.image_credit:
            issues.append(QualityIssue("CARD_IMAGE_CREDIT_MISSING", f"Card {card.card_id!r} needs an image source credit."))

    if draft.content_type is RagContentType.REVIEW:
        for evidence_id in required_ids:
            item = evidence.get(evidence_id)
            if item and item.evidence_type is EvidenceType.EDITORIAL_REVIEW:
                if not item.author_name or not item.published_at:
                    issues.append(QualityIssue("REVIEW_ATTRIBUTION_INCOMPLETE", "Review claims require an author and publication date."))
    if draft.content_type is RagContentType.CURATION:
        for claim in all_claims:
            if _SURVEY_RESULT.search(claim.text):
                if not any(doc_id in evidence and evidence[doc_id].evidence_type is EvidenceType.CURATION_RESULT
                           for doc_id in claim.evidence_ids):
                    issues.append(QualityIssue("CURATION_CONTEXT_INCOMPLETE", "A survey result must cite the underlying survey."))
        for evidence_id in required_ids:
            item = evidence.get(evidence_id)
            if item and item.evidence_type is EvidenceType.CURATION_RESULT:
                context = item.curation_context
                if (context is None or item.published_at is None or context.window_start is None
                        or context.window_end is None or context.sample_size is None
                        or not context.aggregation_method):
                    issues.append(QualityIssue("CURATION_CONTEXT_INCOMPLETE", "Curation needs its date window, sample size, aggregation method, and publication date."))
    if draft.content_type is RagContentType.HUMOR:
        # Humorous community signals are not eligible to support factual statements.
        for claim in all_claims:
            for evidence_id in claim.evidence_ids:
                item = evidence.get(evidence_id)
                if item and item.evidence_type is EvidenceType.COMMUNITY_SIGNAL and not claim.attribution:
                    issues.append(QualityIssue("COMMUNITY_SIGNAL_UNATTRIBUTED", "Community signals require explicit attribution."))
                if item and item.evidence_type is EvidenceType.COMMUNITY_SIGNAL and not item.metadata.get("community_or_publisher"):
                    issues.append(QualityIssue("COMMUNITY_SOURCE_UNNAMED", "Community signals must identify the community or publisher."))
    return tuple(issues)

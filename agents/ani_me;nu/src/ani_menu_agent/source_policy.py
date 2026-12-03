"""Fail-closed source checks for live content generation."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

from ani_menu_agent.classification import is_completed_event_report_package
from ani_menu_agent.models import ContentKind, ContentPackage
from ani_menu_agent.sources.registry import load_source_registry


def _value(record: Any, key: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(key, default)
    return getattr(record, key, default)


def _host_matches(url: str, registered_url: str) -> bool:
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    registered_host = (urlparse(registered_url).hostname or "").lower().rstrip(".")
    return bool(
        host
        and registered_host
        and (host == registered_host or host.endswith(f".{registered_host}"))
    )


def _url_key(value: str) -> str:
    parsed = urlparse(value)
    return parsed._replace(fragment="").geturl().rstrip("/")


def _explicit_official_link_label(value: str) -> bool:
    return bool(
        re.search(
            r"official\s*(?:site|website)?|公式\s*(?:サイト|ホームページ)|"
            r"作品\s*サイト|番組\s*サイト|特設\s*サイト",
            value,
            re.IGNORECASE,
        )
    )


def _is_federated_public_post(url: str) -> bool:
    """Mastodon timelines can return public posts hosted on another instance."""
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(
        re.fullmatch(r"/@[^/]+/\d+", parsed.path)
        or re.fullmatch(r"/users/[^/]+/statuses/\d+", parsed.path)
    )


def validate_generation_sources(
    sources: list[Any], facts: list[dict[str, Any]], content_kind: str | ContentKind
) -> set[str]:
    """Reject evidence collected under a source that is not currently approved.

    Discovery leads are not evidence by themselves. A captured page from an active
    discovery source can be used as attributed, non-official reference evidence when no
    registered primary-source link is available. Facts still need to point to a captured
    source URL; authority is represented by the source role instead of blocking storage.
    """
    kind = ContentKind(content_kind)
    registry = {source.id: source for source in load_source_registry().sources}
    eligible_ids: set[str] = set()
    source_records = {str(_value(source, "id", "")): source for source in sources}
    for source_id, record in source_records.items():
        configured = registry.get(source_id)
        if configured is None or configured.category == "official_character_art":
            continue
        source_url = str(_value(record, "url", ""))
        is_federated_trend = (
            kind == ContentKind.HUMOR
            and configured.role == "trend"
            and _is_federated_public_post(source_url)
        )
        if not source_url.startswith("https://") or not (
            _host_matches(source_url, str(configured.url)) or is_federated_trend
        ):
            continue
        if kind == ContentKind.INFORMATION:
            if configured.role == "primary":
                approved = (
                    configured.status == "active"
                    and _value(record, "is_official", False) is True
                    and _value(record, "role", "") == "primary"
                )
            elif configured.role == "editorial":
                editorial_types = {item.value for item in configured.content_types}
                approved = (
                    configured.status == "active"
                    and bool(editorial_types)
                    and editorial_types
                    <= {"news", "review", "curation", "humor", "people", "event", "goods"}
                    and _value(record, "is_official", False) is False
                    and _value(record, "role", "") == "editorial"
                )
            elif configured.role == "reference":
                reference_types = {item.value for item in configured.content_types}
                approved = (
                    configured.status == "active"
                    and bool(reference_types)
                    and reference_types <= {"guide", "people", "character", "curation"}
                    and _value(record, "is_official", False) is False
                    and _value(record, "role", "") == "reference"
                )
            elif configured.role == "discovery":
                approved = (
                    configured.status == "active"
                    and configured.discovery_enabled
                    and configured.collection in {"html", "rss"}
                    and _value(record, "is_official", False) is False
                    and _value(record, "role", "") == "reference"
                )
            else:
                approved = False
        else:
            approved = (
                configured.status == "trend_only"
                and configured.role == "trend"
                and configured.collection != "manual"
                and _value(record, "role", "") == "trend"
            )
        if approved:
            eligible_ids.add(source_id)

    # Linked pages are not promoted to registered or official sources. They can
    # support facts only when the package preserves a complete link trail back to
    # an independently approved registry source and the destination matched the
    # same work. The parent source continues to determine the allowed content type.
    if kind == ContentKind.INFORMATION:
        allowed_relationships = {"cta_target", "same_site_detail"}
        allowed_methods = {
            "static_markup_literal",
            "static_js_handler_literal",
            "same_site_article_link",
        }
        for _ in range(len(source_records)):
            added = False
            for source_id, record in source_records.items():
                if source_id in eligible_ids or source_id in registry:
                    continue
                parent_id = str(_value(record, "parent_source_evidence_id", "") or "")
                parent = source_records.get(parent_id)
                parent_url = str(_value(parent, "url", "")) if parent else ""
                linked_from_url = str(_value(record, "linked_from_url", ""))
                discovery_root_id = str(
                    _value(record, "discovered_via_source_id", "") or ""
                )
                discovery_root = source_records.get(discovery_root_id)
                discovery_url = str(_value(record, "discovery_url", ""))
                discovery_root_url = str(_value(discovery_root, "url", ""))
                child_url = str(_value(record, "url", ""))
                relationship = str(_value(record, "link_relationship", ""))
                method = str(_value(record, "link_discovery_method", ""))
                classification = str(_value(record, "link_classification", ""))
                root_configured = registry.get(discovery_root_id)
                if (
                    parent_id not in eligible_ids
                    or not parent_url
                    or _url_key(linked_from_url) != _url_key(parent_url)
                    or not discovery_root_id
                    or discovery_root_id not in registry
                    or discovery_root_id not in eligible_ids
                    or str(_value(discovery_root, "id", "")) != discovery_root_id
                    or _url_key(discovery_url) != _url_key(discovery_root_url)
                    or not child_url.startswith("https://")
                    or not str(_value(record, "link_label", "") or "").strip()
                    or not _value(record, "target_work_match", False)
                    or classification not in {"official_verified", "related_page"}
                    or float(_value(record, "link_classification_confidence", 0) or 0)
                    < 0.78
                    or relationship not in allowed_relationships
                    or method not in allowed_methods
                    or _value(record, "is_official", False) is not False
                    or _value(record, "role", "") != "reference"
                ):
                    continue
                if relationship == "same_site_detail" and not _host_matches(
                    child_url, parent_url
                ):
                    continue
                if classification == "official_verified":
                    explicit_direct_claim = (
                        relationship == "cta_target"
                        and root_configured is not None
                        and root_configured.role == "primary"
                        and _explicit_official_link_label(
                            str(_value(record, "link_label", ""))
                        )
                    )
                    inherited_claim = (
                        relationship == "same_site_detail"
                        and str(_value(parent, "link_classification", ""))
                        == "official_verified"
                    )
                    if not (explicit_direct_claim or inherited_claim):
                        continue
                eligible_ids.add(source_id)
                added = True
            if not added:
                break

    required_role = (
        "활성 1차/리뷰·큐레이션 편집 출처"
        if kind == ContentKind.INFORMATION
        else "자동 수집이 승인된 트렌드"
    )
    if not eligible_ids:
        raise ValueError(
            f"현재 레지스트리에서 생성에 사용할 수 있는 {required_role} 출처가 없습니다. "
            "출처가 보류·비활성화되었거나 수집 방식이 자동화되지 않았습니다."
        )

    for fact in facts:
        fact_source_ids = set(fact.get("source_ids", []))
        if not fact_source_ids or not fact_source_ids <= eligible_ids:
            invalid = sorted(fact_source_ids - eligible_ids)
            raise ValueError(
                f"자료 {fact.get('id')}에 현재 승인되지 않은 출처가 연결되어 있습니다: "
                f"{', '.join(invalid) or '출처 ID 없음'}"
            )
    return eligible_ids


def validate_content_type_source_support(content_type: str, source_ids: set[str] | ContentPackage) -> None:
    """A carousel type must be supported by at least one of its own sources."""
    if content_type not in supported_content_types_for_sources(source_ids):
        raise ValueError(
            f"콘텐츠 유형 {content_type!r}을 뒷받침하는 등록 출처가 없습니다. "
            "자료 목적에 맞는 유형을 선택하거나 유형-출처 연결을 검증하세요."
        )


def supported_content_types_for_sources(source_ids: set[str] | ContentPackage) -> set[str]:
    """Allow article-specific news only when the primary event source supplied the recap."""
    from ani_menu_agent.sources.registry import DEFAULT_TYPE_MAP_PATH

    mapping = json.loads(DEFAULT_TYPE_MAP_PATH.read_text(encoding="utf-8")).get("sources", {})
    package = None
    if isinstance(source_ids, ContentPackage):
        package = source_ids
        source_ids = {source.id for source in package.sources}
    supported = {
        content_type
        for source_id in source_ids
        for content_type in mapping.get(source_id, [])
    }
    if (
        package is not None
        and package.content_kind == ContentKind.INFORMATION
        and package.sources
        and "news" not in supported
        and "event" in mapping.get(package.sources[0].id, [])
        and is_completed_event_report_package(package)
    ):
        validate_generation_sources([package.sources[0]], [], package.content_kind)
        supported.add("news")
    return supported

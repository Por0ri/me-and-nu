"""Image search and writing hints for interviews with a verified contributor."""

from collections.abc import Mapping, Sequence
import re
from urllib.parse import unquote, urlsplit

from ani_rag.content import ImageAsset, kitsu_image_slot
from ani_rag.people_subject import supported_credit


def _interview_subject(source: Mapping[str, object] | None) -> tuple[str, str]:
    claims = (source or {}).get("verified_claims")
    if not isinstance(claims, (list, tuple)):
        return "", ""
    speakers = set()
    credits = {}
    for item in claims:
        if not isinstance(item, Mapping):
            continue
        answer = item.get("interview_answer")
        speaker = item.get("speaker")
        if (item.get("kind") == "attributed_quote" and isinstance(speaker, str)
                and speaker.strip() and isinstance(answer, Mapping) and answer.get("speaker") == speaker):
            speakers.add(speaker.strip())
        credit = item.get("people_credit")
        if isinstance(credit, Mapping):
            name, role = credit.get("name"), credit.get("relation")
            if supported_credit(str(item.get("claim") or ""), name, role):
                credits[name] = role
    if len(speakers) != 1:
        return "", ""
    name = speakers.pop()
    return name, credits.get(name, "")


def interview_image_speaker(source: Mapping[str, object] | None) -> str:
    return _interview_subject(source)[0]


def interview_image_query(source: Mapping[str, object] | None) -> str:
    name, role = _interview_subject(source)
    return " ".join(filter(None, (name, role, "portrait photo"))) if name else ""


def interview_image_role(asset: ImageAsset, speaker: str, work_ids: Sequence[int]) -> str:
    """Search metadata can suggest a portrait but cannot establish who is in a picture."""
    if asset.work_link_status not in {"matched", "candidate"} or not set(work_ids).intersection(asset.menu_work_ids):
        return "unrelated"
    role = asset.image_role.partition(":")[0]
    if (role in {"character", "character_art", "cover", "catalog_cover", "poster", "catalog_poster",
                 "scene", "scene_still", "still"} or kitsu_image_slot(asset.source_url)):
        return "work_art"
    if not speaker:
        return "verify_work_visual"
    # Firecrawl returns the *page title* as part of alt_text. A page titled
    # 'Director ... Interview' can illustrate the interview with anime art.
    caption = asset.alt_text or ""
    image_name = unquote(urlsplit(asset.source_url).path.rsplit("/", 1)[-1])
    name = re.escape(speaker)
    for description in (caption, re.sub(r"[_-]+", " ", image_name)):
        if re.search(
            rf"(?:portrait|headshot|photograph|photo)\s+(?:of\s+)?{name}(?!\w)"
            rf"|(?<!\w){name}(?:['’]s)?[\s,:-]+(?:portrait|headshot)\b"
            rf"|{name}\s*(?:감독|성우|監督|さん|氏)?\s*(?:의|の)?\s*(?:프로필\s*사진|인물\s*사진|顔写真|プロフィール写真)",
            description, re.I,
        ):
            return "portrait_candidate"
    return "verify_work_visual"

"""Match individual opening/ending credits to the catalog edition named in a playlist."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Protocol


class ThemeReference(Protocol):
    title: str
    text: str
    chunk_id: str
    source_id: str


@dataclass(frozen=True)
class ThemeTarget:
    edition: frozenset[str]
    other_editions: frozenset[str]
    role: str
    song: str
    label: str


_CREDIT = re.compile(
    r"^(?P<title>.+?)\s+(?:[-–—]\s*)?(?P<role>Opening|Ending)(?:\s+(?:Theme|Song))?"
    r"(?:\s*#?\s*(?P<ordinal>\d{1,2}))?\s*[:|–—-]\s*(?P<song>.+)$", re.I,
)
_SECTION = re.compile(r"(?:opening theme|ending theme|insert song|official website)\s*:", re.I)


def _key(value: str) -> str:
    # Keep symbols such as √ and colon: they can distinguish TV editions.
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _credit(line: str) -> tuple[str, str, str, str] | None:
    if "\n" in line:
        return None
    line = line.strip().lstrip("#* ")
    linked = re.fullmatch(r"\[([^\]]+)\]\(https?://[^\s]+\)", line)
    label = (linked[1] if linked else line.removeprefix("[").removesuffix("]")).replace(r"\|", "|")
    if "](" in label:
        return None
    match = _CREDIT.fullmatch(label)
    if not match:
        return None
    song = re.split(r"\s+by\s+", match["song"], maxsplit=1, flags=re.I)[0].strip(' ”“"')
    if not song:
        return None
    return _key(match["title"]), _key(match["role"]), _key(song), _key(label)


def theme_targets(body: str, entries: Iterable[Mapping[str, object]]) -> tuple[ThemeTarget, ...]:
    editions = [
        frozenset(_key(title) for title in row["titles"] if isinstance(title, str) and title)
        for row in entries if isinstance(row.get("titles"), (list, tuple))
    ]
    owners: dict[str, list[frozenset[str]]] = {}
    for edition in editions:
        for label in edition:
            owners.setdefault(label, []).append(edition)
    targets = []
    for line in body.splitlines():
        credit = _credit(line)
        if not credit or len(owners.get(credit[0], [])) != 1:
            continue
        title, role, song, label = credit
        row, = owners[title]
        edition = frozenset(label for label in row if len(owners[label]) == 1)
        # Ambiguous aliases (e.g. remakes with the original title) cannot identify a different edition either.
        others = frozenset(label for label, rows in owners.items() if len(rows) == 1 and rows[0] != row)
        target = ThemeTarget(edition, others, role, song, label)
        if target not in targets:
            targets.append(target)
    return tuple(targets)


def _reference_title(title: str) -> str:
    title = re.sub(r"\s+[-–]\s+Anime News Network\s*$", "", title, flags=re.I)
    # ANN often uses "Name (TV 2)" for the catalog's "Name 2".
    title = re.sub(r"\s*\(TV\s+(\d+)\)\s*$", r" \1", title, flags=re.I)
    return _key(re.sub(r"\s*\(TV\)\s*$", "", title, flags=re.I))


_MUSIC_SUBJECT = re.compile(
    r"^(?:(?:the|this|that) (?:song|track|theme|single|album)\b(?!\s*[\"“])|it\b|its\b"
    r"|(?:이|그|해당)\s*(?:곡|노래|악곡)(?:은|는|이|가|의|을|를)\s|(?:この|その|同)(?:楽曲|曲)[のはがを])", re.I,
)
_NAMED_THEME = re.compile(
    r'(["“][^"”\n]+["”]|[\w][^.!?:"“”\n]{0,119}?) (?:is|was) the (?:(first|second|third|fourth) )?'
    r'(opening|ending) (?:theme(?: song)?|song) (?:for|of) (_?[^.\n]{1,120}?)\.$', re.I,
)


def music_passage_needs_subject(passage: str) -> bool:
    return bool(_MUSIC_SUBJECT.match(passage.lstrip()))


def bind_music_credit(passage: str, body: str, references: Iterable[ThemeReference],
                      visible: Callable[[str], str]) -> str | None:
    """Keep a dependent credit with its printed subject and same-song independent evidence."""
    # Evaluators may return just the dependent sentence or include the preceding one.
    # In both cases validate the same relation on the same printed credit line.
    supplied_anchor = None
    if not music_passage_needs_subject(passage):
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", passage)
        if not any(music_passage_needs_subject(s) for s in sentences[1:]):
            return passage
        if len(sentences) != 2 or not _NAMED_THEME.fullmatch(sentences[0]):
            return None
        supplied_anchor = sentences[0]
        passage = sentences[1]
    performance = re.fullmatch(
        r"(?:The song|The track|The theme|It) (?:was|is) (?:performed|sung) by ([^,.;]+?)"
        r"(?:, featuring (?:vocals by )?([^,.;]+))?\.", passage, re.I,
    )
    if not performance:
        return None
    paragraphs = (visible(block) for block in re.split(r"\n\s*\n|\n(?=#{1,6}\s)", body))
    origins = [p for p in paragraphs if passage in p]
    if len(origins) != 1 or origins[0].count(passage) != 1:
        return None
    prefix = origins[0].partition(passage)[0].rstrip()
    # Find the start of the last complete sentence; quoted titles like "Tank!" keep their punctuation.
    previous = re.split(r"(?<=[.!?])\s+", prefix)[-1]
    anchor = _NAMED_THEME.fullmatch(previous)
    if not anchor or (supplied_anchor and supplied_anchor != anchor[0]):
        return None
    title, ordinal, role, work = anchor.groups()
    title = title.strip('"“”')
    bound_credit = previous + " " + passage
    ordinal_number = {"first": 1, "second": 2, "third": 3, "fourth": 4}.get((ordinal or "").lower())
    artist, guest = performance.groups()
    # Match the named performers together on the actual credit line. The same artist
    # can perform several songs in the same reference chunk.
    artists = re.escape(_key(artist))
    if guest:
        artists += r"\s+(?:feat\.?|featuring)(?: vocals by)?\s+" + re.escape(_key(guest))
    number = rf"#0*{ordinal_number}\s*:" if ordinal_number else r"(?:#\d+\s*:)?"
    credit = re.compile(r'^' + number + r'\s*["“]' + re.escape(_key(title)) + r'["”]\s+by\s+' + artists
                        + r"(?:\s*\([^()]*\))?\s*$", re.I)
    exact_pair = re.compile(r"(?:^|(?<=[.!?])\s+)" + re.escape(bound_credit) + r"(?=\s|$)")
    for chunk in references:
        # Plain prose from an independent, work-filtered source can state the complete
        # credit directly. Both sentences must be adjacent, with the same song, role and work.
        blocks = re.split(r"\n\s*\n|\n(?=#{1,6}\s)", chunk.text)
        if sum(len(exact_pair.findall(visible(block))) for block in blocks) == 1:
            return bound_credit
        if _reference_title(chunk.title) != _key(work.strip("_* ")):
            continue
        sections = list(_SECTION.finditer(chunk.text))
        for index, section in enumerate(sections):
            if not section.group().casefold().startswith(role.casefold()):
                continue
            end = sections[index + 1].start() if index + 1 < len(sections) else len(chunk.text)
            lines = chunk.text[section.end():end].splitlines()
            if any(credit.fullmatch(_key(line).strip("* ")) for line in lines):
                return bound_credit
    return None


def _has_song_in_role(target: ThemeTarget, text: str, *, table_row: bool = False) -> bool:
    # Compare only the matching theme field; a song may be an insert song in a sequel.
    sections = list(_SECTION.finditer(text))
    for idx, section in enumerate(sections):
        if not section.group().casefold().startswith(target.role):
            continue
        end = sections[idx + 1].start() if idx + 1 < len(sections) else section.end() + 400
        section_text = text[section.end():end]
        if table_row:
            # The artist must belong to this song, not the next credit in the same field.
            song = target.song.strip("*~ 〜") or target.song
            artist = target.label.partition(" | ")[2].partition(" by ")[2]
            for line in section_text.splitlines():
                line = _key(line)
                if (re.search(r"(?<!\w)" + re.escape(song) + r"(?!\w)", line)
                        and (not artist or re.search(r"(?<!\w)" + re.escape(artist) + r"(?!\w)", line))):
                    return True
        elif re.search(r"(?<!\w)" + re.escape(target.song) + r"(?!\w)", _key(section_text)):
            return True
    return False


def preferred_theme_chunks(
    targets: tuple[ThemeTarget, ...], ranked: Iterable[tuple[float, ThemeReference]], minimum: float,
) -> set[str]:
    """Pick one relevant field per credit, preserving other retrieval slots for independent context."""
    if not targets:
        return set()
    best: dict[ThemeTarget, tuple[float, str]] = {}
    for score, chunk in ranked:
        if score < minimum:
            continue
        edition = _reference_title(chunk.title)
        for target in targets:
            if edition in target.edition and _has_song_in_role(target, chunk.text):
                best[target] = max(best.get(target, (-1.0, "")), (score, chunk.chunk_id))
    return {chunk_id for _, chunk_id in best.values()}


def scoped_theme_verdict(
    claim: str, status: object, refs: list, targets: tuple[ThemeTarget, ...],
    reference_chunks: Mapping[str, ThemeReference],
    *, table_row: bool = False,
) -> tuple[object, list]:
    """A theme from a known sibling edition cannot independently prove or refute this credit."""
    if table_row and status == "supported" and not any(t.label == _key(claim) for t in targets):
        return "insufficient", []
    if not targets or status not in ("supported", "contradicted") or not refs:
        return status, refs
    full = _credit(claim)
    label = full[3] if full else _key(claim.replace(r"\|", "|"))
    matches = [t for t in targets if t.label == label or (t.song in label and label in t.label)]
    if len(matches) != 1 or not all(isinstance(ref, str) and ref in reference_chunks for ref in refs):
        return status, refs
    target, = matches
    chunks = [reference_chunks[ref] for ref in refs]
    cited = {_reference_title(chunk.title) for chunk in chunks}
    if status == "supported":
        if cited & target.other_editions:
            return "insufficient", []
        if not cited & target.edition or (table_row and not any(
            _reference_title(chunk.title) in target.edition and _has_song_in_role(target, chunk.text, table_row=True)
            for chunk in chunks
        )):
            # A compilation can explicitly credit the same track on an individual line.
            has_credit = any(
                entry[3] == target.label for chunk in chunks for line in (chunk.title, *chunk.text.splitlines())
                if (entry := _credit(line)) is not None
            )
            if not has_credit:
                return "insufficient", []
    # Only dismiss a conflict from sibling ANN soundtrack fields. General articles can
    # discuss multiple editions; an unresolved or mixed citation keeps the original veto.
    if (status == "contradicted" and cited <= target.other_editions
            and all(chunk.source_id == "ann_encyclopedia" and re.search(target.role + r" theme\s*:", chunk.text, re.I)
                    for chunk in chunks)):
        return "insufficient", []
    return status, refs

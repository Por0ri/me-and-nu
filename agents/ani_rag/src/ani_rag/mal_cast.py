"""Recover labelled cast credits from Firecrawl's MyAnimeList character tables."""

import re
import unicodedata
from dataclasses import dataclass
from collections.abc import Mapping, Sequence
from html import unescape
from itertools import zip_longest
from urllib.parse import urlsplit
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ani_rag.retrieval import EvidenceChunk


_MAL = r"(?:https?://(?:www\.)?myanimelist\.net)?"
_CHARACTER = re.compile(
    rf"\[\*\*(?P<name>[^\[\]|<>]+?)\*\*\]\({_MAL}/character/\d+(?:/[^()\s]*)?\)"
)
_ACTOR_CELL = re.compile(
    rf"^\|\s*\[(?P<name>[^\[\]|<>]+)\]\({_MAL}/people/\d+(?:/[^()\s]*)?\)"
    r"\s*<br\s*/?>\s*(?P<language>[^|<>]+?)\s*\|", re.IGNORECASE
)
_CAST_LANGUAGES = {
    "English", "French", "German", "Italian", "Japanese", "Korean", "Mandarin",
    "Portuguese (BR)", "Spanish",
}


def _mal_characters_url(url: str) -> bool:
    page = urlsplit(url)
    return page.hostname in {"myanimelist.net", "www.myanimelist.net"} and bool(
        re.fullmatch(r"/anime/\d+/[^/]+/characters/?", page.path)
    )


def mal_cast_credit_body(url: str, body: str) -> str | None:
    """Keep character, performer and language together within their own cast block."""
    if not _mal_characters_url(url):
        return None

    title = ""
    in_cast = False
    character = None
    credits: dict[str, dict[str, None]] = {}
    for raw in body.splitlines():
        line = unescape(raw.strip())
        if line.startswith("#"):
            if in_cast:
                break
            if line.startswith("# ") and not title:
                title = line
            in_cast = line.removeprefix("## ").strip("* ") == "Characters & Voice Actors"
            continue
        if not in_cast:
            continue
        if line.startswith("| ---"):
            continue
        actor = _ACTOR_CELL.match(line)
        if actor:
            if character and actor["language"] in _CAST_LANGUAGES:
                credit = f"{actor['language']} voice actor: {actor['name'].strip()} as {character}"
                credits.setdefault(character, {})[credit] = None
            continue
        match = _CHARACTER.search(line) if line.startswith("|") else None
        character = match["name"].strip() if match else None

    if not credits:
        return None
    sections = [f"## {name}\n" + "\n".join(rows) for name, rows in credits.items()]
    text = "\n\n".join(filter(None, (title, *sections)))
    if len(text) > 30_000:
        return text[:30_000].rsplit("\n", 1)[0]
    return text


def _given_name_first(label: str) -> str:
    family, comma, given = label.partition(", ")
    return f"{given} {family}" if comma and given else label


def is_uploaded_cast_url(url: str) -> bool:
    page = urlsplit(url)
    return (page.scheme == "https" and page.netloc.lower() in {"scribd.com", "www.scribd.com"}
            and bool(re.fullmatch(r"/document/\d+/[^/]+/?", page.path)))


def uploaded_cast_rows(url: str, body: str) -> tuple[str, dict[str, tuple[str, str]]]:
    """Recover adjacent printed rows with an explicit series/year breadcrumb from an uploaded cast list."""
    if not is_uploaded_cast_url(url):
        return "", {}
    line_text = [line.strip() for line in body.splitlines() if line.strip()]
    editions = [(i, match[1]) for i, line in enumerate(line_text[1:], 1)
                if line_text[i - 1].lstrip("\\") == "> Anime" and (match := re.fullmatch(r"\\?> (.+ \(\d{4}\))", line))]
    if len(editions) != 1:
        return "", {}
    boundary, edition = editions[0]
    # The printed MAL breadcrumb can end with a cropped Characters & Staff link and a quote mark.
    # Don't bind a later list, separated by an unrelated heading, to an earlier show's title.
    section = boundary + 1
    while section < len(line_text) and (line_text[section] in {'"', "'"} or
                                         re.fullmatch(r"\\?> Characters & Sta(?:ff)?", line_text[section])):
        section += 1
    if section >= len(line_text) or line_text[section] != "Characters & Voice Actors":
        return "", {}
    credits = {}
    name = r"[A-ZÀ-Þ][\w’' .-]*(?:, [A-ZÀ-Þ][\w’' .-]*)?"
    for i in range(section + 1, len(line_text) - 1, 2):
        character, line = line_text[i:i + 2]
        actor = re.fullmatch(rf"(?:Main|Supporting)Voice:\s*({name})", line)
        if not actor or not re.fullmatch(name, character):
            break
        credits[" ".join((character + " " + line).split())] = actor[1].strip(), character
    return edition, credits


def _edition_key(text: str) -> str:
    return re.sub(r"\s*×\s*|\s+x\s+", " x ", text.casefold()).strip()


def uploaded_cast_edition_matches(edition: str, title: str, body: str, entries: Sequence[Mapping[str, object]]) -> bool:
    dated = re.fullmatch(r"(.+) \((\d{4})\)", edition)
    if not dated:
        return False
    work, year = _edition_key(dated[1]), dated[2]
    heading = title.partition(" | PDF")[0].strip()
    if re.findall(r"(?m)^# (.+?)\s*$", body) != [heading]:
        return False
    stated_title = re.fullmatch(r"(.+?) (?:\((\d{4})\)|(\d{4})) (?:character voices|characters & (?:voice actors|staff)|voice cast)",
                                _edition_key(heading))
    if not stated_title or (stated_title[1], stated_title[2] or stated_title[3]) != (work, year):
        return False
    return any(entry["format"] == "TV" and entry["year"] == int(year) and
               any(_edition_key(label).removesuffix(f" ({year})") == work for label in entry["titles"])
               for entry in entries)


def uploaded_cast_reference(actor: str, character: str, edition: str, references: Sequence["EvidenceChunk"]) -> bool:
    actor_pattern = _name_pattern(_given_name_first(actor))
    character_pattern = _name_pattern(_given_name_first(character))
    pair = (r"\[([^\]\n]+)\]\(https://(?:www\.)?animenewsnetwork\.com/encyclopedia/people\.php\?id=\d+\)"
            r"\s+_as_\s+\*\*([^*\n]+)\*\*")
    for ref in references:
        if ref.source_id != "ann_encyclopedia" or not re.fullmatch(
            r"https://(?:www\.)?animenewsnetwork\.com/encyclopedia/anime\.php\?id=\d+", ref.source_url,
        ):
            continue
        heading = re.fullmatch(r"(.+?) \(TV (\d{4})\)(?: - Anime News Network)?", ref.title, re.I)
        if not heading or _edition_key(f"{heading[1]} ({heading[2]})") != _edition_key(edition):
            continue
        # Hold the copy to a cast row in the same edition. Individual names alone, including
        # their occurrence on a general staff list, cannot confirm a pairing.
        for matched_actor, matched_role in re.findall(pair, ref.text[:1600], re.I):
            if re.fullmatch(actor_pattern, _fold(matched_actor)) and re.fullmatch(character_pattern, _fold(matched_role)):
                return True
    return False


def cast_image_queries(source: Mapping[str, object] | None) -> tuple[str, ...]:
    """Search the credited characters separately instead of sending an entire cast table."""
    if not source or not _mal_characters_url(str(source.get("url") or "")):
        return ()
    title = str(source.get("title") or "").partition(" - Characters & Staff")[0].strip()
    if not title:
        return ()
    queries = []
    for item in source.get("verified_claims") or ():
        if not isinstance(item, dict) or item.get("kind") != "rag_core":
            continue
        attribution = verified_cast_attribution(
            str(source["url"]), str(source.get("original_text") or ""), str(item.get("claim") or ""),
        )
        if attribution:
            query = f"{title} {_given_name_first(attribution[2])} anime character official art"
            if query not in queries:
                queries.append(query)
            if len(queries) == 2:
                break
    return tuple(queries)


@dataclass(frozen=True)
class CastSearchCredit:
    actor: str
    character: str
    language: str
    edition_titles: frozenset[str]

    @property
    def context(self) -> str:
        return f"{self.language} voice actor: {self.actor} as {self.character}"

    def matches_ann_cast(self, text: str, title: str) -> bool:
        # Search hints only. A matching name on a staff list or in a sequel
        # cannot establish that a performer voiced this particular character.
        reference_title = re.sub(r"(?: \((?:TV|ONA|OVA|movie)\))? - Anime News Network$", "", title.strip(), flags=re.I)
        if reference_title.casefold() not in self.edition_titles:
            return False
        actor, character = (_name_pattern(value) for value in (self.actor, self.character))
        return bool(re.search(rf"(?<![\w'-]){actor}\s+as\s+{character}(?![\w'-])", text))


def _name_pattern(value: str) -> str:
    # The retrieval text is accent-folded. MAL's long vowels (Kyouko, Kouki)
    # can be written as macrons (Kyōko, Kōki) in the independent ANN credit.
    plain = _fold(value)
    return re.escape(plain).replace("ou", "o(?:u)?").replace("uu", "u(?:u)?")


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return unicodedata.normalize("NFC", re.sub(r"([a-z])[\u0300-\u036f]+", r"\1", decomposed))


def _plain_cast_text(text: str) -> str:
    plain = re.sub(r"\[([^\]\n]+)\]\(https?://[^()\s]+\)", r"\1", text)
    return _fold(re.sub(r"<br\s*/?>", "\n", plain, flags=re.I).replace("_as_", "as").replace("**", ""))


def verified_cast_attribution(url: str, table: str, passage: str) -> tuple[str, str, str] | None:
    """Recover an exact full row or a complete actor/character pair unique to one language."""
    if not _mal_characters_url(url) or not passage:
        return None
    matches = set()
    for row in table.splitlines():
        language, separator, entry = row.partition(" voice actor: ")
        if not separator or language not in _CAST_LANGUAGES or passage not in (row, entry):
            continue
        actor, role_marker, character = entry.partition(" as ")
        if role_marker and actor and character:
            matches.add((actor, f"{language} voice actor", character))
    return matches.pop() if len(matches) == 1 else None


def cited_cast_pair(actor: str, character: str, references: Sequence["EvidenceChunk"], edition_titles: frozenset[str]) -> bool:
    """Require the cited independent passage to connect this actor with this character."""
    credit = CastSearchCredit(_given_name_first(actor), _given_name_first(character), "", edition_titles)
    person = _name_pattern(credit.actor)
    role = _name_pattern(credit.character)
    for reference in references:
        plain = _plain_cast_text(reference.text)
        if reference.source_id == "ann_encyclopedia":
            if credit.matches_ann_cast(plain, reference.title):
                return True
            continue
        if re.search(rf"(?<!\w){person}\s+(?:as|voice[sd]|portrays?|plays?)\s+{role}(?!\w)", plain):
            return True
        if re.search(rf"(?<!\w){role}\s+(?:(?:is|was)\s+)?(?:voiced|played|portrayed)\s+by\s+{person}(?!\w)", plain):
            return True
        # A coordinated pair can share the last name, e.g. "A and B reprised
        # their roles as Edward and Alphonse Elric, respectively".
        for match in re.finditer(r"([^.!?\n]+?)\s+and\s+([^.!?\n,]+?)\s+(?:reprised their roles as|voiced|portrayed|played)\s+([^,.!?:\n]+?)\s+and\s+([^,.!?:\n]+?),?\s+respectively\b", plain):
            first_actor, second_actor, first_role, second_role = match.groups()
            shared_family = second_role.rpartition(" ")[2]
            if ((re.search(rf"(?<!\w){person}$", first_actor) and
                 any(re.fullmatch(role, name) for name in (first_role, f"{first_role} {shared_family}")))
                    or (re.fullmatch(person, second_actor) and re.fullmatch(role, second_role))):
                return True
    return False


def mal_cast_search_credits(url: str, title: str, body: str) -> tuple[CastSearchCredit, ...]:
    """Select credits from multiple characters for a bounded dictionary search."""
    if not _mal_characters_url(url):
        return ()
    headline = title.partition(" - Characters & Staff")[0].strip()
    main, _, alternate = headline.partition(" (")
    titles = {main.casefold(), headline.casefold()}
    if alternate.endswith(")") and not re.fullmatch(r"(?:TV|OVA|ONA|Movie)\s+\d{4}\)", alternate):
        titles.add(re.sub(r",\s*(?:TV|OVA|ONA|Movie)\s+\d{4}$", "", alternate[:-1]).casefold())
    heading = ""
    groups: dict[str, list[CastSearchCredit]] = {}
    for line in body.splitlines():
        if line.startswith("# "):
            titles.add(line[2:].strip("* ").casefold())
        elif line.startswith("## "):
            heading = line[3:]
        elif " voice actor: " in line and heading:
            language, _, entry = line.partition(" voice actor: ")
            actor, sep, character = entry.partition(" as ")
            if sep and character == heading and language in _CAST_LANGUAGES:
                row = CastSearchCredit(_given_name_first(actor), _given_name_first(character), language, frozenset(titles))
                groups.setdefault(character, []).append(row)
    # The reference dictionary prioritizes the original Japanese cast. Take
    # multiple characters before additional language versions of any one role.
    for group in groups.values():
        group.sort(key=lambda row: row.language != "Japanese")
    rows = [row for column in zip_longest(*groups.values()) for row in column if row]
    return tuple(rows[:6])

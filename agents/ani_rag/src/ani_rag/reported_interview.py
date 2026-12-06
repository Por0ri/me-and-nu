"""Identify directly attributed quotations in an interview written as prose."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ReportedTurn:
    edition: str
    role: str
    speaker: str
    passage: str
    context: str


_INTERVIEW = re.compile(r"\b(?:sat down with|spoke with|interviewed)\b", re.I)
_WORK = r"(?:_([^_\n]{2,140})_|\*([^*\n]{2,140})\*)"
_EDITION = re.compile(_WORK + r"['’]s (?:staff|team|creators|director)\b|"
                      r"(?:staff of|work on|discuss|about)\s+" + _WORK, re.I)
_WORD = r"[A-ZÀ-Þ][\w’'-]*"
_CREDIT = re.compile(
    r"(?<![\w-])(?P<role>(?i:director|scriptwriter|producer|composer))\s+"
    rf"(?:\[(?P<link>{_WORD}(?: {_WORD}){{1,3}})\]\(https?://[^()\s]+\)|"
    rf"(?P<plain>{_WORD}(?: {_WORD}){{1,3}})(?=\s*(?:[,.;]|and\b|to\b|about\b)))",
)
_QUOTE = re.compile(r'“([^“”"\n]{16,850})”|"([^“”"\n]{16,850})"')
_VERB = r"(?:said|says|added|recalled|explained|began|continued|concluded|responded)"


def reported_interview_turns(body: str) -> tuple[ReportedTurn, ...]:
    """A printed role and unique surname tie each quote to an introduced participant."""
    paragraphs = re.split(r"\n\s*\n", body)
    for index, lead in enumerate(paragraphs):
        interview = _INTERVIEW.search(lead)
        if not interview:
            continue
        editions = _EDITION.findall(lead[interview.end():])
        if len(editions) != 1 or len(re.findall(_WORK, lead[interview.end():])) != 1:
            continue
        edition = next(value for value in editions[0] if value)
        participants = {
            (m["role"].lower(), m["link"] or m["plain"]) for m in _CREDIT.finditer(lead, interview.end())
            if not re.search(r"\b(?:assistant|episode|unit|art|animation|sound|associate|executive)\s+$",
                             lead[:m.start()], re.I)
        }
        if participants:
            break
    else:
        return ()

    # Read only editorial paragraphs following the introduction. A second roster,
    # related article or comment section must not inherit the first roster.
    turns = []
    for paragraph in paragraphs[index + 1:]:
        if ((_INTERVIEW.search(paragraph) and _EDITION.search(paragraph)) or re.match(
            r"^(?:#{1,6}\s*|\*\*)?(?:comments|related articles|also on|discussion)\b", paragraph.strip(), re.I
        )):
            break
        for quote in _QUOTE.finditer(paragraph):
            passage = quote[1] or quote[2]
            if len(set(re.findall(r"\w+", passage.casefold()))) < 6:
                continue
            before, after = paragraph[:quote.start()], paragraph[quote.end():]
            if (re.search(rf"\b{_VERB}\s*[:,]\s*$", before, re.I)
                    and re.match(rf"^\s*,?\s*(?:[\w’'-]+\s+){{1,5}}{_VERB}\b", after, re.I)):
                continue  # Two possible attribution clauses, including an unlisted person.
            matches = []
            for role, speaker in participants:
                surname = speaker.split()[-1]
                names = [rf"(?:{role}\s+)?{re.escape(speaker)}"]
                if sum(other.split()[-1].casefold() == surname.casefold() for _, other in participants) == 1:
                    names.append(rf"{role}\s+{re.escape(surname)}")
                label = rf"\b(?:{'|'.join(names)})\s+{_VERB}\b"
                left = re.search(label + r"\s*[:,]\s*$", before, re.I)
                right = re.match(r"^\s*,?\s*" + label, after, re.I)
                if left or right:
                    context = paragraph[left.start() if left else quote.start():
                                        quote.end() + (right.end() if right else 0)]
                    matches.append(ReportedTurn(edition, role, speaker, passage, context))
            if len(matches) == 1:
                turns.append(matches[0])
    return tuple(turns)

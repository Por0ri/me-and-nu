"""Read an explicitly addressed answer from a credited magazine interview translation."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit


_NAME = r"[A-Z][\w’'-]+(?: [A-Z][\w’'-]+){1,3}"
_HEADING = re.compile(
    rf"(?P<work>.+?) Interview\s*[-–—]\s*(?P<role>Director|Producer) (?P<speaker>{_NAME}),\s*"
    r"(?P<issue>[^\n]{3,100}?)\s+[-–—]\s+Sakuga Blog", re.ASCII)
_CREDIT = re.compile(
    r"^_?Translated by \[(?P<translator>[^\]\n]+)\]\(https?://[^\s)]+\),\s*"
    r"originally published in \[(?P<issue>[^\]\n]+)\]\((?P<url>https://[^\s)]+)\)\.?_?$", re.I | re.M)
_TURN = re.compile(
    r"^(?P<prompt>\*\*[─—–](?:\*\*[ \t]*\*\*)?[^\n]+?\*\*)[ \t]*\n[ \t]*\n"
    r"(?P<answer>[^\n]+)", re.M)
_LABEL = re.compile(rf"^(?:\*\*)?(?:{_NAME}|[A-Z][a-z]+|Editor|Interviewer|Q|A)\s*[:：]", re.M)
_BOOK_HEADING = re.compile(rf"(?P<work>[^:\n]+): (?P<role>Director|Producer) (?P<speaker>{_NAME}) Interview [-–—] Sakuga Blog")


@dataclass(frozen=True)
class TranslatedAnswer:
    work: str
    speaker: str
    role: str
    credit_passage: str
    question: str
    context: str
    passage: str
    translator: str | None
    issue: str
    issue_url: str | None
    film_titles: tuple[str, ...] = ()

    @property
    def translation_credit(self) -> dict[str, str]:
        credit = {"original_publication": self.issue}
        if self.translator:
            credit["translator"] = self.translator
        if self.issue_url:
            credit["original_publication_url"] = self.issue_url
        return credit


def _first_person_passage(answer: str) -> str | None:
    # Use one complete sentence in the guest's voice, never dialogue quoted later in their reply.
    first = re.match(r".+?[.!?](?=\s|$)", answer)
    if not first:
        return None
    passage = first[0]
    if (len(passage.split()) < 6 or not re.search(r"\b(?:I|we|my|our)\b", passage, re.I)
            or re.search(r'["“”«»]|\b(?:editor|reporter|translator)\b', passage, re.I)):
        return None
    return passage


def _making_book_turn(title: str, preface: str, transcript: str) -> TranslatedAnswer | None:
    """A named, single-guest film interview whose source is identified after its Q&A."""
    heading = _BOOK_HEADING.fullmatch(title.strip())
    if not heading:
        return None
    work, speaker, role = heading["work"], heading["speaker"], heading["role"].lower()
    guest = rf"^###\s+{re.escape(work)} {role.title()} Interview\s*\n\s*^\*\*{re.escape(speaker)}\*\*\s*$"
    lead = preface.partition("###")[0]
    relation = re.search(rf"\bits (?P<credit>{role} {re.escape(speaker)})(?=[.,!?])", lead, re.I)
    aliases = re.search(rf"_{re.escape(work)}_\s*/\s*_(?P<alias>[^_\n]{{1,120}})_\s+creator interviews\b", lead, re.I)
    identified = re.search(guest, preface, re.M)
    if (not identified or not relation or not aliases
            or not re.search(r"\b(?:film|movie)\b", lead, re.I)
            or re.search(r"\b(?:roundtable|panelists?|joined by|joint interview|also interviewed)\b", lead, re.I)):
        return None
    if any(not re.fullmatch(r"(?:\[)?!\[[^\]]*\]\(https?://[^)\s]+\)(?:\]\(https?://[^)\s]+\))?", line.strip())
           for line in preface[identified.end():].splitlines() if line.strip()):
        return None  # A second byline or guest makes unlabelled answers ambiguous.
    source = re.fullmatch(
        rf"(?s)(?P<qa>.+?)\n\s*\*\*Source:\s*(?P<book>{re.escape(work)} Making Book)"
        r"(?:, which is (?:sadly )?no longer officially available)?\.\*\*\s*", transcript,
    )
    if not source:
        return None
    qa = source["qa"].strip()
    # This format prints the guest once over the whole transcript. Accept only
    # the first answer and never infer a speaker if another turn is labelled.
    if _LABEL.search(qa) or re.search(r"(?m)^\s*(?:#{1,6} |\*\*[^*\n]+\*\*\s*$)", qa):
        return None
    turn = re.match(r"(?P<question>[–—─]\s*\*\*[^\n]+\*\*)[ \t]*\n\s*\n(?P<answer>[^\n]+)", qa)
    if not turn or len(turn[0]) > 1200:
        return None
    question = turn["question"].replace("**", "").replace("_", "").lstrip("–—─ ").strip()
    if not (question.endswith("?") or re.search(r"\bplease tell us (?:how|what|why)\b", question, re.I)):
        return None
    passage = _first_person_passage(turn["answer"])
    if not passage:
        return None
    return TranslatedAnswer(work, speaker, role, relation["credit"], question, turn[0], passage,
                            None, source["book"], None, (work, aliases["alias"]))


def translated_interview_turn(title: str, url: str, body: str) -> TranslatedAnswer | None:
    """A cited translation can establish the named guest's words in this turn only."""
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc.casefold() != "blog.sakugabooru.com"
            or not re.fullmatch(r"/\d{4}/\d{2}/\d{2}/[a-z\d-]*interview[a-z\d-]*/?", parsed.path)):
        return None
    # This publisher separates its introduction/translation credit from the transcript.
    sections = re.split(r"(?m)^\s*\* \* \*\s*$", body, maxsplit=2)
    if len(sections) < 2:
        return None
    preface, transcript = sections[:2]
    heading = _HEADING.fullmatch(title.strip())
    if heading is None:
        return _making_book_turn(title, preface, transcript)
    credit = _CREDIT.search(preface)
    speaker, role, work = heading["speaker"], heading["role"].lower(), heading["work"]
    relation = re.search(rf"\binterview with (?:its |the )?(?P<credit>{role} {re.escape(speaker)})\s*[,.;]",
                         preface, re.I)
    if not credit or credit["issue"].casefold() != heading["issue"].casefold() or not relation:
        return None
    if re.search(r"\b(?:roundtable|panelists?|joined by|joint interview|also interviewed)\b", preface, re.I) or re.match(
        r"\s*(?:and|as well as|along with|together with)\b", preface[relation.end():], re.I,
    ):
        return None
    # Footer/comments and embedded video-player UI are never interview turns.
    transcript = re.split(r"(?im)^(?:#{1,6}\s*)?(?:\d+ comments?|comments|leave a reply|related posts)\s*$",
                          transcript, maxsplit=1)[0]
    turns = list(_TURN.finditer(transcript))
    labels = (line for line in transcript.splitlines() if _LABEL.match(line))
    if not turns or any(not re.fullmatch(r"Loaded: \d+%", line) for line in labels):
        return None
    surname = re.escape(speaker.split()[-1])
    addressed = re.compile(rf",\s*(?:{role}\s+{surname}|{re.escape(speaker)})\s*[,?.!]", re.I)
    for turn in turns:
        question = turn["prompt"].replace("**", "").lstrip("─—– \t\xa0").strip()
        answer = turn["answer"].strip()
        if (not question.endswith("?") or not addressed.search(question) or len(turn[0]) > 1200
                or not answer or not answer[0].isalpha()):
            continue
        passage = _first_person_passage(answer)
        if not passage:
            continue
        return TranslatedAnswer(work, speaker, role, relation["credit"], question, turn[0], passage,
                                credit["translator"], credit["issue"], credit["url"])
    return None


def translated_interview_subject(title: str, url: str, body: str) -> str | None:
    turn = translated_interview_turn(title, url, body)
    if turn is None:
        return None
    if turn.film_titles:
        return turn.work
    # A title and the opening sentence must independently identify the interview.
    lead = body.partition("* * *")[0]
    subject = re.escape(turn.work)
    if re.search(rf"(?<!\w){subject}(?!\w)[^.?!\n]{{0,130}}\binterview with its {re.escape(turn.role)} {re.escape(turn.speaker)}\b", lead, re.I):
        return turn.work
    return None

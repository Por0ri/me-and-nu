"""Bind an unlabelled answer on Crunchyroll News to its named, sole interviewee."""

from dataclasses import dataclass
import re
from urllib.parse import urlsplit


def is_editorial_interview_url(url: str) -> bool:
    page = urlsplit(url)
    return (page.scheme == "https" and page.netloc.lower() in {"crunchyroll.com", "www.crunchyroll.com"}
            and bool(re.fullmatch(r"/(?:[a-z]{2}(?:-[a-z]{2})?/)?news/interviews/\d{4}/\d{1,2}/\d{1,2}/[\w-]+/?",
                                  page.path, re.I)))


@dataclass(frozen=True)
class DirectorAnswer:
    work: str
    speaker: str
    credit: str
    question: str
    answer: str


def director_answer(title: str, url: str, body: str) -> DirectorAnswer | None:
    if not is_editorial_interview_url(url):
        return None
    heading = title.removesuffix(" - Crunchyroll News").strip()
    label = re.fullmatch(r"INTERVIEW:\s*(.+?)\s+((?:Director|director) ([A-Z][\w'-]+(?: [A-Z][\w'-]+){1,3}))", heading)
    if not label:
        return None
    work, credit, speaker = label.groups()
    # The title alone cannot establish who speaks in an unlabelled answer.
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    try:
        start = paragraphs.index("# " + heading)
    except ValueError:
        return None
    first_question = next((i for i in range(start + 1, len(paragraphs))
                           if paragraphs[i].startswith("**") and "?" in paragraphs[i]), None)
    if first_question is None:
        return None
    intro = " ".join(paragraphs[start + 1:first_question])
    guest = rf"\binterview {re.escape(speaker)}, (?:the )?director of (?:the (?:anime|series)|{re.escape(work)})[.!]"
    if not re.search(guest, intro, re.I) or re.search(
        r"\b(?:joined (?:us|the interview)|also (?:spoke|talked|interviewed)|along with|panelists?)\b", intro, re.I,
    ):
        return None
    transcript = []
    for p in paragraphs[first_question:]:
        if p.startswith(("## ", "---", r"\-\-\-")):
            break
        if re.match(r"^(?:\*\*)?[A-Z][\w. '-]{0,60}:\s*(?:\*\*)?\s*\S", p):
            return None  # A labelled panel or a change of speaker.
        transcript.append(p)
    eligible = []
    for question, answer in zip(transcript, transcript[1:]):
        if (not question.startswith("**") or not question.endswith("**") or "?" not in question
                or answer.startswith(("*", "_", "!", "[", ">", "#", '"', "“"))
                or "\n" in answer or not 60 <= len(answer) <= 800
                or not re.search(r"\b(?:I|we)\b", answer)
                or not re.search(r"\b(?:animat\w*|produc\w*|project|scenes?)\b", question, re.I)):
            continue
        # Prefer answers describing a production decision over general reactions.
        specific = bool(re.search(r"\b(?:consult\w*|design\w*|storyboard\w*|record\w*|draw\w*|planned|decided)\b",
                                  answer, re.I))
        eligible.append((specific, DirectorAnswer(work, speaker, credit, question, answer)))
    return max(eligible, key=lambda item: item[0])[1] if eligible else None


def director_credit_matches(text: str, title: str, url: str, work: str, speaker: str) -> bool:
    if not re.fullmatch(r"https://(?:www\.)?animenewsnetwork\.com/encyclopedia/anime\.php\?id=\d+", url):
        return False
    edition = re.fullmatch(r"(.+?) \(TV(?: \d{4})?\)(?: - Anime News Network)?", title, re.I)
    if not edition or edition[1].casefold() != work.casefold():
        return False
    # Only the series director's own cell; episode directors and linked news headlines are common nearby.
    row = r"(?:^|\||<br\s*/?>)\s*\*\*Director\*\*:\s*\[([^\]\n]+)\]\(https://(?:www\.)?animenewsnetwork\.com/encyclopedia/people\.php\?id=\d+\)(?=\s*(?:<br\s*/?>|\||$))"
    def key(name: str) -> tuple[str, str]:
        given, _, family = name.casefold().rpartition(" ")
        return re.sub(r"[ -]", "", given), family
    return any(key(name) == key(speaker) for name in re.findall(row, text, re.I | re.M))

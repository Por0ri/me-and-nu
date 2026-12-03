"""Build the public event dateline from the original article's schedule."""

from datetime import date
import re
from urllib.parse import urlsplit

from ani_menu_agent.models import ContentPackage, Fact
from ani_menu_agent.period_schedule import primary_source_schedule


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _dates_text(start: date | None, end: date | None) -> str:
    if start and end:
        if end < start:
            return ""
        if start == end:
            return start.strftime("%m.%d")
        fmt = "%Y.%m.%d" if start.year != end.year else "%m.%d"
        return f"{start:{fmt}}–{end:{fmt}}"
    if start:
        return f"{start:%m.%d}부터"
    return f"{end:%m.%d}까지" if end else ""


def _venue(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if (not value or len(value) > 40
            or re.search(r"[\n/;|]|추후|미정|공지\s*대기|미확인|未定|未発表|TBD", value, re.I)):
        return ""
    return value


def _recal_schedule(fact: Fact, package: ContentPackage) -> str:
    # The map is series-wide on multi-stop pages. Only its single-schedule
    # version identifies one venue for the date pair above it.
    text = fact.statement
    match = re.search(r"이 행사 일정\s*(\d+)\s*건", text)
    if not match or match[1] != "1":
        return ""
    main = text[:match.start()]
    match = re.search(
        r"행사 일정\s*(20\d{2})\s*회차[^\n]*\n"
        r"\s*(\d{1,2})\.(\d{1,2}).{0,90}?(\d{1,2})\.(\d{1,2})[^\n]*\n"
        r"\s*장소\s*·\s*가는 길\s*(.{1,60}?)(?:\d{2}\.\d{3,}|\n|$)",
        main,
    )
    if not match:
        return ""
    year, month1, day1, month2, day2 = map(int, match.groups()[:5])
    try:
        start = date(year, month1, day1)
        end = date(year + ((month2, day2) < (month1, day1)), month2, day2)
    except ValueError:
        return ""
    if start != _day(package.event_start) or end != _day(package.event_end):
        return ""
    return " · ".join(filter(None, (_venue(match[6]), _dates_text(start, end))))


def invitation_dateline(package: ContentPackage) -> tuple[str, list[str]]:
    """Only pair a venue and a date range witnessed in the same schedule row."""
    if package.content_type != "event" or not package.sources:
        return "", []
    primary = package.sources[0]
    facts = [fact for fact in package.facts if primary.id in fact.source_ids]
    primary_dates = primary_source_schedule(package, "event")
    start, end = (_day(primary_dates.get(k)) for k in ("event_start", "event_end"))
    venues: dict[str, str] = {}
    paired: dict[tuple[str, date | None, date | None], str] = {}
    for fact in facts:
        if (fact.fact_type == "source_page_capture" and urlsplit(str(primary.url)).hostname == "recal.kr"):
            if line := _recal_schedule(fact, package):
                return line, [fact.id]
        if not fact.verified or fact.fact_type not in {
            "event", "event_date", "event_schedule", "event_period", "event_venue", "event_location", "venue", "location"
        }:
            continue
        details = fact.details
        venue = _venue(details.get("venue_name") or details.get("venue") or details.get("location"))
        if not venue or not str(details.get("source_quote") or "").strip():
            continue
        venues[venue] = fact.id
        a, b = (_day(details.get(k)) for k in ("event_start", "event_end"))
        if a or b:
            paired[venue, a, b] = fact.id
    if len(venues) > 1 or len(paired) > 1:
        return "", []  # Per-stop schedules belong on their own cards.
    if paired:
        (venue, a, b), fact_id = next(iter(paired.items()))
        if ((start and a and start != a) or (end and b and end != b)):
            return "", []
        dates = _dates_text(a, b)
        if dates:
            return f"{venue} · {dates}", [fact_id]
    if dates := _dates_text(start, end):
        # primary_source_schedule reads the typed dates before its legacy page capture.
        evidence = next((f for f in facts if f.fact_type == "source_schedule"), None)
        if evidence is None:
            evidence = next((f for f in facts if f.fact_type == "source_page_capture"), None)
        return dates, [evidence.id] if evidence else []
    if venues:
        venue, fact_id = next(iter(venues.items()))
        return venue, [fact_id]
    return "", []

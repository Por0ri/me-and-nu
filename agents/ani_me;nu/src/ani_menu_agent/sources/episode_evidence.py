"""Recover an episode notice from a registered publisher's season-specific page."""

import hashlib
import logging
import re
import unicodedata
from decimal import Decimal
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ani_menu_agent.models import Fact, ImageAsset, SourceEvidence
from ani_menu_agent.period_copy import reported_terms
from ani_menu_agent.period_story_panels import episode_numbers, season_numbers
from ani_menu_agent.sources import page_collector
from ani_menu_agent.work_catalog import load_work_entries

log = logging.getLogger(__name__)
TITLE_FIELDS = ("title_native", "title_ko", "title_english", "title_romaji")
MAX_LOOKUPS = 4
_RANGE = re.compile(r"(?:episodes?\s*#?\s*\d+\s*[-–〜~～/]\s*\d+|\d+\s*[-–〜~～/・]\s*\d+\s*[話화])", re.I)
_SYNOPSIS = re.compile(
    r"(?:^|\n)[ \t]*(?:【(?:あらすじ|予告)】|(?:あらすじ|회차 줄거리|줄거리|(?:Episode )?Synopsis)"
    r"[ \t]*(?:[:：]|\n))[ \t\r\n]*([^\n]+)", re.I,
)


def _key(value):
    title = unicodedata.normalize("NFKC", value).casefold()
    title = re.sub(r"\b(\d+)(?:st|nd|rd|th)\s+season\b", r"season \1", title)
    return "".join(ch for ch in title if ch.isalnum())


def _titles(row):
    return [row[field] for field in TITLE_FIELDS if row.get(field)]


def _official_url(url, source):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.netloc.lower() == urlsplit(str(source.url)).netloc.lower()
            and not parsed.username and not parsed.password)


def _matching_page(title, aliases, season, episode, *, url="", first_season=False):
    title = unicodedata.normalize("NFKC", title)
    numbers = episode_numbers(title)
    first_route = bool(re.search(r"/(?:story|episodes?)/(?:1st|season[-_]?1)/", urlsplit(url).path, re.I))
    if first_season and first_route and not numbers:
        numbers = {Decimal(n) for n in re.findall(r"#\s*(\d+(?:\.\d+)?)", title)}
    if first_season and not (first_route or season_numbers(title) == {1}):
        return False
    return (numbers == {episode} and not _RANGE.search(title) and not re.search(r"通算|累計|총\s*회차", title)
            and (not season_numbers(title) or season_numbers(title) == season)
            and any(_key(alias) in _key(title) for alias in aliases))


def _aliases(entry, entries):
    siblings = [_key(t) for row in entries if row["anilist_id"] != entry["anilist_id"] for t in _titles(row)]
    unique = [t for t in _titles(entry) if _key(t) not in siblings]
    specific = [t for t in unique if not any(_key(t) in name for name in siblings)]
    return (specific, False) if specific else (unique, True)


def _episode_key(entry, number):
    return f"official-episode:{entry['anilist_id']}:{format(number.normalize(), 'f')}"


def official_episode_signal(capture):
    """Index a usable captured page by the exact catalog season and episode."""
    title = unicodedata.normalize("NFKC", capture.get("title") or "")
    numbers = episode_numbers(title)
    if not numbers and "/story/1st/" in str(capture.get("url", "")):
        numbers = {Decimal(n) for n in re.findall(r"#\s*(\d+(?:\.\d+)?)", title)}
    works = capture.get("menu_work_ids") or []
    if len(works) != 1 or len(numbers) != 1:
        return None
    from ani_menu_agent.sources.registry import load_source_registry

    source = next((s for s in load_source_registry().sources if s.id == capture.get("source_id")
                   and s.role == "primary" and s.status == "active" and "news" in s.content_types
                   and s.collection == "html"), None)
    if not source or not _official_url(str(capture.get("url") or ""), source):
        return None
    number = numbers.pop()
    entries = [row for row in load_work_entries() if row["menu_work_id"] == works[0]]
    found = []
    for entry in entries:
        aliases, first = _aliases(entry, entries)
        season = set().union(*(season_numbers(t) for t in _titles(entry))) or {1}
        if _matching_page(title, aliases, season, number, url=str(capture["url"]), first_season=first):
            found.append(entry)
    excerpt = _excerpt(capture)
    if len(found) != 1 or not excerpt or episode_numbers(capture.get("main_text") or capture.get("text") or "") - {number}:
        return None
    version = hashlib.sha256(f"{capture['url']}\n{excerpt}".encode()).hexdigest()
    return _episode_key(found[0], number), version


def _excerpt(row):
    text = str(row.get("main_text") or row.get("text") or "")
    match = _SYNOPSIS.search(text)
    excerpt = str(row.get("episode_synopsis") or (match[1] if match else "")).strip()
    if not (15 <= len(excerpt) <= 2000) or re.search(r"https?://|©|Copyright|あらすじを公開|あらすじはこちら", excerpt, re.I):
        return ""
    # Quote one intact opening sentence. Do not take later plot developments.
    sentence = re.split(r"(?<=[。！？])|(?<=[.!?])\s+", excerpt, maxsplit=1)[0].strip()
    return sentence if 10 <= len(sentence) <= 800 else ""


def _episode_stills(package, row, source, fact, episode, season):
    if row.get("image_exclusions") or row.get("redistribution_notice"):
        return
    known = {str(image.url) for image in package.images}
    hosts = {host.lower() for host in source.allowed_asset_hosts} | {urlsplit(str(source.url)).hostname}
    for url in (row.get("image_urls") or [])[:20]:
        parsed = urlsplit(url)
        caption = (row.get("image_alt_text") or {}).get(url, "")
        kind = (row.get("image_asset_kinds") or {}).get(url)
        original_page = (row.get("image_source_pages") or {}).get(url, row["url"])
        if (url in known or parsed.scheme != "https" or parsed.hostname not in hosts
                or original_page != row["url"] or parsed.username or parsed.password
                or not (kind == "scene_still" or re.search(r"先行カット|場面写真|선행\s*컷|episode still", caption, re.I))
                or episode_numbers(caption) - {episode} or season_numbers(caption) - season):
            continue
        package.images.append(ImageAsset(
            id=f"{source.id}-{hashlib.sha1(url.encode()).hexdigest()[:14]}", url=url, source_url=original_page,
            asset_kind="scene_still", official=True, rights_status="needs_review", source_caption=caption,
            source_description=caption, menu_work_ids=package.menu_work_ids, related_fact_ids=[fact.id],
        ))
        known.add(url)


def enrich_episode_notice(package, repository, sources, *, stop_requested, allow_fetch=True):
    """Attach one attributed synopsis, preferring saved pages over bounded site navigation."""
    terms = reported_terms(package)
    notice = next((term for term in terms if term["term"] == "episode_release"), None)
    if not notice or not notice["feed_entry_guid"] or len(package.menu_work_ids) != 1:
        return {}
    work_id = package.menu_work_ids[0]
    entries = [row for row in load_work_entries() if row["menu_work_id"] == work_id]
    matches = [row for row in entries if _key(notice["series"]) in {_key(t) for t in _titles(row)}]
    if len(matches) != 1:
        return {"outcome": "ambiguous_season", "official_page_reads": 0}
    entry = matches[0]
    season = season_numbers(notice["series"]) or {1}
    # A franchise title shared with other catalog entries cannot identify a later season.
    aliases, first = _aliases(entry, entries)
    if not aliases:
        return {"outcome": "ambiguous_season", "official_page_reads": 0}
    episode = Decimal(notice["episode"])
    official = {s.id: s for s in sources if s.status == "active" and s.role == "primary"
                and s.collection == "html" and "news" in s.content_types}
    # Discovery labels select links to inspect. Only a matching fetched article can supply a fact.
    claimed_ids = {s.id: str(s.url) for s in package.sources}
    stats = {"outcome": "no_matching_evidence", "official_page_reads": 0, "anilist_id": entry["anilist_id"]}
    key = _episode_key(entry, episode)
    version, indexed_page = repository.indexed_episode_page(key)
    stats["wait_key"] = f"{key}:{version}"

    def accept(row, origin):
        source = official.get(row.get("source_id"))
        url = str(row.get("url") or "")
        if (not source or not _official_url(url, source) or claimed_ids.get(source.id, url) != url
                or (row.get("menu_work_ids") and row["menu_work_ids"] != [work_id])
                or not _matching_page(row.get("title", ""), aliases, season, episode, url=url, first_season=first)):
            return False
        text = row.get("main_text") or row.get("text") or ""
        # Season indexes and multi-episode announcements cannot anchor a synopsis.
        if episode_numbers(unicodedata.normalize("NFKC", text)) - {episode}:
            return False
        quote = _excerpt(row)
        if not quote:
            return False
        if source.id not in claimed_ids:
            package.sources.append(SourceEvidence(
                id=source.id, title=row["title"], url=url, publisher=source.name, is_official=True,
                role="primary", region=source.region, checked_at=row.get("fetched_at"),
                allowed_asset_hosts=source.allowed_asset_hosts,
            ))
        fact = Fact(id=f"{package.request_id}-official-episode", fact_type="episode_synopsis",
                    source_ids=[source.id], statement=quote, verified=False,
                    details={"verification_status": "official_episode_excerpt", "source_quote": quote,
                             "source_url": url, "feed_entry_guid": notice["feed_entry_guid"],
                             "anilist_id": entry["anilist_id"], "episode": notice["episode"]})
        package.facts = [old for old in package.facts if old.id != fact.id] + [fact]
        _episode_stills(package, row, source, fact, episode, season)
        stats.update(outcome=origin, source_url=url)
        if origin == "fetched_page":
            version = hashlib.sha256(f"{url}\n{quote}".encode()).hexdigest()
            repository.record_episode_evidence(key, version, {**row, "episode_synopsis": quote,
                                                              "menu_work_ids": [work_id]})
        return True

    if indexed_page and accept(indexed_page, "stored_page"):
        return stats
    for row in repository.episode_source_records(aliases, "official_page_capture"):
        if accept(row, "stored_page"):
            return stats
    if not allow_fetch:
        return stats

    seen = set()

    def read(source, url, *, listing=False):
        if stop_requested():
            raise InterruptedError("Crawler stop requested")
        if url in seen or stats["official_page_reads"] >= MAX_LOOKUPS or not _official_url(url, source):
            return []
        seen.add(url)
        stats["official_page_reads"] += 1
        try:
            if listing:
                html, final = page_collector._get_html(url, source, 10)
                if not _official_url(final, source):
                    return []
                soup = BeautifulSoup(html, "html.parser")
                links = []
                indexes = []
                for a in soup.select("a[href]"):
                    target = urldefrag(urljoin(final, a["href"])).url
                    if target in seen or not _official_url(target, source):
                        continue
                    label = unicodedata.normalize("NFKC", a.get_text(" ", strip=True))
                    path = urlsplit(target).path
                    if (episode_numbers(label) == {episode} or
                            (first and re.search(r"/story/(?:1st|season[-_]?1)/", path)
                             and re.match(rf"^#\s*0*{re.escape(str(episode))}(?![\d.])", label))):
                        links.append((target, False))
                    elif re.fullmatch(r"/(?:story|episodes?)/?", path, re.I):
                        indexes.append((target, True))
                    elif len(season) == 1 and re.fullmatch(
                        rf"/(?:story|episodes?)/(?:{next(iter(season))}(?:st|nd|rd|th)|season[-_]?{next(iter(season))})/?", path, re.I
                    ):
                        indexes.insert(0, (target, True))
                return list(dict.fromkeys(links + indexes))
            page = page_collector.collect_official_page(
                source, url, timeout=10, content_type="news", expand_related_pages=False,
                max_cta_detail_pages=0, review_ambiguous_links=False,
            )
            accept(page.model_dump(mode="json"), "fetched_page")
        except (ValueError, httpx.HTTPError) as exc:
            if isinstance(exc, httpx.RequestError) or (
                isinstance(exc, httpx.HTTPStatusError)
                and (exc.response.status_code == 429 or exc.response.status_code >= 500)
            ):
                stats["temporary_error"] = True
            log.info("Episode source lookup failed for %s (%s)", source.id, type(exc).__name__)
        return []

    for lead in repository.episode_source_records(aliases, "discovery_candidate"):
        source = official.get(lead.get("source_id"))
        if source and _matching_page(lead.get("title", ""), aliases, season, episode,
                                     url=str(lead.get("url") or ""), first_season=first):
            read(source, str(lead.get("url") or ""))
        if stats["outcome"] == "fetched_page" or stats["official_page_reads"] >= MAX_LOOKUPS:
            return stats
    family_titles = {_key(t) for row in entries for t in _titles(row)}
    for source in official.values():
        if any(_key(t) in family_titles for t in (source.work_title_original, source.work_title_ko) if t):
            links = read(source, str(source.url), listing=True)
            while links and stats["official_page_reads"] < MAX_LOOKUPS:
                url, listing = links.pop(0)
                links = read(source, url, listing=listing) + links
                if stats["outcome"] == "fetched_page":
                    return stats
            if stats["official_page_reads"] >= MAX_LOOKUPS:
                break
    return stats

"""Read public edition-specific evidence in catalog order. No model, vector or queue clients."""
from __future__ import annotations

import argparse
import asyncio
import csv
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ani_rag.models import CollectionMethod, EvidenceDocument, EvidenceExcerpt, EvidenceType, RagContentType, WorkLinkStatus
from ani_rag.profiles import validate_document_profile
from ani_rag.retrieval import chunk_document
from ani_rag.settings import load_source_registry, require_source_url
from ani_rag.storage.sqlite_core import SQLiteRagStore

ANN = "ann_encyclopedia"
KITSU = "kitsu_anime_catalog"
WIKI = "wikidata_character_catalog"
ROUTE = "direct_edition_details_v1"


def key(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def names(row):
    return {key(row[field]) for field in ("title_english", "title_native", "title_romaji", "title_ko") if row[field]}


def primary_edition(work, entries):
    candidates = [e for e in entries if e["year"].isdigit() and names(e) & names(work)]
    if not candidates:
        return work
    candidate = min(candidates, key=lambda e: (e["format"] not in ("TV", "TV_SHORT"),
                                               key(e["title_english"]) != key(work["title_english"]), int(e["year"])))
    return {**work, **{k:v for k,v in candidate.items() if v}, "first_year":candidate["year"]}


def ann_title(title):
    title = re.split(r"\s+- Anime News Network", title)[0].removesuffix(" [Episode titles]")
    return re.sub(r"\s+\((?:TV|movie|OAV|ONA|special)\)$", "", title, flags=re.I)


class DirectRead:
    def __init__(self):
        self.sources = {s.source_id: s for s in load_source_registry().sources
                        if s.source_id in (ANN, KITSU, WIKI) and s.status.value == "approved"}
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["User-Agent"] = "menu-reference/1.0 (anime edition references)"
        self.last = {}
        self.cooldown = {}

    def get(self, source_id, url):
        require_source_url(self.sources[source_id], url)
        now = time.monotonic()
        if now < self.cooldown.get(source_id, 0):
            raise ValueError("source temporarily rate limited")
        interval = 6 if source_id == WIKI else 2.5
        time.sleep(max(0, self.last.get(source_id, 0) + interval - now))
        self.last[source_id] = time.monotonic()
        response = self.session.get(url, allow_redirects=False, timeout=(8, 22))
        if response.status_code == 429:
            wait = response.headers.get("Retry-After", "")
            self.cooldown[source_id] = time.monotonic() + max(120, int(wait) if wait.isdecimal() else 300)
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"unexpected HTTP {response.status_code}")
        return response


def kitsu_edition(reader, work, seeds):
    entries = []
    urls = [f"https://kitsu.io/api/edge/anime/{n}" for n in dict.fromkeys(seeds)]
    if not urls:
        query = work["title_english"] or work["title_romaji"] or work["title_native"]
        urls.append("https://kitsu.io/api/edge/anime?" + urlencode({"filter[text]": query, "page[limit]": 5}))
    for url in urls:
        data = reader.get(KITSU, url).json()["data"]
        for item in data if isinstance(data, list) else [data]:
            attrs = item["attributes"]
            aliases = {key(t) for t in (attrs.get("titles") or {}).values() if t}
            if (item["type"] == "anime" and item["id"].isdigit() and names(work) & aliases
                    and (not work.get("format") or edition_format_matches(work["format"], attrs.get("subtype")))
                    and work["first_year"] and (attrs.get("startDate") or "")[:4] == work["first_year"]):
                entries.append(item)
    return entries[0] if len(entries) == 1 else None


def edition_format_matches(catalog_format, source_format):
    return {"tv_short":"tv", "oav":"ova"}.get(catalog_format.lower(),catalog_format.lower()) == (
        {"tv_short":"tv", "oav":"ova"}.get((source_format or "").lower(),(source_format or "").lower()))


def episode_documents(reader, work, edition):
    anime_id = edition["id"]
    edition_title = edition["attributes"]["canonicalTitle"]
    root = f"https://kitsu.io/api/edge/anime/{anime_id}/episodes"
    url = root + "?" + urlencode({"page[limit]": 20})
    episodes = reader.get(KITSU, url).json()["data"]
    total = edition["attributes"].get("episodeCount")
    if isinstance(total, int) and total > 20:
        last_url = root + "?" + urlencode({"page[limit]": 5, "page[offset]": max(20, total - 5)})
        episodes.extend(reader.get(KITSU, last_url).json()["data"])
    # Begin, midpoint and ending provide different story evidence. Then fill remaining thin coverage.
    positions = [0, len(episodes) // 2, len(episodes) - 1, *range(len(episodes))]
    episodes = [episodes[i] for i in dict.fromkeys(positions) if 0 <= i < len(episodes)]
    words = 0
    saved = 0
    for episode in episodes:
        a = episode["attributes"]
        synopsis = (a.get("synopsis") or a.get("description") or "").strip()
        number = a.get("number")
        title = a.get("canonicalTitle")
        if episode["type"] != "episodes" or not episode["id"].isdigit() or not title or not number or not synopsis:
            continue
        origin = f"https://kitsu.io/api/edge/episodes/{episode['id']}"
        if episode.get("links", {}).get("self") != origin:
            continue
        heading = f"{edition_title} ({work['first_year']}) — Episode {number}: {title}"
        lines = [("attributes.synopsis", synopsis)]
        if a.get("airdate"):
            lines.append(("attributes.airdate", f"Episode {number} airdate: {a['airdate']}"))
        yield KITSU, origin, "episode:" + episode["id"], heading, RagContentType.GUIDE, lines, {
            "parent_url": root, "kitsu_anime_id": anime_id, "episode_number": number,
            "edition_title": edition_title, "titles": a.get("titles"), "airdate": a.get("airdate"),
        }
        words += len(synopsis.split())
        saved += 1
        if saved >= 3 and words >= 160:
            break


def ann_documents(reader, work, seeds):
    if len(seeds) != 1:
        return
    ann_id = seeds[0]
    url = f"https://www.animenewsnetwork.com/encyclopedia/anime.php?id={ann_id}"
    page = BeautifulSoup(reader.get(ANN, url).content, "html.parser")
    if not page.title or key(ann_title(page.title.get_text(strip=True))) not in names(work):
        return
    medium = re.search(r"\((TV|movie|OAV|ONA|special)\) - Anime News Network",page.title.get_text(strip=True),re.I)
    if medium and work.get("format") and not edition_format_matches(work["format"],medium[1]):
        return
    vintage = next((t.get_text(" ", strip=True) for t in page.select(".encyc-info-type")
                    if t.strong and t.strong.get_text(strip=True) == "Vintage:"), "")
    match = re.search(r"\b(?:19|20)\d{2}\b", vintage)
    if not match or match.group() != work["first_year"]:
        return
    edition = ann_title(page.title.get_text(strip=True))
    tracks = []
    for block in page.select(".encyc-info-type"):
        label = block.strong.get_text(strip=True) if block.strong else ""
        if label not in ("Opening Theme:", "Ending Theme:", "Insert song:"):
            continue
        for index, line in enumerate(block.select(":scope > .tab"), 1):
            tracks.append((f"#{block.get('id')}/row/{index}", f"{label} {line.get_text(' ', strip=True)}"))
    if tracks:
        yield ANN, url, ann_id, f"{edition} ({work['first_year']}) — theme credits", RagContentType.MUSIC, tracks, {"ann_id": ann_id}
    cast = []
    for i, row in enumerate(page.select('[data-encyc-credits="JP cast"] > .ENTAB'), 1):
        actor = row.select_one('a[href^="people.php?id="]')
        role = row.select_one("nobr b")
        if actor and role and row.find("i", string="as"):
            cast.append((f"JP cast:{i}", "Japanese cast: " + row.get_text(" ", strip=True)))
    crew = []
    for row in page.select('[data-encyc-credits="JP staff"] > .ENTAB'):
        label = row.find("b", recursive=False)
        if not label or label.get_text(strip=True) not in (
            "Director", "Series Composition", "Script", "Character Design", "Music", "Original creator", "Storyboard"
        ):
            continue
        role = label.get_text(strip=True)
        for person in row.select(':scope > a[href^="people.php?id="]'):
            sibling = person.find_next_sibling()
            qualifier = sibling.get_text(" ", strip=True) if sibling and sibling.name == "small" else ""
            crew.append((f"JP staff:{role}:{person['href']}", f"{role}: {person.get_text(strip=True)} {qualifier}".rstrip()))
    if cast or crew:
        yield ANN, url, ann_id, f"{edition} ({work['first_year']}) — Japanese cast and staff", RagContentType.PEOPLE, cast[:16] + crew[:24], {"ann_id": ann_id}
    table_url = url + "&page=25"
    table = BeautifulSoup(reader.get(ANN, table_url).content, "html.parser")
    if not table.title or "[Episode titles]" not in table.title.get_text() or key(ann_title(table.title.get_text(strip=True))) != key(edition):
        return
    episodes = []
    for number_cell in table.select("tr > td.n"):
        cells = number_cell.parent.find_all("td", recursive=False)
        if len(cells) != 4 or cells[1] != number_cell:
            continue
        number = number_cell.get_text(strip=True).rstrip(".")
        title = cells[3].find("div", recursive=False)
        if not number.isdecimal() or not title or not title.get_text(strip=True):
            continue
        date = cells[0].get_text(" ", strip=True)
        episodes.append((f"episode:{number}", f"Episode {number}: {title.get_text(' ', strip=True)}" + (f" ({date})" if date else "")))
    if episodes:
        yield ANN, table_url, ann_id, f"{edition} ({work['first_year']}) — episode titles", RagContentType.GUIDE, episodes, {"ann_id": ann_id}


def wiki_items(reader, **params):
    url = "https://www.wikidata.org/w/api.php?" + urlencode({"format": "json", **params})
    return reader.get(WIKI, url).json()


def statements(entity, prop):
    return [s for s in entity.get("claims", {}).get(prop, []) if s.get("rank") != "deprecated"
            and s.get("mainsnak", {}).get("snaktype") == "value"]


def value(statement):
    return statement["mainsnak"]["datavalue"]["value"]


def wiki_documents(reader, work, ann_ids):
    mal_id = work.get("mal_id")
    if not ann_ids and not mal_id:
        return
    term = work["title_english"] or work["title_romaji"]
    found = wiki_items(reader, action="wbsearchentities", search=term, language="en", limit=8).get("search", [])
    ids = [r["id"] for r in found if re.search(r"\banime\b|\banimated\b", r.get("description", ""), re.I)]
    if not ids:
        return
    data = wiki_items(reader, action="wbgetentities", ids="|".join(ids), props="claims|labels", languages="en")["entities"]
    matched = [e for e in data.values() if any(str(value(s)) in ann_ids for s in statements(e,"P1985"))
               or (mal_id and any(str(value(s)) == mal_id for s in statements(e,"P4086")))]
    if len(matched) != 1:
        return
    series = matched[0]
    character_ids = [value(s)["id"] for s in statements(series, "P674")][:8]
    if not character_ids:
        return
    chars = wiki_items(reader, action="wbgetentities", ids="|".join(character_ids),
                       props="claims|labels", languages="en|ja|ko")["entities"]
    for qid, char in chars.items():
        appearances = [s for s in statements(char, "P1441") if value(s).get("id") == series["id"]]
        if not appearances or "en" not in char.get("labels", {}):
            continue
        person = char["labels"]["en"]["value"]
        work_name = series["labels"]["en"]["value"]
        lines = [(appearances[0]["id"], f"{person} appears in {work_name} (anime).")]
        for lang in ("ja","ko"):
            if char["labels"].get(lang):
                lines.append((f"labels.{lang}", f"{person} — {lang}: {char['labels'][lang]['value']}"))
        yield WIKI, f"https://www.wikidata.org/wiki/{qid}", qid, f"{work_name} — {person}", RagContentType.CHARACTER, lines, {
            "work_qid":series["id"], "character_qid":qid, "P1441":appearances,
            "P674":[s for s in statements(series,"P674") if value(s).get("id") == qid],
            "P1985":[s for s in statements(series,"P1985") if str(value(s)) in ann_ids],
            "P4086":[s for s in statements(series,"P4086") if str(value(s)) == mal_id],
        }


async def persist(connection, store, reader, work, record, *, route=ROUTE, match_method="exact_edition_title_year"):
    source, url, native, title, kind, lines, attrs = record
    require_source_url(reader.sources[source], url)
    now = datetime.now(timezone.utc)
    body = title + "\n" + "\n".join(text for _, text in lines)
    digest = hashlib.sha256((source + "\n" + url + "\n" + body).encode()).hexdigest()[:32]
    doc = EvidenceDocument(document_id="ev_" + digest, content_type=kind, title=title, source_url=url, source_id=source,
                           source_native_id=native, publisher=reader.sources[source].name, retrieved_at=now,
                           evidence_type=EvidenceType.REFERENCE_FACT, collection_method=CollectionMethod.MANUAL_IMPORT,
                           language="en", work_link_status=WorkLinkStatus.MATCHED, menu_work_ids=(int(work["menu_work_id"]),),
                           body=body, raw_payload={"ingest_route": route, **attrs},
                           excerpts=tuple(EvidenceExcerpt(text=text, locator=locator) for locator, text in lines),
                           metadata=({"ingest_route": route, "work_match_method": "catalog_external_id_and_reciprocal_appearance"}
                                     if source == WIKI else {"ingest_route": route, "work_match_method": match_method,
                                     "work_entry_year": work["first_year"]}))
    validate_document_profile(doc)
    result = await store.upsert_and_schedule_generation(doc, schedule_generation=False)
    if result.document_id != doc.document_id:
        doc = replace(doc, document_id=result.document_id)
    with connection:
        for c in chunk_document(doc):
            connection.execute("""INSERT OR IGNORE INTO rag_chunk(chunk_id,document_id,locator,source_kind,
                               source_index,chunk_text,start_offset,end_offset,language,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                               (c.chunk_id,c.evidence_id,c.locator,c.source_kind,c.source_index,c.text,
                                c.start_offset,c.end_offset,c.language,now.isoformat()))
    return result.disposition


async def run(args):
    db = sqlite3.connect(args.database.resolve().as_uri() + "?mode=rw", uri=True, timeout=30, check_same_thread=False)
    db.execute("PRAGMA foreign_keys=ON")
    store = SQLiteRagStore(db)
    reader = DirectRead()
    with (ROOT.parents[1] / "catalog/menu_works.csv").open(encoding="utf-8-sig", newline="") as handle:
        works = sorted(csv.DictReader(handle), key=lambda w: int(w["menu_work_id"]))
    entries = defaultdict(list)
    with (ROOT.parents[1] / "catalog/menu_work_entries.csv").open(encoding="utf-8-sig", newline="") as handle:
        for e in csv.DictReader(handle):
            entries[e["menu_work_id"]].append(e)
    completed = defaultdict(set)
    prior_ann = defaultdict(set)
    for path in args.resume_log:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        for line in lines[:-1]:
            history = json.loads(line)
            for _, _, _, url in history["records"]:
                parts = urlsplit(url)
                source = {"kitsu.io":KITSU, "www.wikidata.org":WIKI,
                          "www.animenewsnetwork.com":ANN}.get(parts.hostname)
                if source and source not in history["errors"]:
                    completed[history["work_id"]].add(source)
                    if source == ANN:
                        prior_ann[history["work_id"]].update(parse_qs(parts.query).get("id", []))
    for work in works:
        w = primary_edition(work, entries[work["menu_work_id"]])
        wid = int(w["menu_work_id"])
        if wid < args.start or (args.end and wid > args.end):
            continue
        if args.stop_file.exists():
            break
        rows = db.execute("""SELECT d.source_id,d.title,d.external_id FROM rag_work_link l JOIN rag_document d USING(document_id)
                         WHERE l.menu_work_id=? AND l.status='matched' AND d.source_id IN (?,?)""", (wid, ANN, KITSU)).fetchall()
        seeds = {s: sorted({r[2] for r in rows if r[0] == s and str(r[2]).isdigit()
                            and key(ann_title(r[1])) in names(w)}) for s in (ANN, KITSU)}
        events = []
        errors = {}
        verified_ann_ids = prior_ann[wid]
        for s in (KITSU, ANN, WIKI):
            if args.stop_file.exists():
                break
            if s in completed[wid]:
                continue
            try:
                if s == KITSU:
                    edition = kitsu_edition(reader, w, seeds[s])
                    if not edition:
                        errors[s] = "no unique title and year match"
                        continue
                    records = episode_documents(reader, w, edition)
                elif s == ANN:
                    records = ann_documents(reader, w, seeds[s])
                else:
                    records = wiki_documents(reader, w, verified_ann_ids)
                for record in records:
                    if args.stop_file.exists():
                        break
                    state = await persist(db, store, reader, w, record)
                    events.append((record[3], state, len(record[5]), record[1]))
                    if s == ANN:
                        verified_ann_ids.add(record[2])
            except (requests.RequestException, ValueError, KeyError) as exc:
                errors[s] = str(exc)
        print(json.dumps({"work_id":wid,"title":work["title_ko"],"edition_year":w["first_year"],
                          "records":events,"errors":errors,
                          "checked_at":datetime.now(timezone.utc).isoformat()},ensure_ascii=False),flush=True)
    db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int)
    parser.add_argument("--resume-log", type=Path, action="append", default=[])
    parser.add_argument("--stop-file", type=Path, required=True)
    asyncio.run(run(parser.parse_args()))

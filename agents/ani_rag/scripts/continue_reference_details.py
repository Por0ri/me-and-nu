"""Direct, keyless dictionary maintenance. Rotate catalog editions and remember completed reads."""
import argparse
import asyncio
import csv
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

from expand_reference_details import (
    DirectRead, KITSU, ROOT, RagContentType, SQLiteRagStore, edition_format_matches,
    key, names, persist, primary_edition,
)

ROUTE = "direct_catalog_detail_rotation_v1"
API = "https://kitsu.io/api/edge"


def catalog_editions():
    folder = ROOT.parents[1] / "catalog"
    with (folder / "menu_works.csv").open(encoding="utf-8-sig", newline="") as f:
        works = sorted(csv.DictReader(f), key=lambda w: int(w["menu_work_id"]))
    entries = defaultdict(list)
    with (folder / "menu_work_entries.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            entries[row["menu_work_id"]].append(row)
    ordered = []
    for w in works:
        all_entries = entries[w["menu_work_id"]]
        preferred = primary_edition(w, all_entries)
        priority = preferred.get("anilist_id")
        group = sorted(all_entries, key=lambda e: (e["anilist_id"] != priority, e["year"], e["anilist_id"]))
        for rank, entry in enumerate(group):
            ordered.append((rank, int(w["menu_work_id"]), entry))
    return sorted(ordered, key=lambda x: (x[0], x[1]))


def exact_edition(reader, entry):
    # Mapping records returned by Kitsu must themselves contain the requested site and ID.
    for site, field in (("myanimelist/anime", "mal_id"), ("anilist/anime", "anilist_id")):
        external = entry[field]
        if not external.isdecimal():
            continue
        params = {"filter[externalSite]":site, "filter[externalId]":external, "include":"item", "page[limit]":5}
        url = API + "/mappings?" + urlencode(params)
        data = reader.get(KITSU, url).json()
        ids = set()
        for m in data["data"]:
            a = m["attributes"]
            item = m["relationships"]["item"].get("data") or {}
            if a["externalSite"] == site and str(a["externalId"]) == external and item.get("type") == "anime":
                ids.add(item["id"])
        if len(ids) != 1:
            continue
        for item in data.get("included", []):
            if item["type"] != "anime" or item["id"] not in ids:
                continue
            a = item["attributes"]
            if not edition_format_matches(entry["format"], a.get("subtype")):
                continue
            source_year = (a.get("startDate") or "")[:4]
            if source_year and entry["year"] and source_year != entry["year"]:
                continue
            titles = {key(x) for x in (a.get("titles") or {}).values() if x}
            if not (source_year and source_year == entry["year"]) and not titles.intersection(names(entry)):
                continue
            return item, {"mapping_url":url,"external_site":site,"external_id":external,
                          "catalog_anilist_id":entry["anilist_id"],"kitsu_anime_id":item["id"]}
    return None, {}


def plain(value):
    text = (value or "").strip()
    if re.search(r"</?(?:p|div|br|span|i|b)(?:\s|/?>)", text, re.I):
        text = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    return " ".join(text.split())


def records(reader, entry, anime, provenance):
    anime_id = anime["id"]
    title = anime["attributes"]["canonicalTitle"]
    edition_title = f"{title} ({entry['year']}, {entry['format']})"
    root = f"{API}/anime/{anime_id}"
    url = root + "/anime-characters?" + urlencode({"include":"character", "page[limit]":12})
    page = reader.get(KITSU, url).json()
    people = {x["id"]:x for x in page.get("included", []) if x["type"] == "characters"}
    selected = 0
    for link in page["data"]:
        ref = link["relationships"]["character"].get("data") or {}
        character = people.get(ref.get("id"))
        if ref.get("type") != "characters" or not character or link["type"] != "animeCharacters":
            continue
        a = character["attributes"]
        name, bio = a.get("canonicalName") or a.get("name"), plain(a.get("description"))
        if not name or not bio or len(bio.split()) < 12:
            continue
        origin = f"{API}/characters/{character['id']}"
        if character.get("links", {}).get("self") != origin:
            continue
        role = link["attributes"].get("role")
        # The bio describes the character generally. Only the cast listing is edition-specific.
        lines = [("character.description", bio),
                 ("animeCharacters.character", f"{name} is listed in the cast of {edition_title}.")]
        if role in ("main", "supporting"):
            lines.append(("animeCharacters.role", f"Kitsu lists {name} as a {role} character in {edition_title}."))
        yield KITSU, origin, "character:" + character["id"], f"{edition_title} — {name}: character profile", RagContentType.CHARACTER, lines, {
            **provenance, "relationship_page":url, "relationship_id":link["id"],
            "character_id":character["id"], "profile_scope":"character, not an episode-specific claim",
        }
        selected += 1
        if selected >= 5:
            break
    # Films and specials can lack episode records. Use their own synopsis when available.
    synopsis = plain(anime["attributes"].get("synopsis"))
    if entry["format"] in ("MOVIE","ONA","OVA","SPECIAL") and len(synopsis.split()) >= 12:
        yield KITSU, root, anime_id, edition_title + " — story synopsis", RagContentType.GUIDE, [
            ("attributes.synopsis", synopsis)], provenance
    total = anime["attributes"].get("episodeCount")
    offset = max(0, total // 2 - 4) if isinstance(total, int) else 0
    page_url = root + "/episodes?" + urlencode({"page[limit]":10,"page[offset]":offset})
    page = reader.get(KITSU, page_url).json()
    for ep in page["data"]:
        a = ep["attributes"]
        body = plain(a.get("synopsis") or a.get("description"))
        number, name = a.get("number"), a.get("canonicalTitle")
        origin = f"{API}/episodes/{ep['id']}"
        if ep["type"] != "episodes" or ep.get("links", {}).get("self") != origin or not name or not number or not body:
            continue
        lines = [("attributes.synopsis",body)]
        if a.get("airdate"):
            lines.append(("attributes.airdate",f"Episode {number} airdate: {a['airdate']}"))
        yield KITSU, origin, "episode:" + ep["id"], f"{title} ({entry['year']}) — Episode {number}: {name}", RagContentType.GUIDE, lines, {
            **provenance, "relationship_page":page_url, "episode_number":number,
        }


def log(**data):
    print(json.dumps({"at":datetime.now(timezone.utc).isoformat(), **data},ensure_ascii=False),flush=True)


def wait_for(seconds, stop):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not stop.exists():
        time.sleep(min(3, max(0, end - time.monotonic())))


async def run(args):
    db = sqlite3.connect(args.database.resolve().as_uri()+"?mode=rw",uri=True,timeout=30,check_same_thread=False)
    db.execute("PRAGMA foreign_keys=ON")
    state = sqlite3.connect(args.state)
    state.execute("CREATE TABLE IF NOT EXISTS checked (work INTEGER, entry TEXT, due REAL, status TEXT, PRIMARY KEY(work,entry))")
    store, reader = SQLiteRagStore(db), DirectRead()
    while not args.stop_file.exists():
        schedule = catalog_editions()
        due = {(w,e):t for w,e,t in state.execute("SELECT work,entry,due FROM checked")}
        for rank, work_id, entry in schedule:
            if args.stop_file.exists():
                break
            catalog_id = entry["anilist_id"]
            if due.get((work_id,catalog_id),0) > time.time():
                continue
            count = 0
            status, detail, delay = "checked", "", 30*86400
            try:
                anime, provenance = exact_edition(reader, entry)
                if anime is None:
                    status, delay = "unmatched", 7*86400
                else:
                    work = {**entry, "menu_work_id":work_id,"first_year":entry["year"]}
                    for r in records(reader, entry, anime, provenance):
                        if args.stop_file.exists():
                            return
                        # Previously stored episode/synopsis text for this exact edition needs no second copy.
                        if r[4] is RagContentType.GUIDE and db.execute(
                            """SELECT 1 FROM rag_document d JOIN rag_work_link l USING(document_id)
                               WHERE d.source_id=? AND d.canonical_url=? AND l.menu_work_id=? AND l.status='matched'
                               AND instr(d.raw_text,?)>0 LIMIT 1""", (KITSU,r[1],work_id,r[5][0][1])).fetchone():
                            continue
                        result = await persist(db,store,reader,work,r,route=ROUTE,match_method="exact_external_anime_mapping")
                        count += result == "inserted"
            except (requests.RequestException, KeyError, ValueError, sqlite3.OperationalError) as exc:
                if db.in_transaction:
                    db.rollback()
                status, detail, delay = "retry", str(exc)[:300], 3600
                if isinstance(exc,requests.HTTPError) and exc.response.status_code == 429:
                    wait_for(max(120,reader.cooldown.get(KITSU,0)-time.monotonic()),args.stop_file)
            if args.stop_file.exists():
                break
            with state:
                state.execute("INSERT OR REPLACE INTO checked VALUES(?,?,?,?)",
                              (work_id,catalog_id,time.time()+delay,status))
            log(work=work_id,entry=catalog_id,rank=rank,status=status,inserted=count,detail=detail)
        if not args.stop_file.exists():
            earliest = state.execute("SELECT min(due) FROM checked").fetchone()[0]
            wait_for(min(3600,max(1,(earliest or time.time()+3600)-time.time())),args.stop_file)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for opt in ("database","state","stop-file"):
        parser.add_argument("--"+opt,type=Path,required=True)
    asyncio.run(run(parser.parse_args()))

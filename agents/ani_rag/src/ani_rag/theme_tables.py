"""Read TV theme credits from a music table without treating a whole franchise page as one edition."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from ani_rag.article_subject import ThemeSongArticle, _WIKI_LINK, _catalog_wiki_host
from ani_rag.catalog import LocalWorkCatalog
from ani_rag.interfaces import WorkIdentity


@dataclass(frozen=True)
class PrintedThemeRow:
    line: int
    section: str
    header: str
    row_excerpt: str


@dataclass(frozen=True)
class ThemeCreditTable(ThemeSongArticle):
    rows: dict[str, PrintedThemeRow]

    def original_excerpt(self) -> str:
        return "\n\n".join(f"{row.section}\n{row.header}\n{row.row_excerpt}" for row in self.rows.values())


def is_wiki_theme_table_url(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != parsed.hostname or parsed.query or parsed.fragment:
        return False
    if parsed.hostname == "en.wikipedia.org":
        return bool(re.fullmatch(r"/wiki/(?:List_of_[^/]+_soundtracks|Music_of_[^/]+)", parsed.path))
    return bool(re.fullmatch(r"[a-z0-9-]+\.fandom\.com", parsed.netloc) and parsed.path == "/wiki/Music")


def _song_name(cell: str) -> str:
    # A Wikipedia title cell can also contain translated names, labels and release dates.
    cell = re.split(r"<br\s*/?>", cell, maxsplit=1, flags=re.I)[0].strip()
    if re.search(r"\b(?:cover|remix|arrangement|version|ver\.)\b", cell, re.I):
        return ""
    link = _WIKI_LINK.search(cell)
    if link and not cell[:link.start()].strip(' "_'):
        value = link[1]
    else:
        value = re.split(r'"\s*\(|\s+\(', cell, maxsplit=1)[0]
    value = value.strip(' "_').replace(r"\*", "*")
    if not value or len(value) > 130 or re.search(r"[\[\]<>|]", value):
        return ""
    return value


def _printed_subject(title: str, url: str, body: str, catalog: LocalWorkCatalog) -> str | None:
    parsed = urlsplit(url)
    if parsed.hostname == "en.wikipedia.org":
        title = title.removesuffix(" - Wikipedia")
        if unquote(parsed.path).replace("_", " ") != "/wiki/" + title:
            return None
        label = re.fullmatch(r"(?:List of (.+) soundtracks|Music of (.+))", title)
        if not label:
            return None
        work = label[1] or label[2]
        # A link on the work's name to its TV anime in the lead supplies context independently
        # of the search seed. A manga discography or a link in a later film section is insufficient.
        lead = re.split(r"(?m)^## ", body, maxsplit=1)[0][:12_000]
        paths = {f"/wiki/{work} ({kind})" for kind in ("TV series", "anime")}
        for link in _WIKI_LINK.finditer(lead):
            target = urlsplit(link[2])
            path = unquote(target.path).replace("_", " ")
            if (link[1] == work and target.netloc == parsed.netloc and not target.query and not target.fragment
                    and (path in paths or re.fullmatch(re.escape(f"/wiki/{work} ") + r"\(\d{4} (?:TV|anime television) series\)", path))
                    and re.search(r"\banime\b", lead[link.end():link.end() + 100], re.I)):
                return work
        return None
    label = re.fullmatch(r"Music \| ([^|\n]+) Wiki \| Fandom", title)
    if not label or not re.search(r"(?m)^# Music[ \t]*$", body):
        return None
    work = label[1]
    if _catalog_wiki_host(catalog, work, url, parsed.netloc.split(".")[0].replace("-", "")):
        return work
    return None


def wiki_theme_table(title: str, url: str, body: str, catalog: LocalWorkCatalog | None) -> ThemeCreditTable | None:
    if catalog is None or not is_wiki_theme_table_url(url):
        return None
    work = _printed_subject(title.strip(), url, body, catalog)
    if not work:
        return None
    resolved = catalog.resolve_sync(WorkIdentity((work,), {}, source_url=url))
    if len(resolved.menu_work_ids) != 1:
        return None
    # Shared original/remake names must not assign a table to either TV edition.
    entries = [entry for entry in catalog.entries_for_work_id(resolved.menu_work_ids[0])
               if any(name.casefold() == work.casefold() for name in entry["titles"])]
    if len(entries) != 1 or entries[0]["format"] != "TV":
        return None

    wikipedia = urlsplit(url).hostname == "en.wikipedia.org"
    headings: dict[int, str] = {}
    columns: list[str] = []
    inline_role = ""
    printed_header = ""
    rows: dict[str, PrintedThemeRow] = {}
    counts = {"Opening": 0, "Ending": 0}
    for number, raw in enumerate(body.splitlines(), 1):
        heading = re.match(r"^(#{1,6})\s+(.+)", raw)
        if heading:
            depth = len(heading[1])
            headings = {level: text for level, text in headings.items() if level < depth}
            headings[depth] = heading[2].split(r"\[", 1)[0].strip()
            columns, inline_role = [], ""
            continue
        if not raw.startswith("|") or not raw.rstrip().endswith("|"):
            columns, inline_role = [], ""
            continue
        printed_cells = raw.strip()[1:-1].split("|")
        parts = [cell.strip() for cell in printed_cells]
        labels = [cell.strip(" *").casefold() for cell in parts]
        section = [value.casefold() for value in headings.values()]
        if wikipedia and section[:1] == [title.removesuffix(" - Wikipedia").strip().casefold()]:
            section = section[1:]
        marker = re.fullmatch(r"(opening|ending)(?: themes?|s)?", section[-1] if section else "")
        if wikipedia:
            in_scope = marker and section[:-1] == ["singles", "tv animation"]
        else:
            in_scope = (section == ["music", work.casefold() + " anime themes"]
                        or (marker and section[:-1] == ["music"]))
        if not in_scope:
            continue
        if len(parts) == 1:
            role = re.fullmatch(r"(opening|ending) themes?", labels[0])
            inline_role, columns = (role[1] if role else ""), []
            continue
        role = (marker[1] if marker else inline_role).capitalize()
        if role not in counts or counts[role] >= 3:
            continue
        if ("title" in labels and "artist" in labels) or {"english", "used from", "used until"} <= set(labels):
            columns = labels
            printed_header = raw
            continue
        if not columns:
            continue
        # Wikipedia suppresses a repeated year in subsequent rows (rowspan).
        if wikipedia and columns[0] == "year" and not re.fullmatch(r"\d{4}", parts[0]):
            parts.insert(0, "")
            printed_cells.insert(0, "")
        row = dict(zip(columns, parts))
        title_cell = row.get("title") or row.get("english", "")
        song = _song_name(title_cell)
        if not song:
            continue
        if wikipedia:
            if not re.search(r"Used as " + role + r" theme for episodes? \d+", title_cell, re.I):
                continue
        elif not (re.fullmatch(r"\d+(?:\s*[-–]\s*\d+)?", row.get("episodes", ""))
                  or (re.search(r"\bEpisode \d+", row.get("used from", ""), re.I)
                      and re.search(r"\bEpisode \d+", row.get("used until", ""), re.I))):
            continue
        artist = _WIKI_LINK.sub(r"\1", row.get("artist", "")).strip(' "_')
        if "artist" in columns and (not artist or len(artist) > 130 or re.search(r"[\[\]<>|]", artist)):
            continue
        credit = f"{work} {role} | {song}" + (f" by {artist}" if artist else "")
        if credit not in rows:
            path = " / ".join(headings.values())
            if inline_role:
                path += f" / {inline_role.capitalize()} Themes"
            # Preserve one literal span of the original row. Omit noneditorial leading
            # images and trailing video embeds or chart references from the model input.
            used = [i for i, name in enumerate(columns) if name in {
                "title", "english", "artist", "episodes", "used from", "used until",
            }]
            excerpt = "|" + "|".join(printed_cells[min(used):max(used) + 1]) + "|"
            rows[credit] = PrintedThemeRow(number, path, printed_header, excerpt[:2000])
            counts[role] += 1
    return ThemeCreditTable(work, "\n".join(rows), rows) if rows else None

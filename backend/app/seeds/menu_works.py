"""Load the me;nu work catalog and onboarding chips into the service DB.

catalog/menu_works.csv is the shared source of truth for work numbers and
titles; the service, model and agents all use it. Works are matched by entity_external_id
(provider=menu_work), never by title. A work with a Korean title is active and
searchable in onboarding; the rest stay inactive so contents can still link to
them. Images are left untouched.

model/catalog/chips.csv lists every AniList genre/tag; rows with show=main or
more become the onboarding genre/theme chips (preference_tag) and every other
chip of the topic is deactivated, never deleted. work_chips.csv then replaces
each me;nu work's chip links (entity_tag) used for the onboarding hint. After
that, carousel contents get their missing content_entity_link rows.

Preview is the default. Select the database explicitly with --expected-database;
--apply commits everything atomically.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys

from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Entity, EntityExternalId, EntityTag, PreferenceTag, Topic
from app.repositories.content_work_repository import MENU_WORK_PROVIDER, link_carousel_works
from app.repositories.onboarding_catalog_repository import search_key


REPO_ROOT = Path(__file__).resolve().parents[3]
WORK_LIST_DIR = REPO_ROOT / "catalog"
CHIP_DIR = REPO_ROOT / "model" / "catalog"
TOPIC_CODE = "anime"
SHOWN = ("main", "more")
_CODE = re.compile(r"^[a-z][a-z0-9_-]*$")


class MenuWorksError(ValueError):
    """A safe validation or conflict error, without database credentials."""


@dataclass(frozen=True)
class MenuWork:
    menu_work_id: int
    name: str
    aliases: tuple[str, ...]
    release_year: int | None
    media_format: str | None
    is_active: bool

    def values(self) -> dict:
        return {"name": self.name, "aliases": list(self.aliases), "release_year": self.release_year,
                "media_format": self.media_format, "is_active": self.is_active}


def _read(path: Path) -> list[dict[str, str]]:
    try:
        # Excel saves UTF-8 CSV with a byte order mark; utf-8-sig accepts both.
        with path.open(encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))
    except (OSError, UnicodeError, csv.Error):
        raise MenuWorksError(f"{path.name} could not be read as a UTF-8 CSV file.") from None


def _year(value: str) -> int | None:
    try:
        year = int(float(value))
    except ValueError:
        return None
    return year if 1 <= year <= 9999 else None


def load_search_aliases(path: Path, names: dict[str, str]) -> dict[str, list[str]]:
    """Hand-written search names (Korean readings, nicknames): menu_work_id, work, alias.

    work is the work's catalog name, checked so an alias never lands on the wrong number.
    """
    aliases: dict[str, list[str]] = {}
    for line, row in enumerate(_read(path), start=2):
        number, work, alias = ((row.get(key) or "").strip() for key in ("menu_work_id", "work", "alias"))
        if number not in names or work != names[number]:
            raise MenuWorksError(f"{path.name} line {line}: menu_work_id and work must name the same catalog work.")
        if not search_key(alias) or len(alias) > 200 or alias in aliases.get(number, []):
            raise MenuWorksError(f"{path.name} line {line}: a new alias of at most 200 characters is required.")
        aliases.setdefault(number, []).append(alias)
    return aliases


def load_works(works_path: Path, entries_path: Path, aliases_path: Path | None = None) -> list[MenuWork]:
    formats: dict[str, set[str]] = {}
    seasons: dict[str, list[str]] = {}
    for row in _read(entries_path):
        number = (row.get("menu_work_id") or "").strip()
        formats.setdefault(number, set()).add((row.get("format") or "").strip())
        if season := (row.get("title_ko") or "").strip():
            seasons.setdefault(number, []).append(season)
    rows, seen = [], set()
    for line, row in enumerate(_read(works_path), start=2):
        number = (row.get("menu_work_id") or "").strip()
        if not number.isdigit() or int(number) < 1 or number in seen:
            raise MenuWorksError(f"{works_path.name} line {line}: menu_work_id must be a unique positive integer.")
        seen.add(number)
        korean = (row.get("title_ko") or "").strip()
        romaji, english, native = ((row.get(key) or "").strip() for key in ("title_romaji", "title_english", "title_native"))
        name = korean or english or romaji or native
        if not name or len(name) > 200:
            raise MenuWorksError(f"{works_path.name} line {line}: a title of at most 200 characters is required.")
        rows.append((number, row, korean, (romaji, english, native), name))
    if not rows:
        raise MenuWorksError(f"{works_path.name} has no works.")
    names = {number: name for number, _, _, _, name in rows}
    extra = load_search_aliases(aliases_path, names) if aliases_path else {}
    # A season title that is another work's name would make search and the chatbot mix the two up.
    work_name_keys = {search_key(name) for name in names.values()}
    works = []
    for number, row, korean, titles, name in rows:
        aliases, keys = [], {search_key(name)}
        # Search matches substrings, so a spaceless Korean title finds "진격의거인" too.
        for alias in (korean.replace(" ", ""), *titles, *extra.get(number, [])):
            if alias and alias != name and alias not in aliases and len(alias) <= 200:
                aliases.append(alias)
                keys.add(search_key(alias))
        # Korean season titles let "무한열차" or "헤븐즈필" find the series they belong to.
        for season in seasons.get(number, []):
            key = search_key(season)
            if len(key) >= 2 and key not in keys and key not in work_name_keys and len(season) <= 200:
                aliases.append(season)
                keys.add(key)
        work_formats = formats.get(number, set()) - {""}
        media_format = None if not work_formats else "MOVIE" if work_formats == {"MOVIE"} else "SERIES"
        works.append(MenuWork(int(number), name, tuple(aliases), _year((row.get("first_year") or "").strip()),
                              media_format, bool(korean)))
    return works


async def seed_works(db, works: list[MenuWork], *, apply: bool = False) -> dict:
    """Preview or upsert every work; caller owns the transaction.

    Works omitted from the CSV are kept as they are; this never deletes or
    deactivates them, and never creates users, answers or selections.
    """
    topic = await db.scalar(select(Topic).where(Topic.topic_code == TOPIC_CODE))
    if topic is None or not topic.is_active:
        raise MenuWorksError("An existing active anime topic is required.")
    mapped = {external_id: entity_id for external_id, entity_id in (await db.execute(
        select(EntityExternalId.external_id, EntityExternalId.entity_id)
        .where(EntityExternalId.provider == MENU_WORK_PROVIDER)
    )).all()}
    entities = {}
    if mapped:
        statement = select(Entity).where(Entity.entity_id.in_(sorted(mapped.values())))
        if apply:
            # Same lock order as the onboarding catalog import: stable entity IDs.
            statement = statement.order_by(Entity.entity_id).with_for_update()
        entities = {entity.entity_id: entity for entity in (await db.scalars(statement)).all()}
    in_csv = {str(work.menu_work_id) for work in works}
    report = {"mode": "apply" if apply else "dry_run", "topic_id": topic.topic_id, "works": len(works),
              "created": 0, "updated": 0, "unchanged": 0,
              "active": sum(work.is_active for work in works),
              "inactive": sum(not work.is_active for work in works),
              "kept_not_in_csv": len(set(mapped) - in_csv)}
    created = []
    for work in works:
        number = str(work.menu_work_id)
        entity = entities.get(mapped.get(number))
        if number in mapped and (entity is None or entity.topic_id != topic.topic_id or entity.entity_type != "anime"):
            raise MenuWorksError(f"menu_work {number} belongs to another topic or an incompatible entity.")
        values = work.values()
        if entity is None:
            report["created"] += 1
            if apply:
                entity = Entity(topic_id=topic.topic_id, entity_type="anime", **values)
                db.add(entity)
                created.append((number, entity))
        elif any(getattr(entity, key) != value for key, value in values.items()):
            report["updated"] += 1
            if apply:
                for key, value in values.items():
                    setattr(entity, key, value)
        else:
            report["unchanged"] += 1
    if apply:
        await db.flush()
        for number, entity in created:
            db.add(EntityExternalId(provider=MENU_WORK_PROVIDER, external_id=number, entity_id=entity.entity_id))
        await db.flush()
    return report


@dataclass(frozen=True)
class Chip:
    kind: str
    code: str
    display_name: str
    sort_order: int
    show: str

    @property
    def key(self) -> tuple[str, str]:
        return self.kind, self.code


def load_chips(path: Path) -> list[Chip]:
    chips, seen = [], set()
    for line, row in enumerate(_read(path), start=2):
        kind, code, show = (row.get(key, "").strip() for key in ("kind", "code", "show"))
        name, check = (row.get("display_name") or "").strip(), (row.get("name_check") or "").strip()
        if kind not in ("genre", "theme") or not _CODE.match(code) or len(code) > 100 or (kind, code) in seen:
            raise MenuWorksError(f"{path.name} line {line}: kind and a unique lowercase code are required.")
        if show not in (*SHOWN, "off"):
            raise MenuWorksError(f"{path.name} line {line}: show must be main, more or off.")
        # A shown chip needs a reviewed screen name: filled, and no pending name_check ("입력 필요").
        if show in SHOWN and (not name or len(name) > 100 or check):
            raise MenuWorksError(f"{path.name} line {line}: a shown chip needs a reviewed display_name.")
        try:
            sort_order = int(row.get("sort_order") or 0)
        except ValueError:
            raise MenuWorksError(f"{path.name} line {line}: sort_order must be an integer.") from None
        seen.add((kind, code))
        chips.append(Chip(kind, code, name, sort_order, show))
    if not any(chip.show in SHOWN for chip in chips):
        raise MenuWorksError(f"{path.name} has no shown chips.")
    return chips


def load_work_chips(path: Path, chips: list[Chip]) -> dict[str, set[tuple[str, str]]]:
    """menu_work_id (text) → chip keys; every key must exist in chips.csv."""
    known, links = {chip.key for chip in chips}, {}
    for line, row in enumerate(_read(path), start=2):
        number = (row.get("menu_work_id") or "").strip()
        key = ((row.get("kind") or "").strip(), (row.get("code") or "").strip())
        if not number.isdigit() or key not in known:
            raise MenuWorksError(f"{path.name} line {line}: a work number and a chip from chips.csv are required.")
        links.setdefault(number, set()).add(key)
    return links


async def seed_chips(
    db, chips: list[Chip], work_chips: dict[str, set[tuple[str, str]]], *, apply: bool = False
) -> dict:
    """Preview or sync chips and me;nu work links; caller owns the transaction.

    Chips not shown are deactivated so earlier user selections stay valid. Only
    menu_work entities get their links replaced; other entities keep theirs. A
    preview counts links of works that already exist.
    """
    topic = await db.scalar(select(Topic).where(Topic.topic_code == TOPIC_CODE))
    if topic is None or not topic.is_active:
        raise MenuWorksError("An existing active anime topic is required.")
    statement = select(PreferenceTag).where(
        PreferenceTag.topic_id == topic.topic_id, PreferenceTag.kind.in_(("genre", "theme")),
    )
    if apply:
        # Entities were locked first by seed_works; tags follow in stable ID order.
        statement = statement.order_by(PreferenceTag.tag_id).with_for_update()
    existing = {(tag.kind, tag.code): tag for tag in (await db.scalars(statement)).all()}
    shown = {chip.key: chip for chip in chips if chip.show in SHOWN}
    report = {"chips_shown": len(shown), "chips_created": 0, "chips_updated": 0,
              "chips_deactivated": [], "links_added": 0, "links_removed": 0}
    for key, chip in shown.items():
        tag = existing.get(key)
        values = {"display_name": chip.display_name, "sort_order": chip.sort_order, "is_active": True}
        if tag is None:
            report["chips_created"] += 1
            if apply:
                tag = PreferenceTag(topic_id=topic.topic_id, kind=chip.kind, code=chip.code, **values)
                db.add(tag)
                existing[key] = tag
        elif any(getattr(tag, field) != value for field, value in values.items()):
            report["chips_updated"] += 1
            if apply:
                for field, value in values.items():
                    setattr(tag, field, value)
    for key, tag in sorted(existing.items()):
        if key not in shown and tag.is_active:
            report["chips_deactivated"].append(f"{key[0]}:{key[1]}")
            if apply:
                tag.is_active = False
    if apply:
        await db.flush()
    tag_id = {key: tag.tag_id for key, tag in existing.items() if key in shown and tag.tag_id is not None}
    entities = dict((await db.execute(
        select(EntityExternalId.external_id, EntityExternalId.entity_id)
        .where(EntityExternalId.provider == MENU_WORK_PROVIDER)
    )).all())
    current: dict[int, set[int]] = {}
    for entity_id, linked in (await db.execute(
        select(EntityTag.entity_id, EntityTag.tag_id).where(EntityTag.entity_id.in_(list(entities.values())))
    )).all():
        current.setdefault(entity_id, set()).add(linked)
    for number, entity_id in sorted(entities.items(), key=lambda item: item[1]):
        desired = {tag_id[key] for key in work_chips.get(number, ()) if key in tag_id}
        stale, missing = current.get(entity_id, set()) - desired, desired - current.get(entity_id, set())
        report["links_removed"] += len(stale)
        report["links_added"] += len(missing)
        if apply and stale:
            await db.execute(delete(EntityTag).where(EntityTag.entity_id == entity_id, EntityTag.tag_id.in_(stale)))
        if apply:
            for linked in sorted(missing):
                db.add(EntityTag(entity_id=entity_id, tag_id=linked, topic_id=topic.topic_id))
    if apply:
        await db.flush()
    return report


def validate_target(database_url: str, expected_database: str) -> None:
    try:
        url = make_url(database_url)
    except (ValueError, TypeError, SQLAlchemyError):
        raise MenuWorksError("Invalid database configuration.") from None
    if (not expected_database or url.database != expected_database or url.get_backend_name() != "postgresql"
            or expected_database in {"postgres", "template0", "template1"}):
        raise MenuWorksError("An explicitly matching PostgreSQL database is required.")


async def run(*, works: list[MenuWork], chips: list[Chip], work_chips: dict[str, set[tuple[str, str]]],
              expected_database: str, apply: bool = False, database_url: str | None = None) -> dict:
    if database_url is None:
        from app.core.config import settings
        database_url = settings.database_url
    validate_target(database_url, expected_database)
    engine = create_async_engine(database_url, echo=False)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
            if apply:
                # Shares the onboarding catalog lock: both commands write entity rows.
                await db.execute(text("SELECT pg_advisory_xact_lock(20261028, 1)"))
            else:
                await db.execute(text("SET TRANSACTION READ ONLY"))
            report = await seed_works(db, works, apply=apply)
            report["chips"] = await seed_chips(db, chips, work_chips, apply=apply)
            if apply:
                report["work_links"] = await link_carousel_works(db)
            return report
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--works", type=Path, default=WORK_LIST_DIR / "menu_works.csv")
    parser.add_argument("--entries", type=Path, default=WORK_LIST_DIR / "menu_work_entries.csv",
                        help="Season/movie rows: movie or series, and Korean season titles as search aliases.")
    parser.add_argument("--aliases", type=Path,
                        help="Hand-written search aliases; default search_aliases.csv next to --works.")
    parser.add_argument("--chips", type=Path, default=CHIP_DIR / "chips.csv")
    parser.add_argument("--work-chips", type=Path, default=CHIP_DIR / "work_chips.csv")
    parser.add_argument("--expected-database", required=True, help="Exact target database name, never a URL.")
    parser.add_argument("--database-url", help="Explicit service DB URL; never printed.")
    parser.add_argument("--apply", action="store_true", help="Commit all changes atomically; default is read-only.")
    args = parser.parse_args()
    try:
        # Required: a missing file would quietly drop every hand-written alias from the DB.
        works = load_works(args.works, args.entries, args.aliases or args.works.parent / "search_aliases.csv")
        chips = load_chips(args.chips)
        task = run(works=works, chips=chips, work_chips=load_work_chips(args.work_chips, chips),
                   expected_database=args.expected_database, apply=args.apply, database_url=args.database_url)
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                report = runner.run(task)
        else:
            report = asyncio.run(task)
    except MenuWorksError as exc:
        parser.exit(1, f"Work catalog import stopped: {exc}\n")
    except (ValueError, SQLAlchemyError):
        parser.exit(1, "Work catalog import failed; no changes were committed. Check configuration and migrations.\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

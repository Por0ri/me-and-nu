"""Replay preserved approved beta content into the dedicated local test database.

The API and importer use the same LOCAL_CONTENT_AS_OF snapshot. Original bundle,
PNG, review and expiry values are immutable. Default execution is read-only;
--apply adds all archive entries atomically, without copying users or sessions.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = ROOT / "local/content-archive/main-beta-2026-11-16/manifest.json"
sys.path.insert(0, str(ROOT / "backend"))

from manage import LocalError, PG_ROUTING_KEYS, expected_settings, load_config, read_env
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.migration_policy import service_schema_ready
from app.repositories.content_work_repository import link_carousel_works
from app.seeds.carousel_contents import CarouselImportError, PreparedBundle, import_bundle, load_bundle
from app.seeds.team_local import TeamLocalError, validate_target


class ArchiveError(ValueError):
    """A message safe to print without database credentials or content bodies."""


@dataclass(frozen=True)
class Archive:
    archive_id: str
    as_of: datetime
    bundles: tuple[PreparedBundle, ...]


def timestamp(value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError
        return moment.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError):
        raise ArchiveError("The content snapshot must be an ISO timestamp with an explicit timezone.") from None


def archive_runtime_config(root: Path = ROOT, environ=None) -> SimpleNamespace:
    """Read only API target/clock fields; OAuth credentials are not required.

    Environment values override backend/.env exactly as they do for the API.
    An explicitly empty clock disables replay and does not fall back to a file.
    """
    environ = os.environ if environ is None else environ
    if any(key in environ for key in PG_ROUTING_KEYS):
        raise ArchiveError("Unset inherited libpq routing variables before importing an archive.")
    local = load_config(root)
    expected, _ = expected_settings(local)
    backend = read_env(root / "backend/.env")

    def value(name: str) -> str:
        return environ[name] if name in environ else backend.get(name, "")

    database_url = value("DATABASE_URL")
    if database_url != expected["DATABASE_URL"]:
        raise ArchiveError("The API database configuration differs from the dedicated local configuration.")
    clock = value("LOCAL_CONTENT_AS_OF")
    if not clock:
        raise ArchiveError("Configure LOCAL_CONTENT_AS_OF for both the API and archive import first.")
    return SimpleNamespace(database_url=database_url, menu_deployment_env=value("MENU_DEPLOYMENT_ENV"),
                           event_data_source=value("EVENT_DATA_SOURCE"), local_content_as_of=timestamp(clock))


def archive_path(root: Path, value: str) -> Path:
    if (not isinstance(value, str) or not value or "\\" in value
            or PureWindowsPath(value).drive or PurePosixPath(value).is_absolute()
            or any(part in {".", ".."} for part in value.split("/"))):
        raise ArchiveError("Archive paths must stay inside the manifest directory.")
    candidate = (root / value).resolve()
    if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
        raise ArchiveError("An archive file is missing or escapes the manifest directory.")
    return candidate


def load_archive(manifest_path: Path, *, as_of: datetime) -> Archive:
    """Verify every immutable file and original approval before DB access."""
    try:
        if manifest_path.stat().st_size > 1024 * 1024:
            raise ArchiveError("The archive manifest is too large.")
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (not isinstance(document, dict) or document.get("schemaVersion") != 1
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", document.get("archiveId", ""))):
            raise ArchiveError("Unsupported archive manifest.")
        if timestamp(document.get("contentAsOf")) != as_of:
            raise ArchiveError("LOCAL_CONTENT_AS_OF must match the archive manifest snapshot exactly.")
        entries, files = document.get("entries"), document.get("files")
        if not isinstance(entries, list) or not 1 <= len(entries) <= 50:
            raise ArchiveError("The archive must contain 1–50 entries.")
        if not isinstance(files, list) or not 1 <= len(files) <= 600:
            raise ArchiveError("The archive file inventory is missing or too large.")
        root = manifest_path.parent.resolve()
        inventory = {}
        for record in files:
            if not isinstance(record, dict) or set(record) != {"path", "bytes", "sha256"}:
                raise ArchiveError("Invalid archive file inventory.")
            path = archive_path(root, record["path"])
            if (path in inventory or not isinstance(record["bytes"], int)
                    or not 0 < record["bytes"] <= 20 * 1024 * 1024
                    or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"])):
                raise ArchiveError("Invalid or duplicate archive file inventory.")
            data = path.read_bytes()
            if len(data) != record["bytes"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
                raise ArchiveError("An archive file differs from its preserved checksum.")
            inventory[path] = record
        consumed, requests, bundles = set(), set(), []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ArchiveError("Invalid archive entry.")
            bundle_path = archive_path(root, entry.get("bundle"))
            review_path = archive_path(root, entry.get("review"))
            if bundle_path not in inventory or review_path not in inventory:
                raise ArchiveError("Bundle and review files must be in the checksum inventory.")
            consumed.update((bundle_path, review_path))
            bundle = load_bundle(bundle_path, review_record_file=review_path, now=as_of)
            digests = {item.digest for item in bundle.items}
            if (digests != set(entry.get("digests", [])) or set(bundle.reviews) != digests
                    or any(review.decision != "approved" for review in bundle.reviews.values())):
                raise ArchiveError("Every archive item requires its original matching approved review.")
            if bundle.document.producer != "ani_menu_agent":
                raise ArchiveError("This archive wrapper accepts preserved beta carousel artifacts only.")
            for item in bundle.items:
                if item.queue_task_id in requests:
                    raise ArchiveError("Duplicate producer identity in the archive.")
                requests.add(item.queue_task_id)
                for asset in item.raw.assets:
                    asset_path = archive_path(root, (bundle_path.parent / asset.path).relative_to(root).as_posix())
                    if asset_path not in inventory:
                        raise ArchiveError("Every PNG must be in the checksum inventory.")
                    consumed.add(asset_path)
            bundles.append(bundle)
        if consumed != set(inventory):
            raise ArchiveError("The archive includes files outside its approved bundles and PNGs.")
        return Archive(document["archiveId"], as_of, tuple(bundles))
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise ArchiveError(f"Could not read the preserved archive ({type(error).__name__}).") from None


async def import_archive(db, archive: Archive, *, expected_database: str, apply: bool = False) -> dict:
    """Caller owns the transaction. Existing content is checked by the importer."""
    if apply and db.get_bind().dialect.name == "postgresql":
        # Serialize the complete preview/apply plan with the normal importer.
        await db.execute(text("SELECT pg_advisory_xact_lock(20261028, 2)"))
    previews = []
    for bundle in archive.bundles:
        previews.append(await import_bundle(db, bundle, apply=False, now=archive.as_of,
                                            expected_database=expected_database))
    if any(report["review_updated"] for report in previews):
        raise ArchiveError("Existing content review or publication state would change; reconcile it separately.")
    reports, work_links = previews, None
    if apply:
        new_requests = {item["request_id"] for report in previews for item in report["items"]
                        if item["content_id"] is None}
        reports = []
        for bundle in archive.bundles:
            report = await import_bundle(db, bundle, apply=True, now=archive.as_of,
                                         expected_database=expected_database)
            if report["review_updated"]:
                raise ArchiveError("An existing review changed during import; the archive transaction is cancelled.")
            reports.append(report)
        new_ids = [item["content_id"] for report in reports for item in report["items"]
                   if item["request_id"] in new_requests]
        work_links = await link_carousel_works(db, content_ids=new_ids)
    return {"archive": archive.archive_id, "content_as_of": archive.as_of.isoformat(),
            "mode": "apply" if apply else "dry_run", "bundles": len(reports),
            "created": sum(report["created"] for report in reports),
            "unchanged": sum(report["unchanged"] for report in reports),
            "review_updated": sum(report["review_updated"] for report in reports),
            "work_link_scope": "new_archive_contents_only", "work_links": work_links}


async def run(*, expected_database: str, manifest_path: Path = DEFAULT_MANIFEST,
              apply: bool = False, config=None) -> dict:
    from app.core.local_content_clock import local_content_as_of

    config = archive_runtime_config() if config is None else config
    validate_target(config.database_url, expected_database)
    if any(key in os.environ for key in PG_ROUTING_KEYS):
        raise ArchiveError("Unset inherited libpq routing variables before importing an archive.")
    as_of = local_content_as_of(config)
    if as_of is None:
        raise ArchiveError("The API content snapshot must be configured before importing the archive.")
    archive = load_archive(manifest_path, as_of=as_of)
    engine = create_async_engine(config.database_url, echo=False, connect_args={"connect_timeout": 10})
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db, db.begin():
            if apply:
                await db.execute(text("SET LOCAL lock_timeout = '5s'"))
            else:
                await db.execute(text("SET TRANSACTION READ ONLY"))
            if await db.scalar(text("SELECT current_database()")) != expected_database:
                raise ArchiveError("Connected database differs from the explicitly selected target.")
            revisions = set((await db.scalars(text("SELECT version_num FROM alembic_version"))).all())
            if not service_schema_ready(revisions):
                raise ArchiveError("Apply the service schema migration before importing the archive.")
            return await import_archive(db, archive, expected_database=expected_database, apply=apply)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--apply", action="store_true", help="Commit the complete archive; default is read-only.")
    args = parser.parse_args()
    try:
        import asyncio
        task = run(expected_database=args.expected_database, manifest_path=args.manifest, apply=args.apply)
        if sys.platform == "win32":
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                report = runner.run(task)
        else:
            report = asyncio.run(task)
    except (ArchiveError, CarouselImportError, TeamLocalError, LocalError, ValueError) as error:
        print(f"Archive import stopped: {error}", file=sys.stderr)
        return 2
    except SQLAlchemyError:
        print("Archive import failed; no changes committed. Check the local database and migration.", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

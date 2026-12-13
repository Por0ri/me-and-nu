"""Archive checksum, approval, clock and read-only orchestration regressions."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import import_archive as archive
import manage


AS_OF = datetime(2026, 11, 17, tzinfo=timezone.utc)


def write_settings(root: Path):
    local = {**manage.DEFAULTS, "LOCAL_POSTGRES_PASSWORD": "unit_only_password_12345678",
             "TEAM_LOCAL_PASSWORD": "unit_only_password_abcdefgh"}
    backend, _ = manage.expected_settings(local)
    backend["LOCAL_CONTENT_AS_OF"] = "2026-11-17T00:00:00Z"
    for path, values in ((root / "local/.env", local), (root / "backend/.env", backend)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(f"{key}={value}" for key, value in values.items()), encoding="utf-8")
    return backend


class ArchiveTests(unittest.TestCase):
    def test_original_pack_checksums_approvals_and_all_eight_pngs(self):
        result = archive.load_archive(archive.DEFAULT_MANIFEST, as_of=AS_OF)
        self.assertEqual(len(result.bundles), 3)
        self.assertEqual(sum(len(item.images) for bundle in result.bundles for item in bundle.items), 8)
        for bundle in result.bundles:
            self.assertTrue(all(review.decision == "approved" for review in bundle.reviews.values()))
            self.assertTrue(all(item.expires_at > AS_OF for item in bundle.items))

    def test_different_snapshot_is_rejected(self):
        with self.assertRaisesRegex(archive.ArchiveError, "snapshot exactly"):
            archive.load_archive(archive.DEFAULT_MANIFEST, as_of=datetime(2026, 11, 18, tzinfo=timezone.utc))

    def test_timestamp_requires_timezone(self):
        for value in ("2026-11-17", "2026-11-17T00:00:00", "", None):
            with self.subTest(value=value), self.assertRaises(archive.ArchiveError):
                archive.timestamp(value)
        self.assertEqual(archive.timestamp("2026-11-17T09:00:00+09:00"), AS_OF)

    def test_checksum_change_fails_before_png_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "archive"
            shutil.copytree(archive.DEFAULT_MANIFEST.parent, copied)
            manifest = json.loads((copied / "manifest.json").read_text(encoding="utf-8"))
            image = next(row for row in manifest["files"] if row["path"].endswith(".png"))
            path = copied / image["path"]
            data = path.read_bytes()
            path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
            with self.assertRaisesRegex(archive.ArchiveError, "checksum"):
                archive.load_archive(copied / "manifest.json", as_of=AS_OF)

    def test_rejected_review_cannot_be_published_even_with_updated_file_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "archive"
            shutil.copytree(archive.DEFAULT_MANIFEST.parent, copied)
            path = copied / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            relative = manifest["entries"][0]["review"]
            review_path = copied / relative
            review = json.loads(review_path.read_text(encoding="utf-8-sig"))
            review["records"][0]["decision"] = "rejected"
            data = json.dumps(review).encode("utf-8")
            review_path.write_bytes(data)
            record = next(row for row in manifest["files"] if row["path"] == relative)
            record.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(archive.ArchiveError, "matching approved"):
                archive.load_archive(path, as_of=AS_OF)

    def test_paths_cannot_escape_manifest_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            for value in ("../outside", "/outside", "C:/private/file", "folder\\file"):
                with self.subTest(value=value), self.assertRaises(archive.ArchiveError):
                    archive.archive_path(Path(directory), value)

    def test_runtime_clock_uses_api_file_and_explicit_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_settings(root)
            config = archive.archive_runtime_config(root, environ={})
            self.assertEqual(config.local_content_as_of, AS_OF)
            changed = archive.archive_runtime_config(root, environ={"LOCAL_CONTENT_AS_OF": "2026-11-18T00:00:00Z"})
            self.assertEqual(changed.local_content_as_of.day, 18)
            with self.assertRaisesRegex(archive.ArchiveError, "Configure LOCAL_CONTENT_AS_OF"):
                archive.archive_runtime_config(root, environ={"LOCAL_CONTENT_AS_OF": ""})

    def test_runtime_rejects_source_db_and_routing_without_printing_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_settings(root)
            for environ in ({"DATABASE_URL": "postgresql+psycopg://private:do-not-print@127.0.0.1:5433/me_nu"},
                            {"PGHOSTADDR": "private-route"}):
                with self.subTest(environ=list(environ)), self.assertRaises(archive.ArchiveError) as error:
                    archive.archive_runtime_config(root, environ=environ)
                self.assertNotIn("do-not-print", str(error.exception))
                self.assertNotIn("private-route", str(error.exception))

    def test_replay_requires_local_snapshot_before_engine_creation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory)
            write_settings(root)
            config = archive.archive_runtime_config(root, environ={})
            config.menu_deployment_env = "production"
            with patch.object(archive, "create_async_engine") as create_engine:
                with self.assertRaises(ValueError):
                    asyncio.run(archive.run(expected_database="me_nu_team_test", config=config))
                create_engine.assert_not_called()

    def test_dry_run_uses_same_historical_clock_without_link_writes(self):
        preserved = archive.load_archive(archive.DEFAULT_MANIFEST, as_of=AS_OF)
        importer = AsyncMock(return_value={"created": 1, "unchanged": 0, "review_updated": 0})
        with patch.object(archive, "import_bundle", importer), \
                patch.object(archive, "link_carousel_works", AsyncMock()) as links:
            report = asyncio.run(archive.import_archive(object(), preserved, expected_database="me_nu_team_test"))
        self.assertEqual(report["created"], 3)
        self.assertEqual(report["mode"], "dry_run")
        self.assertEqual(importer.await_count, 3)
        self.assertTrue(all(call.kwargs["now"] == AS_OF and call.kwargs["apply"] is False
                            and not call.kwargs.get("local_test_preview") for call in importer.await_args_list))
        links.assert_not_awaited()

    def test_existing_review_updates_are_refused_before_apply(self):
        preserved = archive.load_archive(archive.DEFAULT_MANIFEST, as_of=AS_OF)
        importer = AsyncMock(return_value={"created": 0, "unchanged": 0, "review_updated": 1})
        db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
        with patch.object(archive, "import_bundle", importer), \
                patch.object(archive, "link_carousel_works", AsyncMock()) as links:
            with self.assertRaisesRegex(archive.ArchiveError, "Existing content review"):
                asyncio.run(archive.import_archive(db, preserved, expected_database="me_nu_team_test", apply=True))
        self.assertTrue(all(call.kwargs["apply"] is False for call in importer.await_args_list))
        links.assert_not_awaited()

    def test_apply_links_only_new_archive_content_and_preserves_existing_links(self):
        preserved = archive.load_archive(archive.DEFAULT_MANIFEST, as_of=AS_OF)

        def report(request, content_id, *, created):
            return {"created": int(created), "unchanged": int(not created), "review_updated": 0,
                    "items": [{"request_id": request, "content_id": content_id}]}

        importer = AsyncMock(side_effect=[report("new", None, created=True), report("old1", 21, created=False),
                                         report("old2", 22, created=False), report("new", 11, created=True),
                                         report("old1", 21, created=False), report("old2", 22, created=False)])
        db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
        with patch.object(archive, "import_bundle", importer), \
                patch.object(archive, "link_carousel_works", AsyncMock(return_value={"links_added": 1})) as links:
            result = asyncio.run(archive.import_archive(db, preserved, expected_database="me_nu_team_test", apply=True))
        links.assert_awaited_once_with(db, content_ids=[11])
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["unchanged"], 2)

    def test_review_change_during_apply_cancels_before_link_writes(self):
        preserved = archive.load_archive(archive.DEFAULT_MANIFEST, as_of=AS_OF)
        unchanged = {"created": 0, "unchanged": 1, "review_updated": 0,
                     "items": [{"request_id": "existing", "content_id": 11}]}
        changed = {"created": 0, "unchanged": 0, "review_updated": 1, "items": []}
        importer = AsyncMock(side_effect=[unchanged, unchanged, unchanged, changed])
        db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
        with patch.object(archive, "import_bundle", importer), \
                patch.object(archive, "link_carousel_works", AsyncMock()) as links:
            with self.assertRaisesRegex(archive.ArchiveError, "transaction is cancelled"):
                asyncio.run(archive.import_archive(db, preserved, expected_database="me_nu_team_test", apply=True))
        links.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

"""Guard regression tests. No Docker, DB, API, frontend or package installation."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import manage
import db_preflight


def config(**changes):
    return {
        **manage.DEFAULTS,
        "LOCAL_POSTGRES_PASSWORD": "fake_local_password_1234567890",
        "TEAM_LOCAL_PASSWORD": "fake_team_password_1234567890",
        **changes,
    }


class LocalManageTests(unittest.TestCase):
    def test_source_database_and_unsafe_project_are_rejected(self):
        for changes in (
            {"LOCAL_POSTGRES_DB": "me_nu"},
            {"LOCAL_POSTGRES_DB": "me_nu_checking"},
            {"LOCAL_POSTGRES_DB": "test_demo"},
            {"LOCAL_POSTGRES_DB": "main_test"},
            {"LOCAL_POSTGRES_DB": "production_test"},
            {"LOCAL_POSTGRES_DB": "test_db?host=remote"},
            {"LOCAL_PROJECT_NAME": "me-nu"},
            {"LOCAL_POSTGRES_PORT": "5432;echo"},
            {"LOCAL_POSTGRES_PORT": "8000"},
        ):
            with self.subTest(changes=changes), self.assertRaises(manage.LocalError):
                manage.validate_config(config(**changes))

    def test_defaults_and_custom_local_test_config_are_accepted(self):
        self.assertEqual(manage.validate_config(config())["LOCAL_POSTGRES_PORT"], "55433")
        manage.validate_config(config(LOCAL_PROJECT_NAME="menu-local-alice", LOCAL_POSTGRES_DB="alice_test"))

    def test_environment_conflicts_refused_without_value_disclosure(self):
        inherited = {"DATABASE_URL": "postgresql://private:secret-value@remote/source", "PGHOSTADDR": "private-host"}
        with self.assertRaises(manage.LocalError) as error:
            manage.validate_environment(config(), inherited)
        self.assertIn("DATABASE_URL", str(error.exception))
        self.assertIn("PGHOSTADDR", str(error.exception))
        self.assertNotIn("secret-value", str(error.exception))
        self.assertNotIn("private-host", str(error.exception))

    def test_setup_preserves_existing_files_and_passwords(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            paths = [root / "local/.env", root / "backend/.env", root / "frontend/.env.local"]
            before = {path: path.read_bytes() for path in paths}
            manage.setup(root, install=False)
            self.assertEqual(before, {path: path.read_bytes() for path in paths})
            self.assertFalse((root / "backend/.venv").exists())

    def test_existing_backend_mismatch_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            (root / "backend").mkdir()
            path = root / "backend/.env"
            original = b"DATABASE_URL=postgresql://preserve/source\n"
            path.write_bytes(original)
            with self.assertRaises(manage.LocalError):
                manage.setup(root, install=False)
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse((root / "local/.env").exists())

    def test_exclusive_env_write_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "settings.env"
            path.write_text("preserve me", encoding="utf-8")
            with self.assertRaises(manage.LocalError):
                manage.write_new_env(path, {"X": "replacement"}, root)
            self.assertEqual(path.read_text(encoding="utf-8"), "preserve me")

    def test_only_empty_or_exact_revision_pass_schema_guard(self):
        target = "81b3b359a9c6"
        self.assertEqual(manage.classify_schema([], [], target), "empty")
        self.assertEqual(manage.classify_schema(
            ["public.alembic_version", "public.user_account"], [target], target), "ready")
        for tables, revisions in (
            (["public.content"], []),
            (["public.alembic_version"], []),
            (["public.alembic_version", "public.content"], ["e7_old_revision"],),
            (["public.alembic_version"], [target, "another_head"]),
        ):
            with self.subTest(revisions=revisions), self.assertRaises(manage.LocalError):
                manage.classify_schema(tables, revisions, target)

    def test_failed_preflight_never_runs_migration_or_seed(self):
        with patch.object(manage, "backend_python", return_value=Path("fake-python")), \
                patch.object(manage, "schema_revision", return_value="81b3b359a9c6"), \
                patch.object(manage, "run_checked", side_effect=manage.LocalError("not empty")) as run:
            with self.assertRaises(manage.LocalError):
                manage.init_db(Path("checkout"), config())
            self.assertEqual(run.call_count, 1)
            self.assertIn("db_preflight.py", " ".join(run.call_args.args[0]))

    def test_init_orders_guard_migration_seed_and_keeps_secrets_out_of_arguments(self):
        with patch.object(manage, "backend_python", return_value=Path("fake-python")), \
                patch.object(manage, "schema_revision", return_value="81b3b359a9c6"), \
                patch.object(manage, "run_checked", return_value="") as run:
            values = config()
            manage.init_db(Path("checkout"), values)
            self.assertEqual(run.call_count, 3)
            first, migration, seed = [call.args[0] for call in run.call_args_list]
            self.assertIn("db_preflight.py", " ".join(first))
            self.assertEqual(migration[-3:], ["alembic", "upgrade", "81b3b359a9c6"])
            self.assertEqual(seed[-4:], ["app.seeds.team_local", "--expected-database", "me_nu_team_test", "--apply"])
            for call in run.call_args_list:
                arguments = " ".join(call.args[0])
                self.assertNotIn(values["LOCAL_POSTGRES_PASSWORD"], arguments)
                self.assertNotIn(values["TEAM_LOCAL_PASSWORD"], arguments)
                self.assertNotIn("postgresql://", arguments)
            self.assertEqual(run.call_args_list[-1].kwargs["env"]["TEAM_LOCAL_PASSWORD"], values["TEAM_LOCAL_PASSWORD"])

    def test_frontend_process_does_not_receive_backend_credentials(self):
        values = config()
        backend, _ = manage.expected_settings(values)
        private_aliases = {"KAKAO_CLIENT_SECRET": "fake-oauth-secret",
                           "OPENAI_API_KEY": "fake-provider-secret", "ADMIN_DATABASE_URL": "fake-admin-url"}
        with patch.dict(os.environ, {**values, **backend, **private_aliases}, clear=True):
            frontend = manage.child_environment(values, "frontend")
            for key in private_aliases:
                self.assertNotIn(key, frontend)
            self.assertNotIn("DATABASE_URL", frontend)
            self.assertNotIn("LOCAL_POSTGRES_PASSWORD", frontend)
            self.assertNotIn("TEAM_LOCAL_PASSWORD", frontend)
            self.assertNotIn("TEAM_LOCAL_PASSWORD", manage.child_environment(values))
            self.assertEqual(manage.child_environment(values)["LLM_KEY"], "")

    def test_remote_docker_context_refused_even_with_local_docker_host(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "npipe:////./pipe/local", "DOCKER_CONTEXT": "remote"}, clear=True), \
                patch.object(manage, "executable", return_value="docker"), \
                patch.object(manage, "run_checked", return_value="ssh://remote") as run:
            with self.assertRaises(manage.LocalError):
                manage.require_local_docker()
            self.assertEqual(run.call_count, 1)

    def test_local_secret_values_are_redacted_from_command_output(self):
        values = config()
        output = manage.redact("error " + values["LOCAL_POSTGRES_PASSWORD"] + " " + values["TEAM_LOCAL_PASSWORD"], values)
        self.assertEqual(output, "error [redacted] [redacted]")

    def test_seed_incompatible_database_names_fail_before_driver_connection(self):
        for database in ("test_demo", "main_test", "production_test"):
            driver = Mock()
            arguments = ["db_preflight.py", "--expected-database", database, "--revision", "81b3b359a9c6"]
            with self.subTest(database=database), patch.object(db_preflight.sys, "argv", arguments), \
                    patch.dict(db_preflight.sys.modules, {"psycopg": driver}), \
                    patch.dict(os.environ, {}, clear=True), redirect_stderr(io.StringIO()):
                self.assertEqual(db_preflight.main(), 2)
                driver.connect.assert_not_called()

    def test_python_children_use_utf8_for_captured_logs(self):
        for scope in ("backend", "frontend", "compose"):
            environment = manage.child_environment(config(), scope)
            self.assertEqual(environment["PYTHONIOENCODING"], "utf-8")
            self.assertEqual(environment["PYTHONUTF8"], "1")

    def test_no_reset_or_volume_delete_command(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            manage.parser().parse_args(["reset"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            manage.parser().parse_args(["stop", "--volumes"])


if __name__ == "__main__":
    unittest.main()

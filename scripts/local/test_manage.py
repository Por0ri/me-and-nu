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
            self.assertEqual(seed[-5:], ["app.seeds.team_local", "--expected-database", "me_nu_team_test", "--apply", "--catalog-only"])
            for call in run.call_args_list:
                arguments = " ".join(call.args[0])
                self.assertNotIn(values["LOCAL_POSTGRES_PASSWORD"], arguments)
                self.assertNotIn(values["TEAM_LOCAL_PASSWORD"], arguments)
                self.assertNotIn("postgresql://", arguments)
                self.assertEqual(call.kwargs["env"]["DEBATE_ENABLED"], "false")
            self.assertNotIn("TEAM_LOCAL_PASSWORD", run.call_args_list[-1].kwargs["env"])
            self.assertEqual(run.call_args_list[-1].kwargs["env"]["KAKAO_OAUTH_ENABLED"], "false")
            self.assertEqual(run.call_args_list[-1].kwargs["env"]["NAVER_OAUTH_ENABLED"], "false")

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

    def test_debate_seed_cli_requires_explicit_apply_and_uses_maintenance_environment(self):
        for apply in (False, True):
            with self.subTest(apply=apply), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {}, clear=True), patch.object(manage, "check_tools"), \
                    redirect_stdout(io.StringIO()):
                root = Path(directory)
                manage.setup(root, install=False)
                values = manage.load_config(root)
                private = root / "backend/.env"
                with private.open("a", encoding="utf-8") as stream:
                    stream.write("LOCAL_CONTENT_AS_OF=2026-11-17T00:00:00Z\n")
                argv = ["seed-debate-demo"] + (["--apply"] if apply else [])
                with patch.object(manage, "ROOT", root), patch.object(manage, "load_config", return_value=values), \
                        patch.object(manage, "backend_python", return_value=Path("fake-python")), \
                        patch.object(manage, "run_checked", return_value="") as run:
                    self.assertEqual(manage.main(argv), 0)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["fake-python", "-m", "app.seeds.debate_demo",
                                                       "--expected-database", values["LOCAL_POSTGRES_DB"]]
                                 + (["--apply"] if apply else []))
                self.assertEqual(run.call_args.kwargs["cwd"], root / "backend")
                environment = run.call_args.kwargs["env"]
                for key in ("KAKAO_OAUTH_ENABLED", "NAVER_OAUTH_ENABLED", "DEBATE_ENABLED"):
                    self.assertEqual(environment[key], "false")
                for key in (*manage.OAUTH_KEYS, "LOCAL_CONTENT_AS_OF", "LLM_KEY"):
                    self.assertEqual(environment[key], "")
                self.assertNotIn(values["LOCAL_POSTGRES_PASSWORD"], " ".join(run.call_args.args[0]))

    def test_debate_seed_cli_rejects_mismatched_backend_before_subprocess(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            private = root / "backend/.env"
            private.write_text(private.read_text(encoding="utf-8").replace("/me_nu_team_test", "/me_nu"),
                               encoding="utf-8")
            with patch.object(manage, "ROOT", root), patch.object(manage, "load_config", return_value=values), \
                    patch.object(manage, "run_checked") as run:
                self.assertEqual(manage.main(["seed-debate-demo", "--apply"]), 2)
                run.assert_not_called()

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

    def test_new_settings_use_kakao_and_disable_password_endpoints(self):
        backend, frontend = manage.expected_settings(config())
        self.assertEqual(backend["KAKAO_OAUTH_ENABLED"], "true")
        self.assertEqual(backend["NAVER_OAUTH_ENABLED"], "false")
        self.assertEqual(backend["DEBATE_ENABLED"], "true")
        self.assertEqual(backend["ENABLE_DEV_API"], "false")
        self.assertEqual(backend["ENABLE_DEV_AUTH_BYPASS"], "false")
        self.assertEqual(backend["OAUTH_FRONTEND_ORIGIN"], "http://localhost:3000")
        self.assertEqual(backend["OAUTH_PUBLIC_API_ORIGIN"], "http://localhost:8000")
        self.assertEqual(frontend["NEXT_PUBLIC_ENABLE_LOCAL_DEMO_LOGIN"], "false")

    def test_keyless_setup_and_maintenance_are_allowed_but_api_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            manage.validate_settings(root, values)
            manage.validate_environment(values)
            environment = manage.child_environment(values)
            self.assertEqual(environment["KAKAO_OAUTH_ENABLED"], "false")
            self.assertEqual(environment["NAVER_OAUTH_ENABLED"], "false")
            self.assertEqual(environment["DEBATE_ENABLED"], "false")
            self.assertTrue(all(environment[key] == "" for key in manage.OAUTH_KEYS))
            with self.assertRaises(manage.LocalError) as error:
                manage.oauth_api_environment(root, values)
            self.assertIn("KAKAO_CLIENT_ID", str(error.exception))
            self.assertIn("KAKAO_CLIENT_SECRET", str(error.exception))
            self.assertNotIn(values["LOCAL_POSTGRES_PASSWORD"], str(error.exception))

    def test_private_provider_values_reach_only_api_with_explicit_process_precedence(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            private = root / "backend/.env"
            text = private.read_text(encoding="utf-8").replace("KAKAO_CLIENT_ID=\n", "KAKAO_CLIENT_ID=file-fixture-id\n")
            text = text.replace("KAKAO_CLIENT_SECRET=\n", "KAKAO_CLIENT_SECRET=file-fixture-secret\n")
            private.write_text(text, encoding="utf-8")
            with patch.dict(os.environ, {"KAKAO_CLIENT_ID": "process-fixture-id",
                                         "KAKAO_CLIENT_SECRET": "process-fixture-secret"}):
                api = manage.oauth_api_environment(root, values)
                self.assertEqual(api["KAKAO_CLIENT_ID"], "process-fixture-id")
                self.assertEqual(api["KAKAO_CLIENT_SECRET"], "process-fixture-secret")
                self.assertEqual(api["KAKAO_OAUTH_ENABLED"], "true")
                self.assertEqual(api["ENABLE_DEV_API"], "false")
                for scope in ("frontend", "compose"):
                    environment = manage.child_environment(values, scope)
                    self.assertTrue(all(key not in environment for key in manage.OAUTH_KEYS))
                maintenance = manage.child_environment(values)
                self.assertTrue(all(maintenance[key] == "" for key in manage.OAUTH_KEYS))
            self.assertEqual(manage.oauth_api_environment(root, values)["KAKAO_CLIENT_SECRET"],
                             "file-fixture-secret")

    def test_optional_naver_requires_its_own_keys_only_when_enabled(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            kakao = {"KAKAO_CLIENT_ID": "fixture-kakao-id", "KAKAO_CLIENT_SECRET": "fixture-kakao-secret"}
            with patch.dict(os.environ, kakao):
                self.assertEqual(manage.oauth_api_environment(root, values)["NAVER_OAUTH_ENABLED"], "false")
                with patch.dict(os.environ, {"NAVER_OAUTH_ENABLED": "true"}):
                    manage.validate_environment(values)
                    with self.assertRaises(manage.LocalError) as error:
                        manage.oauth_api_environment(root, values)
                    self.assertIn("NAVER_CLIENT_ID", str(error.exception))
                    self.assertIn("NAVER_CLIENT_SECRET", str(error.exception))
                    self.assertNotIn(kakao["KAKAO_CLIENT_SECRET"], str(error.exception))
                    with patch.dict(os.environ, {"NAVER_CLIENT_ID": "fixture-naver-id",
                                                 "NAVER_CLIENT_SECRET": "fixture-naver-secret"}):
                        self.assertEqual(manage.oauth_api_environment(root, values)["NAVER_OAUTH_ENABLED"], "true")

    def test_existing_debate_choice_survives_setup_and_oauth_transition(self):
        for choice in ("true", "false", None):
            with self.subTest(choice=choice), tempfile.TemporaryDirectory() as directory, \
                    patch.dict(os.environ, {}, clear=True), patch.object(manage, "check_tools"), \
                    redirect_stdout(io.StringIO()):
                root = Path(directory)
                manage.setup(root, install=False)
                values = manage.load_config(root)
                private = root / "backend/.env"
                replacement = "" if choice is None else f'DEBATE_ENABLED="{choice}"\n'
                text = private.read_text(encoding="utf-8").replace("DEBATE_ENABLED=true\n", replacement)
                private.write_text(text, encoding="utf-8")
                before = private.read_bytes()
                manage.setup(root, install=False)
                self.assertEqual(private.read_bytes(), before)
                private.write_text(text.replace("KAKAO_OAUTH_ENABLED=true", "KAKAO_OAUTH_ENABLED=false"),
                                   encoding="utf-8")
                manage.configure_oauth(root, values)
                manage.validate_settings(root, values)
                self.assertEqual(manage.read_env(private).get("DEBATE_ENABLED"), choice)
                self.assertEqual(private.read_text(encoding="utf-8"), text)

    def test_api_uses_debate_file_choice_and_explicit_environment_precedence(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            private = root / "backend/.env"
            original = private.read_text(encoding="utf-8")
            keys = {"KAKAO_CLIENT_ID": "fixture-id", "KAKAO_CLIENT_SECRET": "fixture-secret"}
            with patch.dict(os.environ, keys):
                for choice in ("true", "false", None):
                    with self.subTest(file_choice=choice):
                        replacement = "" if choice is None else f"DEBATE_ENABLED={choice}\n"
                        private.write_text(original.replace("DEBATE_ENABLED=true\n", replacement), encoding="utf-8")
                        manage.validate_settings(root, values)
                        self.assertEqual(manage.oauth_api_environment(root, values)["DEBATE_ENABLED"],
                                         choice or "false")
                        for override in ("true", "false"):
                            with self.subTest(override=override), patch.dict(os.environ, {"DEBATE_ENABLED": override}):
                                manage.validate_environment(values)
                                api = manage.oauth_api_environment(root, values)
                                self.assertEqual(api["DEBATE_ENABLED"], override)
                                self.assertEqual(api["ENABLE_DEV_API"], "false")
                                self.assertEqual(api["ENABLE_DEV_AUTH_BYPASS"], "false")
                                for key in ("LLM_KEY", "TMDB_KEY", "DICT_DATABASE_URL"):
                                    self.assertEqual(api[key], "")

    def test_debate_does_not_reach_maintenance_frontend_or_compose(self):
        with patch.dict(os.environ, {"DEBATE_ENABLED": "true", "NEXT_PUBLIC_DEBATE_ENABLED": "true"}, clear=True):
            self.assertEqual(manage.child_environment(config())["DEBATE_ENABLED"], "false")
            for scope in ("frontend", "compose"):
                environment = manage.child_environment(config(), scope)
                self.assertNotIn("DEBATE_ENABLED", environment)
                self.assertNotIn("NEXT_PUBLIC_DEBATE_ENABLED", environment)
            with self.assertRaises(manage.LocalError):
                manage.validate_environment(config())

    def test_invalid_debate_choices_are_refused_without_value_disclosure_or_file_changes(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            private = root / "backend/.env"
            original = private.read_text(encoding="utf-8")
            keys = {"KAKAO_CLIENT_ID": "fixture-id", "KAKAO_CLIENT_SECRET": "fixture-secret"}
            for invalid in ("", "TRUE", "1", "invalid-sensitive-value"):
                with self.subTest(value=invalid):
                    private.write_text(original.replace("DEBATE_ENABLED=true\n", f"DEBATE_ENABLED={invalid}\n"),
                                       encoding="utf-8")
                    before = private.read_bytes()
                    for action in (lambda: manage.validate_settings(root, values),
                                   lambda: manage.configure_oauth(root, values)):
                        with self.assertRaises(manage.LocalError) as error:
                            action()
                        self.assertIn("DEBATE_ENABLED", str(error.exception))
                        self.assertNotIn("invalid-sensitive-value", str(error.exception))
                        self.assertEqual(private.read_bytes(), before)
                    private.write_text(original, encoding="utf-8")
                    with patch.dict(os.environ, {**keys, "DEBATE_ENABLED": invalid}):
                        for action in (lambda: manage.validate_environment(values),
                                       lambda: manage.oauth_api_environment(root, values)):
                            with self.assertRaises(manage.LocalError) as error:
                                action()
                            self.assertIn("DEBATE_ENABLED", str(error.exception))
                            self.assertNotIn("invalid-sensitive-value", str(error.exception))

    def test_debate_setting_is_rejected_in_frontend_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            public = root / "frontend/.env.local"
            with public.open("a", encoding="utf-8") as stream:
                stream.write("NEXT_PUBLIC_DEBATE_ENABLED=true\n")
            with self.assertRaises(manage.LocalError):
                manage.validate_settings(root, values)

    def test_public_provider_credentials_are_rejected_and_not_forwarded(self):
        values = config()
        private = {"NEXT_PUBLIC_KAKAO_CLIENT_SECRET": "must-not-be-public",
                   "kakao_client_secret": "lowercase-secret"}
        with patch.dict(os.environ, private, clear=True):
            with self.assertRaises(manage.LocalError) as error:
                manage.validate_environment(values)
            self.assertNotIn("must-not-be-public", str(error.exception))
            for scope in ("frontend", "compose"):
                environment = manage.child_environment(values, scope)
                self.assertNotIn("NEXT_PUBLIC_KAKAO_CLIENT_SECRET", environment)
                self.assertNotIn("kakao_client_secret", environment)

    def test_configure_oauth_preserves_provider_lines_local_passwords_and_extra_settings(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()) as output:
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            local_before = (root / "local/.env").read_bytes()
            private = root / "backend/.env"
            text = private.read_text(encoding="utf-8").replace("ENABLE_DEV_API=false", "ENABLE_DEV_API=true")
            text = text.replace("KAKAO_OAUTH_ENABLED=true", "KAKAO_OAUTH_ENABLED=false")
            text = text.replace("KAKAO_CLIENT_ID=\n", 'KAKAO_CLIENT_ID="fixture-private-id"\n')
            text = text.replace("KAKAO_CLIENT_SECRET=\n", 'KAKAO_CLIENT_SECRET="fixture-private-secret"\n')
            text += "OTHER_SETTING='preserve exactly'\n"
            private.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
            with self.assertRaises(manage.LocalError):
                manage.validate_settings(root, values)
            manage.configure_oauth(root, values)
            manage.validate_settings(root, values)
            after = private.read_bytes()
            self.assertIn(b'KAKAO_CLIENT_ID="fixture-private-id"\r\n', after)
            self.assertIn(b'KAKAO_CLIENT_SECRET="fixture-private-secret"\r\n', after)
            self.assertIn(b"OTHER_SETTING='preserve exactly'\r\n", after)
            self.assertEqual((root / "local/.env").read_bytes(), local_before)
            self.assertNotIn("fixture-private-secret", output.getvalue())
            self.assertEqual(list((root / "backend").glob(".env.oauth-*.tmp")), [])

    def test_configure_oauth_refuses_database_mismatch_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            private = root / "backend/.env"
            text = private.read_text(encoding="utf-8").replace("/me_nu_team_test", "/me_nu")
            private.write_text(text, encoding="utf-8")
            before = private.read_bytes()
            with self.assertRaises(manage.LocalError):
                manage.configure_oauth(root, values)
            self.assertEqual(private.read_bytes(), before)

    def test_content_snapshot_setting_reaches_only_api_and_preserves_preparation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            private = root / "backend/.env"
            with private.open("a", encoding="utf-8") as stream:
                stream.write("LOCAL_CONTENT_AS_OF=2026-11-16T12:00:00+09:00\n")
            keys = {"KAKAO_CLIENT_ID": "fixture-id", "KAKAO_CLIENT_SECRET": "fixture-secret"}
            with patch.dict(os.environ, keys):
                api = manage.oauth_api_environment(root, values)
                self.assertEqual(api["LOCAL_CONTENT_AS_OF"], "2026-11-16T12:00:00+09:00")
                with patch.dict(os.environ, {"LOCAL_CONTENT_AS_OF": "2026-11-17T00:00:00Z",
                                             "NEXT_PUBLIC_LOCAL_CONTENT_AS_OF": "must-not-leak"}):
                    self.assertEqual(manage.oauth_api_environment(root, values)["LOCAL_CONTENT_AS_OF"],
                                     "2026-11-17T00:00:00Z")
                    for scope in ("frontend", "compose"):
                        environment = manage.child_environment(values, scope)
                        self.assertNotIn("LOCAL_CONTENT_AS_OF", environment)
                        self.assertNotIn("NEXT_PUBLIC_LOCAL_CONTENT_AS_OF", environment)
                    self.assertEqual(manage.child_environment(values)["LOCAL_CONTENT_AS_OF"], "")
                    with self.assertRaises(manage.LocalError):
                        manage.validate_environment(values)
            manage.configure_oauth(root, values)
            self.assertEqual(manage.read_env(private)["LOCAL_CONTENT_AS_OF"],
                             "2026-11-16T12:00:00+09:00")

    def test_content_snapshot_is_rejected_in_frontend_settings(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.object(manage, "check_tools"), redirect_stdout(io.StringIO()):
            root = Path(directory)
            manage.setup(root, install=False)
            values = manage.load_config(root)
            public = root / "frontend/.env.local"
            with public.open("a", encoding="utf-8") as stream:
                stream.write("NEXT_PUBLIC_LOCAL_CONTENT_AS_OF=2026-11-16T12:00:00+09:00\n")
            with self.assertRaises(manage.LocalError):
                manage.validate_settings(root, values)

    def test_no_reset_or_volume_delete_command(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            manage.parser().parse_args(["reset"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            manage.parser().parse_args(["stop", "--volumes"])


if __name__ == "__main__":
    unittest.main()

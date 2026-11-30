"""Isolation regressions using synthetic values and Compose rendering only.

No Docker daemon, real environment file, service credentials, database, or
network connection is used. Runtime probes are mocked at their read boundary.
"""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


DIRECTORY = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("checking_isolated_manage_under_test", DIRECTORY / "manage.py")
manage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manage)

NEW_DB_PASSWORD = "0123456789abcdef" * 4
NEW_REDIS_PASSWORD = "fedcba9876543210" * 4
PRODUCTION_DB_PASSWORD = "13579bdf02468ace" * 4
PRODUCTION_REDIS_PASSWORD = "eca86420fdb97531" * 4


def synthetic_values():
    result = {}
    for line in (DIRECTORY / ".env.example").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            result[key] = value
    result.update({
        manage.PREFIX + "IMAGE_TAG": "a" * 40,
        manage.PREFIX + "POSTGRES_PASSWORD": NEW_DB_PASSWORD,
        manage.PREFIX + "REDIS_PASSWORD": NEW_REDIS_PASSWORD,
    })
    return result


def production_containers():
    result = []
    for index, name in enumerate(manage.PRODUCTION):
        result.append({
            "Name": "/" + name,
            "Id": "synthetic-production-container-" + str(index),
            "Image": "sha256:" + str(index + 1) * 64,
            "State": {"Running": True, "StartedAt": "2026-11-23T00:00:00Z"},
            "Config": {"Env": []},
            "NetworkSettings": {"Networks": {"me-nu-checking_data": {}}},
            "Mounts": [],
        })
    result[0]["Config"]["Env"] = [
        "DATABASE_URL=postgresql+psycopg://me_nu_checking:"
        + PRODUCTION_DB_PASSWORD + "@postgres:5432/me_nu_checking",
        "REDIS_URL=redis://:" + PRODUCTION_REDIS_PASSWORD + "@redis:6379/0",
    ]
    result[1]["Mounts"] = [{"Name": "me-nu-checking_postgres-data"}]
    result[2]["Mounts"] = [{"Name": "me-nu-checking_redis-data"}]
    return result


class RenderedConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("docker") is None:
            raise unittest.SkipTest("Docker Compose CLI is unavailable; no daemon is required.")
        cls.values = synthetic_values()
        manage.validate_values(cls.values)
        with tempfile.TemporaryDirectory(prefix="checking-isolation-compose-") as directory:
            env_file = Path(directory) / "synthetic.env"
            env_file.write_text("".join(f"{key}={value}\n" for key, value in cls.values.items()), encoding="utf-8")
            env_file.chmod(0o600)
            with patch.object(manage, "ENV_FILE", env_file):
                # `config` is a client-side render; never call `up`, inspect or exec.
                cls.config = json.loads(manage.compose("config", "--format", "json"))

    def assert_mutation_rejected(self, mutate):
        config = deepcopy(self.config)
        mutate(config)
        with self.assertRaises(manage.GuardError):
            manage.validate_config(config, self.values)

    def test_actual_manifest_uses_separate_stores_and_pinned_migration(self):
        manage.validate_config(deepcopy(self.config), self.values)
        self.assertEqual(self.config["services"]["migrate"]["command"][-1], manage.REVISION)
        self.assertEqual(self.config["networks"]["data"]["name"], manage.PROJECT + "_data")
        self.assertNotIn("external", self.config["networks"]["data"])

    def test_rejects_production_database_or_redis_for_either_backend(self):
        for service in ("api", "migrate"):
            for key, value in (
                ("DATABASE_URL", "postgresql+psycopg://me_nu_checking:synthetic@postgres:5432/me_nu_checking"),
                ("REDIS_URL", "redis://:synthetic@production-redis:6379/0"),
            ):
                with self.subTest(service=service, setting=key):
                    self.assert_mutation_rejected(
                        lambda config, s=service, k=key, v=value: config["services"][s]["environment"].update({k: v}))

    def test_rejects_legacy_project_or_reused_data_network(self):
        mutations = {
            "legacy_project": lambda c: c.update(name="me-nu-checking"),
            "main_project": lambda c: c.update(name="me-nu-main"),
            "legacy_network": lambda c: c["networks"]["data"].update(name="me-nu-checking_data"),
            "external_network": lambda c: c["networks"]["data"].update(external=True),
            "non_internal_network": lambda c: c["networks"]["data"].update(internal=False),
            "extra_api_network": lambda c: c["services"]["api"]["networks"].update({"production": None}),
        }
        for label, mutate in mutations.items():
            with self.subTest(mutation=label):
                self.assert_mutation_rejected(mutate)

    def test_rejects_production_volume_aliases_and_bind_mounts(self):
        for name in ("postgres", "redis"):
            with self.subTest(service=name, mutation="legacy_volume"):
                self.assert_mutation_rejected(
                    lambda c, n=name: c["volumes"][n + "-data"].update(name="me-nu-checking_" + n + "-data"))
            with self.subTest(service=name, mutation="external_volume"):
                self.assert_mutation_rejected(lambda c, n=name: c["volumes"][n + "-data"].update(external=True))
            with self.subTest(service=name, mutation="host_mount"):
                self.assert_mutation_rejected(
                    lambda c, n=name: c["services"][n]["volumes"][0].update(type="bind", source="/production/data"))

    def test_rejects_database_or_redis_host_ports(self):
        for name, port in (("postgres", 5432), ("redis", 6379)):
            with self.subTest(service=name):
                self.assert_mutation_rejected(lambda c, n=name, p=port: c["services"][n].update(
                    ports=[{"target": p, "published": str(p), "host_ip": "127.0.0.1"}]))

    def test_rejects_api_public_bind_or_existing_service_ports(self):
        for change in ({"host_ip": "0.0.0.0"}, {"published": "8002"}, {"published": "8003"}):
            with self.subTest(change=change):
                self.assert_mutation_rejected(lambda c, v=change: c["services"]["api"]["ports"][0].update(v))

    def test_rejects_backend_mounts_and_shared_evaluation_artifacts(self):
        for name in ("api", "migrate"):
            with self.subTest(service=name, mutation="mount"):
                self.assert_mutation_rejected(lambda c, n=name: c["services"][n].update(
                    volumes=[{"type": "bind", "source": "/production/secrets", "target": "/app/shared", "read_only": True}]))
            with self.subTest(service=name, mutation="evaluation"):
                self.assert_mutation_rejected(lambda c, n=name: c["services"][n]["environment"].update(
                    ADMIN_SERVICE_EVALUATION_PATH="/app/shared/service-evaluation.json"))

    def test_rejects_unpinned_migration_and_skipping_startup_migration(self):
        for revision in ("head", "heads", "d7b3e9a1c452"):
            with self.subTest(revision=revision):
                self.assert_mutation_rejected(lambda c, r=revision: c["services"]["migrate"].update(
                    command=["python", "-m", "alembic", "upgrade", r]))
        self.assert_mutation_rejected(lambda c: c["services"]["api"]["depends_on"].pop("migrate"))

    def test_rejects_legacy_sessions_preview_and_development_bypasses(self):
        changes = {
            "SESSION_COOKIE_NAME": "menu_checking_session",
            "REDIS_KEY_PREFIX": "me_nu_checking",
            "SESSION_COOKIE_SECURE": "false",
            "CHECKING_CAROUSEL_TEST_PREVIEW_ENABLED": "true",
            "ENABLE_DEV_API": "true",
            "ENABLE_DEV_AUTH_BYPASS": "true",
        }
        for setting, value in changes.items():
            with self.subTest(setting=setting):
                self.assert_mutation_rejected(lambda c, k=setting, v=value: c["services"]["api"]["environment"].update({k: v}))

    def test_rejects_paid_keys_or_operational_dictionary_connections(self):
        for name in ("api", "migrate"):
            for key in ("OPENAI_API_KEY", "LLM_KEY", "TMDB_KEY", "DICT_DATABASE_URL"):
                with self.subTest(service=name, setting=key):
                    self.assert_mutation_rejected(lambda c, n=name, k=key: c["services"][n]["environment"].update({k: "synthetic-enabled"}))

    def test_rejects_host_namespaces_and_nonlocal_volume_driver(self):
        for key in ("pid", "ipc", "userns_mode"):
            with self.subTest(namespace=key):
                self.assert_mutation_rejected(lambda c, k=key: c["services"]["api"].update({k: "host"}))
        self.assert_mutation_rejected(lambda c: c["volumes"]["postgres-data"].update(driver="production-storage"))
        self.assert_mutation_rejected(lambda c: c["services"]["api"]["environment"].update(CHAT_DAILY_TOTAL_LIMIT="0"))


class EnvironmentAndInitializationTests(unittest.TestCase):
    def test_inherited_compose_docker_and_isolated_values_are_removed(self):
        with patch.dict(os.environ, {
            "COMPOSE_PROJECT_NAME": "me-nu-main",
            "COMPOSE_FILE": "production.yaml",
            "DOCKER_HOST": "tcp://production:2375",
            "DOCKER_CONTEXT": "production",
            manage.PREFIX + "POSTGRES_PASSWORD": "synthetic-override",
            "ISOLATION_TEST_KEEP": "ordinary-value",
        }, clear=True):
            self.assertEqual(manage.clean_environment(), {"ISOLATION_TEST_KEEP": "ordinary-value"})

    def test_run_uses_scrubbed_environment_and_withholds_command_error(self):
        result = subprocess.CompletedProcess(["docker"], 1, "sensitive synthetic stdout", "sensitive synthetic stderr")
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://production:2375"}), patch.object(
                manage.subprocess, "run", return_value=result) as execute:
            with self.assertRaises(manage.GuardError) as error:
                manage.run(["docker", "--context", "default", "compose", "config"])
        self.assertNotIn("DOCKER_HOST", execute.call_args.kwargs["env"])
        self.assertNotIn("sensitive", str(error.exception))
        self.assertTrue(execute.call_args.kwargs["capture_output"])

    def test_initialize_creates_new_private_values_without_docker(self):
        with tempfile.TemporaryDirectory(prefix="checking-isolation-init-") as directory:
            target = Path(directory) / ".env"
            with patch.object(manage, "ENV_FILE", target), patch.object(
                    manage.secrets, "token_hex", side_effect=[NEW_DB_PASSWORD, NEW_REDIS_PASSWORD]), patch.object(
                    manage, "docker", side_effect=AssertionError("Initialization must not call Docker")), redirect_stdout(io.StringIO()) as output:
                manage.initialize("b" * 40)
            values = manage.read_values(target)
            self.assertEqual(values[manage.PREFIX + "IMAGE_TAG"], "b" * 40)
            self.assertNotEqual(values[manage.PREFIX + "POSTGRES_PASSWORD"], values[manage.PREFIX + "REDIS_PASSWORD"])
            self.assertNotIn(NEW_DB_PASSWORD, output.getvalue())
            self.assertNotIn(NEW_REDIS_PASSWORD, output.getvalue())
            if os.name != "nt":
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_initialize_refuses_to_overwrite_existing_environment(self):
        with tempfile.TemporaryDirectory(prefix="checking-isolation-existing-") as directory:
            target = Path(directory) / ".env"
            original = b"existing deployment settings must remain unchanged\n"
            target.write_bytes(original)
            with patch.object(manage, "ENV_FILE", target), patch.object(manage, "docker") as docker:
                with self.assertRaises(FileExistsError):
                    manage.initialize("c" * 40)
            self.assertEqual(target.read_bytes(), original)
            docker.assert_not_called()

    def test_initialize_rejects_moving_image_tag_without_writing(self):
        with tempfile.TemporaryDirectory(prefix="checking-isolation-tag-") as directory:
            target = Path(directory) / ".env"
            with patch.object(manage, "ENV_FILE", target):
                with self.assertRaises(manage.GuardError):
                    manage.initialize("latest")
            self.assertFalse(target.exists())


class ProductionSnapshotTests(unittest.TestCase):
    def test_snapshot_returns_only_runtime_identity(self):
        with patch.object(manage, "inspect", return_value=production_containers()) as inspect:
            snapshot = manage.production_snapshot(synthetic_values())
        inspect.assert_called_once_with(*manage.PRODUCTION)
        self.assertEqual(set(snapshot), {"/" + name for name in manage.PRODUCTION})
        self.assertTrue(all(set(value) == {"id", "image", "started"} for value in snapshot.values()))
        serialized = json.dumps(snapshot)
        self.assertNotIn(PRODUCTION_DB_PASSWORD, serialized)
        self.assertNotIn(PRODUCTION_REDIS_PASSWORD, serialized)

    def test_rejects_reusing_either_production_store_password(self):
        for key, password in (
            ("POSTGRES_PASSWORD", PRODUCTION_DB_PASSWORD),
            ("REDIS_PASSWORD", PRODUCTION_REDIS_PASSWORD),
        ):
            values = synthetic_values()
            values[manage.PREFIX + key] = password
            with self.subTest(setting=key), patch.object(manage, "inspect", return_value=production_containers()):
                with self.assertRaises(manage.GuardError):
                    manage.production_snapshot(values)

    def test_rejects_production_on_new_testing_network_or_volume(self):
        for index in range(3):
            for resource in ("network", "volume"):
                containers = production_containers()
                if resource == "network":
                    containers[index]["NetworkSettings"]["Networks"][manage.PROJECT + "_data"] = {}
                else:
                    containers[index]["Mounts"].append({"Name": manage.PROJECT + "_postgres-data"})
                with self.subTest(container=index, resource=resource), patch.object(manage, "inspect", return_value=containers):
                    with self.assertRaises(manage.GuardError):
                        manage.production_snapshot(synthetic_values())

    def test_rejects_missing_or_stopped_production_services(self):
        absent = production_containers()[:-1]
        stopped = production_containers()
        stopped[0]["State"]["Running"] = False
        for label, containers in (("absent", absent), ("stopped", stopped)):
            with self.subTest(case=label), patch.object(manage, "inspect", return_value=containers):
                with self.assertRaises(manage.GuardError):
                    manage.production_snapshot(synthetic_values())


class SafeStatusAndResourceTests(unittest.TestCase):
    def test_status_excludes_redis_command_and_other_unapproved_fields(self):
        item = {"Name": manage.PROJECT + "-redis-1", "Service": "redis", "State": "running", "Health": "healthy",
                "Command": "redis-server --requirepass synthetic-password-must-not-leak",
                "Environment": {"SECRET": "synthetic-environment-must-not-leak"},
                "Labels": "synthetic-unapproved-label"}
        for raw in (json.dumps([item]), json.dumps(item), json.dumps(item) + "\n" + json.dumps(item)):
            with self.subTest(format="jsonl" if "\n" in raw else "json"):
                result = manage.status_summary(raw)
                self.assertTrue(all(set(value) == {"Name", "Service", "State", "Health"} for value in result))
                self.assertNotIn("must-not-leak", json.dumps(result))
                self.assertNotIn("synthetic-unapproved-label", json.dumps(result))

    def test_rejects_correctly_named_volume_that_binds_production_directory(self):
        volume = manage.PROJECT + "_postgres-data"
        resource = {"Labels": {"com.docker.compose.project": manage.PROJECT}, "Driver": "local",
                    "Options": {"type": "none", "o": "bind", "device": "/production/postgres"}}

        def fake_docker(*args, **kwargs):
            if args[:2] == ("network", "ls"):
                return ""
            if args[:2] == ("volume", "ls"):
                return volume + "\n"
            if args == ("volume", "inspect", volume):
                return json.dumps([resource])
            self.fail("Unexpected Docker operation: " + repr(args))

        with patch.object(manage, "docker", side_effect=fake_docker):
            with self.assertRaises(manage.GuardError):
                manage.check_existing_resources()

    def test_rejects_other_container_attached_to_test_network(self):
        network = manage.PROJECT + "_data"
        resource = {"Labels": {"com.docker.compose.project": manage.PROJECT}, "Driver": "bridge",
                    "Options": {}, "Internal": True,
                    "Containers": {"synthetic-main-id": {"Name": "me-nu-main-api-1"}}}

        def fake_docker(*args, **kwargs):
            if args[:2] == ("network", "ls"):
                return network + "\n"
            if args == ("network", "inspect", network):
                return json.dumps([resource])
            self.fail("Unexpected Docker operation: " + repr(args))

        with patch.object(manage, "docker", side_effect=fake_docker):
            with self.assertRaises(manage.GuardError):
                manage.check_existing_resources()

    def test_rejects_another_container_using_test_named_volume(self):
        volume = manage.PROJECT + "_postgres-data"
        resource = {"Labels": {"com.docker.compose.project": manage.PROJECT}, "Driver": "local", "Options": None}

        def fake_docker(*args, **kwargs):
            if args[:2] == ("network", "ls"):
                return ""
            if args[:2] == ("volume", "ls"):
                return volume + "\n"
            if args == ("volume", "inspect", volume):
                return json.dumps([resource])
            if args[:2] == ("ps", "-a"):
                return "me-nu-checking-postgres-1\n"
            self.fail("Unexpected Docker operation: " + repr(args))

        with patch.object(manage, "docker", side_effect=fake_docker):
            with self.assertRaises(manage.GuardError):
                manage.check_existing_resources()


if __name__ == "__main__":
    unittest.main()

"""Prepare and inspect a new Checking stack; never switch traffic or touch legacy stores.

Only the new project can be started. No stop/down, production restore, seed,
proxy edit, scheduler activation, or arbitrary Compose arguments are exposed.
Docker output is kept in memory because rendered configuration contains secrets.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = Path(__file__).resolve().parent
PROJECT = "me-nu-checking-isolated"
DATABASE = "me_nu_checking_isolated"
PREFIX = "ISOLATED_CHECKING_"
REVISION = "b7d4e2a9c601"
MANIFEST = ROOT / "compose.checking-isolated.yaml"
ENV_FILE = DIRECTORY / ".env"
PRODUCTION = ("me-nu-main-api-1", "me-nu-checking-postgres-1", "me-nu-checking-redis-1")
KEYS = {PREFIX + key for key in (
    "IMAGE_TAG", "POSTGRES_PASSWORD", "REDIS_PASSWORD", "FORWARDED_ALLOW_IPS",
    "KAKAO_OAUTH_ENABLED", "KAKAO_CLIENT_ID", "KAKAO_CLIENT_SECRET",
    "NAVER_OAUTH_ENABLED", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET",
)}


class GuardError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise GuardError(message)


def validate_values(values):
    require(set(values) == KEYS, "Use exactly the keys in this directory's .env.example.")
    require(all(isinstance(v, str) and not re.search(r"[\s\"'`$#\\]", v) for v in values.values()),
            "Environment values must be single unquoted values without shell substitutions.")
    require(re.fullmatch(r"[a-f0-9]{40}", values[PREFIX + "IMAGE_TAG"]), "A reviewed full 40-character Checking image SHA is required.")
    passwords = [values[PREFIX + name] for name in ("POSTGRES_PASSWORD", "REDIS_PASSWORD")]
    require(all(re.fullmatch(r"[a-f0-9]{64}", v) and len(set(v)) >= 8 for v in passwords)
            and passwords[0] != passwords[1], "Use independent random 64-character hex store passwords.")
    try:
        addresses = values[PREFIX + "FORWARDED_ALLOW_IPS"].split(",")
        require(bool(addresses) and all(not ipaddress.ip_address(v).is_unspecified for v in addresses), "Invalid proxy trust list.")
    except ValueError:
        raise GuardError("Use exact trusted proxy IP addresses, never a wildcard.") from None
    for provider in ("KAKAO", "NAVER"):
        enabled = values[PREFIX + provider + "_OAUTH_ENABLED"]
        require(enabled in ("true", "false"), "OAuth flags must be true or false.")
        require(enabled != "true" or all(values[PREFIX + provider + "_" + field] for field in ("CLIENT_ID", "CLIENT_SECRET")),
                "Enabled OAuth providers require their dedicated configured credentials.")
    return values


def read_values(path=ENV_FILE):
    require(path.is_file() and not path.is_symlink(), "Create a private .env with init first.")
    require(os.name == "nt" or path.stat().st_mode & 0o077 == 0, "The environment file must have permissions 0600.")
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition("=")
        require(separator and key not in values, "Invalid or repeated environment assignment.")
        values[key] = value
    return validate_values(values)


def clean_environment():
    return {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "DOCKER_", PREFIX))}


def run(arguments, timeout=30):
    try:
        result = subprocess.run(arguments, cwd=ROOT, env=clean_environment(), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise GuardError("Command unavailable or timed out; raw output suppressed.") from None
    require(result.returncode == 0, "Docker command failed; raw output suppressed to protect credentials.")
    return result.stdout


def docker(*arguments, timeout=30):
    return run(["docker", "--context", "default", *arguments], timeout)


def compose(*arguments, timeout=30):
    return docker("compose", "--env-file", str(ENV_FILE), "-p", PROJECT, "-f", str(MANIFEST), *arguments, timeout=timeout)


def validate_config(config, values):
    require(config.get("name") == PROJECT, "Unexpected project name.")
    services = config.get("services", {})
    require(set(services) == {"postgres", "redis", "migrate", "api"}, "Only isolated stores, migration and API are allowed.")
    require(set(config.get("volumes", {})) == {"postgres-data", "redis-data"}, "Unexpected volumes.")
    require(set(config.get("networks", {})) == {"data", "egress"}, "Unexpected networks.")
    for category, names in (("volumes", ("postgres-data", "redis-data")), ("networks", ("data", "egress"))):
        for name in names:
            definition = config[category][name]
            require(definition.get("name") == f"{PROJECT}_{name}" and not definition.get("external")
                    and not definition.get("driver_opts")
                    and definition.get("driver", "local" if category == "volumes" else "bridge") == ("local" if category == "volumes" else "bridge"), "Resources must belong exclusively to the isolated project.")
    require(config["networks"]["data"].get("internal") is True, "The database network must be internal.")
    db = f"postgresql+psycopg://{DATABASE}:{values[PREFIX + 'POSTGRES_PASSWORD']}@postgres:5432/{DATABASE}"
    redis = f"redis://:{values[PREFIX + 'REDIS_PASSWORD']}@redis:6379/0"
    fixed = {"DATABASE_URL": db, "REDIS_URL": redis, "MENU_DEPLOYMENT_ENV": "checking",
             "SESSION_BACKEND": "redis", "REDIS_KEY_PREFIX": DATABASE,
             "SESSION_COOKIE_NAME": "menu_checking_isolated_session", "SESSION_COOKIE_SECURE": "true",
             "ENABLE_DEV_API": "false", "ENABLE_DEV_AUTH_BYPASS": "false",
             "CHECKING_CAROUSEL_TEST_PREVIEW_ENABLED": "false", "DATABASE_ECHO": "false",
             "FRONTEND_ORIGINS": "https://checking.me-nu.kr,https://api.checking.me-nu.kr",
             "OAUTH_FRONTEND_ORIGIN": "https://checking.me-nu.kr", "OAUTH_PUBLIC_API_ORIGIN": "https://api.checking.me-nu.kr",
             "LLM_KEY": "", "OPENAI_API_KEY": "", "TMDB_KEY": "", "DICT_DATABASE_URL": ""}
    for name, service in services.items():
        require(not any(service.get(k) for k in ("build", "extends", "container_name", "privileged", "network_mode", "volumes_from", "devices", "env_file", "entrypoint", "extra_hosts", "links", "external_links", "configs", "secrets", "cap_add", "pid", "ipc", "userns_mode")), "Unsafe service override.")
        require(set(service.get("networks", {})) == ({"data", "egress"} if name == "api" else {"data"}), "Unexpected network attachment.")
        maximum, cpu = {"api": (512, .5), "migrate": (256, .25), "postgres": (512, .35), "redis": (128, .15)}[name]
        require(0 < int(service.get("mem_limit", 0)) <= maximum * 1024**2 and 0 < float(service.get("cpus", 0)) <= cpu, "Missing resource bounds.")
        require(name == "api" or not service.get("ports"), "Only the API may publish a port.")
        if name in ("api", "migrate"):
            env = service.get("environment", {})
            require(all(str(env.get(k)) == v for k, v in fixed.items()), "Backend environment violates isolation or feature guards.")
            require(not env.get("ADMIN_RECOMMENDATION_EVALUATION_PATH") and not env.get("ADMIN_SERVICE_EVALUATION_PATH"), "Do not share evaluation artifacts.")
            require(env.get("CHAT_DAILY_TOTAL_LIMIT") == ("100" if name == "api" else None), "Only the API may receive the fixed daily question limit of 100.")
            require(service.get("image") == "me-nu-backend-checking:" + values[PREFIX + "IMAGE_TAG"], "Unexpected API image.")
            require(service.get("read_only") and service.get("init") and "ALL" in service.get("cap_drop", []) and "no-new-privileges:true" in service.get("security_opt", []), "Missing backend hardening.")
            require(not service.get("volumes"), "Backend must not mount production files or stores.")
            require(env.get("FORWARDED_ALLOW_IPS") == values[PREFIX + "FORWARDED_ALLOW_IPS"], "Unexpected proxy trust.")
            for provider in ("KAKAO", "NAVER"):
                for field in ("OAUTH_ENABLED", "CLIENT_ID", "CLIENT_SECRET"):
                    require(env.get(provider + "_" + field) == values[PREFIX + provider + "_" + field], "Unexpected OAuth configuration.")
    require(services["migrate"].get("command") == ["python", "-m", "alembic", "upgrade", REVISION], "Only the reviewed migration revision is allowed.")
    require(not services["api"].get("command"), "The API must keep its reviewed image command.")
    for name, condition in {"postgres": "service_healthy", "redis": "service_healthy", "migrate": "service_completed_successfully"}.items():
        require(services["api"].get("depends_on", {}).get(name, {}).get("condition") == condition, "Missing API startup dependency.")
    ports = services["api"].get("ports", [])
    require(len(ports) == 1 and ports[0].get("host_ip") == "127.0.0.1" and str(ports[0].get("published")) == "8004" and ports[0].get("target") == 8000, "Only loopback port 8004 is allowed.")
    for name, target in (("postgres", "/var/lib/postgresql/data"), ("redis", "/data")):
        mounts = services[name].get("volumes", [])
        require(len(mounts) == 1 and mounts[0].get("type") == "volume" and mounts[0].get("source") == name + "-data" and mounts[0].get("target") == target, "Store mount is not isolated.")
    pg = services["postgres"]
    require(pg.get("environment") == {"POSTGRES_USER": DATABASE, "POSTGRES_DB": DATABASE, "POSTGRES_PASSWORD": values[PREFIX + "POSTGRES_PASSWORD"]}, "Unexpected database identity.")
    require(pg.get("image") == "pgvector/pgvector:pg17" and pg.get("command") == ["postgres", "-c", "shared_buffers=128MB", "-c", "max_connections=30"], "Unexpected PostgreSQL configuration.")
    require(services["redis"].get("image") == "redis:8.2-alpine" and services["redis"].get("environment", {}).get("REDISCLI_AUTH") == values[PREFIX + "REDIS_PASSWORD"], "Unexpected Redis configuration.")
    require(services["redis"].get("command") == ["redis-server", "--requirepass", values[PREFIX + "REDIS_PASSWORD"], "--appendonly", "yes", "--appendfsync", "always", "--maxmemory", "48mb", "--maxmemory-policy", "noeviction"], "Unexpected Redis persistence or credentials.")


def inspect(*names):
    return json.loads(docker("inspect", *names))


def container_env(container):
    return dict(value.split("=", 1) for value in container["Config"].get("Env", []) if "=" in value)


def production_snapshot(values):
    containers = inspect(*PRODUCTION)
    require(len(containers) == 3 and all(c["State"]["Running"] for c in containers), "All known Main stores and API must be running before a parallel start.")
    main_env = container_env(containers[0])
    main_db = urlsplit(main_env.get("DATABASE_URL", ""))
    main_redis = urlsplit(main_env.get("REDIS_URL", ""))
    require(main_db.path == "/me_nu_checking" and main_db.hostname == "postgres" and main_redis.hostname == "redis", "Main storage topology changed; review before proceeding.")
    require(values[PREFIX + "POSTGRES_PASSWORD"] != main_db.password and values[PREFIX + "REDIS_PASSWORD"] != main_redis.password, "New credentials must not reuse production store credentials.")
    for container in containers:
        require(not any(n.startswith(PROJECT + "_") for n in container["NetworkSettings"]["Networks"]), "Production is attached to the proposed test network.")
        require(not any(m.get("Name", "").startswith(PROJECT + "_") for m in container.get("Mounts", [])), "Production uses a proposed test volume.")
    return {c["Name"]: {"id": c["Id"], "image": c["Image"], "started": c["State"]["StartedAt"]} for c in containers}


def check_existing_resources():
    for kind, names in (("network", ("data", "egress")), ("volume", ("postgres-data", "redis-data"))):
        existing = set(docker(kind, "ls", "--format", "{{.Name}}").splitlines())
        for suffix in names:
            name = f"{PROJECT}_{suffix}"
            if name in existing:
                resource = json.loads(docker(kind, "inspect", name))[0]
                require(resource.get("Labels", {}).get("com.docker.compose.project") == PROJECT, "Resource-name collision with another deployment.")
                if kind == "network":
                    require(resource.get("Driver") == "bridge" and not resource.get("Options"), "Unexpected runtime network driver/options.")
                    require(resource.get("Internal") is (suffix == "data"), "Unexpected runtime network visibility.")
                    for endpoint in resource.get("Containers", {}).values():
                        require(endpoint.get("Name", "") in {f"{PROJECT}-{s}-1" for s in ("api", "migrate", "postgres", "redis")}, "An external container is attached to the test network.")
                else:
                    require(resource.get("Driver") == "local" and not resource.get("Options"), "Existing isolated volume must not bind another data directory.")
                    attached = docker("ps", "-a", "--filter", "volume=" + name, "--format", "{{.Names}}").splitlines()
                    service = "postgres" if suffix == "postgres-data" else "redis"
                    require(set(attached) <= {f"{PROJECT}-{service}-1"}, "Another container uses the proposed test volume.")


def verify_runtime(values):
    before = production_snapshot(values)
    check_existing_resources()
    containers = inspect(*(f"{PROJECT}-{name}-1" for name in ("api", "postgres", "redis")))
    config = json.loads(compose("config", "--format", "json"))
    validate_config(config, values)
    legacy_sources = {m["Source"] for c in inspect(*PRODUCTION) for m in c.get("Mounts", [])}
    reviewed_image = json.loads(docker("image", "inspect", "me-nu-backend-checking:" + values[PREFIX + "IMAGE_TAG"]))[0]["Id"]
    for container in containers:
        name = container["Config"].get("Labels", {}).get("com.docker.compose.service")
        require(container["Config"].get("Labels", {}).get("com.docker.compose.project") == PROJECT and name in ("api", "postgres", "redis"), "Unexpected running project identity.")
        expected = {f"{PROJECT}_data", f"{PROJECT}_egress"} if name == "api" else {f"{PROJECT}_data"}
        require(set(container["NetworkSettings"]["Networks"]) == expected, "Running container is attached to an unexpected network.")
        require(container["State"]["Running"] and container["State"].get("Health", {}).get("Status") == "healthy", "An isolated service is not healthy.")
        actual_env = container_env(container)
        require(all(actual_env.get(k) == str(v) for k, v in config["services"][name].get("environment", {}).items()), "Running environment differs from the validated isolated configuration.")
        if name == "api":
            require(container["Image"] == reviewed_image and not container.get("Mounts"), "Running API image or mounts differ from the reviewed candidate.")
        else:
            require({m.get("Name") for m in container.get("Mounts", [])} == {f"{PROJECT}_{name}-data"}, "Running store volume is not isolated.")
            require(not legacy_sources.intersection(m["Source"] for m in container.get("Mounts", [])), "Running isolated store shares a production mount source.")
    # Cluster identity makes the verification independent of database naming.
    ids = []
    for name, database in ((PRODUCTION[1], "me_nu_checking"), (f"{PROJECT}-postgres-1", DATABASE)):
        ids.append(docker("exec", name, "psql", "-X", "-U", database, "-d", database, "-Atqc", "SELECT system_identifier FROM pg_control_system()").strip())
    require(all(re.fullmatch(r"[0-9]+", value) for value in ids) and ids[0] != ids[1], "PostgreSQL cluster identities must differ.")
    revision = docker("exec", f"{PROJECT}-postgres-1", "psql", "-X", "-U", DATABASE, "-d", DATABASE, "-Atqc", "SELECT version_num FROM alembic_version ORDER BY version_num").strip()
    require(revision == REVISION, "Isolated schema revision does not match the reviewed target.")
    docker("exec", f"{PROJECT}-api-1", "python", "-c",
           "import urllib.request; [urllib.request.urlopen('http://127.0.0.1:8000'+p,timeout=5).read() for p in ('/health','/health/db','/health/redis')]")
    require(before == production_snapshot(values), "Production container identity changed during verification.")
    return {"isolatedStoresVerified": True, "differentPostgresClusters": True, "revision": revision,
            "productionContainersUnchanged": True, "trafficSwitchChecked": False, "seedDataChecked": False}


def status_summary(raw):
    # Compose may return a JSON array or newline-delimited objects. Command is
    # intentionally excluded: Redis's command contains its password.
    try:
        items = json.loads(raw)
        if isinstance(items, dict):
            items = [items]
    except ValueError:
        items = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return [{key: item.get(key) for key in ("Name", "Service", "State", "Health")} for item in items]


def initialize(image_tag):
    template = (DIRECTORY / ".env.example").read_text(encoding="utf-8")
    require(re.fullmatch(r"[a-f0-9]{40}", image_tag or ""), "init requires a reviewed full Checking image SHA.")
    for key, value in {"IMAGE_TAG": image_tag, "POSTGRES_PASSWORD": secrets.token_hex(32), "REDIS_PASSWORD": secrets.token_hex(32)}.items():
        template, count = re.subn(r"(?m)^" + PREFIX + key + r"=.*$", PREFIX + key + "=" + value, template)
        require(count == 1, "Environment template mismatch.")
    descriptor = os.open(ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(template)
    print("Created private isolated environment. No Docker or production action performed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "check", "start", "status", "verify"))
    parser.add_argument("--image-tag")
    args = parser.parse_args()
    try:
        if args.action == "init":
            initialize(args.image_tag)
            return
        require(args.image_tag is None, "--image-tag is only accepted with init.")
        values = read_values()
        config = json.loads(compose("config", "--format", "json"))
        validate_config(config, values)
        if args.action == "check":
            print("Isolated configuration valid. Runtime, data readiness and traffic switch are NOT verified.")
        elif args.action == "status":
            print(json.dumps(status_summary(compose("ps", "-a", "--format", "json"))))
        elif args.action == "verify":
            print(json.dumps(verify_runtime(values)))
        elif args.action == "start":
            before = production_snapshot(values)
            check_existing_resources()
            docker("image", "inspect", "me-nu-backend-checking:" + values[PREFIX + "IMAGE_TAG"])
            # No implicit backend pull/build. Only this new project may be created.
            compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "180", "api", timeout=240)
            require(before == production_snapshot(values), "Production changed during startup; no automatic rollback attempted.")
            print(json.dumps(verify_runtime(values)))
    except (GuardError, OSError, ValueError, KeyError, TypeError) as error:
        # JSON/OS exceptions may contain inputs. Only known GuardError text is safe.
        print(str(error) if isinstance(error, GuardError) else "Operation failed; details suppressed to protect credentials.", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()

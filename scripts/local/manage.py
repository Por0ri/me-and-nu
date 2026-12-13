"""Local PostgreSQL/Redis containers with host Python and Node development servers.

No reset, volume deletion, admin grants or generation worker commands are provided.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = {
    "LOCAL_PROJECT_NAME": "menu-local",
    "LOCAL_POSTGRES_DB": "me_nu_team_test",
    "LOCAL_POSTGRES_USER": "menu_local",
    "LOCAL_POSTGRES_PORT": "55433",
    "LOCAL_REDIS_PORT": "56379",
    "LOCAL_API_PORT": "8000",
    "LOCAL_FRONTEND_PORT": "3000",
}
SECRET_KEYS = ("LOCAL_POSTGRES_PASSWORD", "TEAM_LOCAL_PASSWORD")
PORT_KEYS = tuple(key for key in DEFAULTS if key.endswith("_PORT"))
PG_ROUTING_KEYS = (
    "PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD",
    "PGSERVICE", "PGSERVICEFILE", "PGPASSFILE", "PGOPTIONS",
)


class LocalError(Exception):
    """A message safe to display without credential values."""


def read_env(path: Path) -> dict[str, str]:
    """Read simple KEY=value settings, without shell or variable expansion."""
    if not path.is_file():
        raise LocalError(f"Missing {path.name}; run setup first.")
    values = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise LocalError(f"Unsupported setting format in {path.name}, line {number}.")
        if key in values:
            raise LocalError(f"Duplicate setting {key} in {path.name}.")
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise LocalError(f"Unclosed setting in {path.name}, line {number}.")
            value = value[1:-1]
        if "\x00" in value:
            raise LocalError(f"Invalid setting in {path.name}, line {number}.")
        values[key] = value
    return values



def validate_database_name(database: str) -> None:
    # Match app.seeds.team_local before migrations, rather than rejecting only
    # after a new database has already been changed.
    if (len(database) > 63 or not re.fullmatch(r"[a-z][a-z0-9_]*_test", database)
            or any(word in database for word in ("main", "prod"))):
        raise LocalError("Use a dedicated lowercase *_test database without main/prod in its name; me_nu is refused.")


def validate_config(values: dict[str, str]) -> dict[str, str]:
    required = set(DEFAULTS) | set(SECRET_KEYS)
    if set(values) != required:
        missing, extra = required - set(values), set(values) - required
        details = []
        if missing:
            details.append("missing: " + ", ".join(sorted(missing)))
        if extra:
            details.append("unsupported keys: " + ", ".join(sorted(extra)))
        raise LocalError("local/.env has " + "; ".join(details))
    if not re.fullmatch(r"menu-local(?:-[a-z0-9][a-z0-9-]{0,24})?", values["LOCAL_PROJECT_NAME"]):
        raise LocalError("LOCAL_PROJECT_NAME must be menu-local or menu-local-<suffix>.")
    validate_database_name(values["LOCAL_POSTGRES_DB"])
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", values["LOCAL_POSTGRES_USER"]):
        raise LocalError("LOCAL_POSTGRES_USER must be a simple lowercase PostgreSQL identifier.")
    for key in PORT_KEYS:
        value = values[key]
        if not re.fullmatch(r"[0-9]{4,5}", value) or not 1024 <= int(value) <= 65535:
            raise LocalError(f"{key} must be an unprivileged port between 1024 and 65535.")
    if len({int(values[key]) for key in PORT_KEYS}) != len(PORT_KEYS):
        raise LocalError("Local DB, Redis, API and frontend ports must be different.")
    for key in SECRET_KEYS:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", values[key]):
            raise LocalError(f"{key} must contain 20-128 URL-safe letters, digits, underscores or hyphens.")
    return values


def load_config(root: Path = ROOT) -> dict[str, str]:
    return validate_config(read_env(root / "local" / ".env"))


def expected_settings(config: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    user = quote(config["LOCAL_POSTGRES_USER"], safe="")
    password = quote(config["LOCAL_POSTGRES_PASSWORD"], safe="")
    database = config["LOCAL_POSTGRES_DB"]
    frontend_origin = "http://localhost:" + config["LOCAL_FRONTEND_PORT"]
    api_origin = "http://localhost:" + config["LOCAL_API_PORT"]
    backend = {
        "DATABASE_URL": f"postgresql+psycopg://{user}:{password}@127.0.0.1:{config['LOCAL_POSTGRES_PORT']}/{database}",
        "DATABASE_ECHO": "false",
        "REDIS_URL": "redis://127.0.0.1:" + config["LOCAL_REDIS_PORT"] + "/0",
        "REDIS_KEY_PREFIX": config["LOCAL_PROJECT_NAME"],
        "SESSION_BACKEND": "redis",
        "FRONTEND_ORIGINS": frontend_origin,
        "ENABLE_DEV_API": "true",
        "ENABLE_DEV_AUTH_BYPASS": "false",
        "SESSION_COOKIE_NAME": config["LOCAL_PROJECT_NAME"].replace("-", "_") + "_session",
        "SESSION_COOKIE_SECURE": "false",
        "EVENT_DATA_SOURCE": "local_demo",
        "MENU_DEPLOYMENT_ENV": "local",
        "OAUTH_FRONTEND_ORIGIN": frontend_origin,
        "OAUTH_PUBLIC_API_ORIGIN": api_origin,
        "KAKAO_OAUTH_ENABLED": "false",
        "NAVER_OAUTH_ENABLED": "false",
        "DEBATE_ENABLED": "false",
        "LLM_KEY": "",
        "TMDB_KEY": "",
        "DICT_DATABASE_URL": "",
    }
    frontend = {
        "NEXT_PUBLIC_DEPLOY_ENV": "local",
        "NEXT_PUBLIC_API_BASE_URL": api_origin,
        "NEXT_PUBLIC_CONSUMER_DATA_MODE": "api",
        "NEXT_PUBLIC_ENABLE_LOCAL_DEMO_LOGIN": "false",
        "NEXT_PUBLIC_PIVOT_ENABLE_LOCAL_API": "true",
        "PIVOT_DEMO_ENABLED": "false",
    }
    return backend, frontend


def validate_settings(root: Path, config: dict[str, str], *, allow_missing: bool = False) -> None:
    backend, frontend = expected_settings(config)
    for relative, expected in (("backend/.env", backend), ("frontend/.env.local", frontend)):
        path = root / relative
        if allow_missing and not path.exists():
            continue
        actual = read_env(path)
        mismatch = sorted(key for key, value in expected.items() if actual.get(key) != value)
        if mismatch:
            raise LocalError(f"{relative} does not match local/.env for: {', '.join(mismatch)}. "
                             "Existing files were not overwritten; align the local settings explicitly.")


def validate_environment(config: dict[str, str], environ=None) -> None:
    environ = os.environ if environ is None else environ
    backend, frontend = expected_settings(config)
    expected = {**config, **backend, **frontend}
    mismatch = sorted(key for key, value in expected.items() if key in environ and environ[key] != value)
    routing = sorted(key for key in PG_ROUTING_KEYS if key in environ)
    if mismatch or routing:
        raise LocalError("Inherited environment conflicts with the explicit local configuration: "
                         + ", ".join(mismatch + routing)
                         + ". Remove or align these variables; values are not printed.")


def child_environment(config: dict[str, str], scope: str = "backend") -> dict[str, str]:
    backend, frontend = expected_settings(config)
    result = dict(os.environ)
    for key in set(config) | set(backend) | set(frontend):
        result.pop(key, None)
    if scope == "frontend":
        for key in ("KAKAO_CLIENT_ID", "KAKAO_CLIENT_SECRET", "NAVER_CLIENT_ID",
                    "NAVER_CLIENT_SECRET", "OPENAI_API_KEY", "TMDB_API_KEY",
                    "FIRECRAWL_API_KEY", "ADMIN_DATABASE_URL"):
            result.pop(key, None)
        result.update(frontend)
    elif scope == "compose":
        result.update({key: value for key, value in config.items() if key != "TEAM_LOCAL_PASSWORD"})
    elif scope == "backend":
        result.update(backend)
    else:
        raise LocalError("Unknown local process scope.")
    result["PYTHONUNBUFFERED"] = "1"
    result["PYTHONIOENCODING"] = "utf-8"
    result["PYTHONUTF8"] = "1"
    return result


def write_new_env(path: Path, values: dict[str, str], root: Path) -> None:
    if not path.resolve().is_relative_to(root.resolve()):
        raise LocalError("Refusing to create settings outside the checkout.")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise LocalError(f"{path.name} already exists; it was not changed.") from None
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write("# Local development only. Do not commit this file.\n")
        for key, value in values.items():
            stream.write(f"{key}={value}\n")


def executable(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise LocalError(f"{name} is not installed or is not on PATH.")
    return found


def redact(text: str, config: dict[str, str] | None) -> str:
    if config:
        for key in SECRET_KEYS:
            text = text.replace(config[key], "[redacted]")
    return text


def run_checked(arguments: list[str], *, cwd: Path = ROOT, env=None, config=None,
                label: str, timeout: int | None = None, show_output: bool = False) -> str:
    try:
        result = subprocess.run(arguments, cwd=cwd, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LocalError(f"{label} could not run ({type(error).__name__}).") from None
    if result.returncode:
        if show_output:
            print(redact(result.stdout + result.stderr, config), file=sys.stderr)
        raise LocalError(f"{label} failed (exit {result.returncode}).")
    if show_output and result.stdout:
        print(redact(result.stdout, config), end="")
    if show_output and result.stderr:
        print(redact(result.stderr, config), end="", file=sys.stderr)
    return result.stdout.strip()


def check_tools() -> None:
    if sys.version_info[:2] != (3, 13):
        raise LocalError("Run this helper with Python 3.13.")
    print("Python:", ".".join(map(str, sys.version_info[:3])))
    node = run_checked([executable("node"), "--version"], label="Node version", timeout=15)
    match = re.fullmatch(r"v([0-9]+)\.([0-9]+)\.([0-9]+)", node)
    if not match or tuple(map(int, match.groups())) < (20, 9, 0):
        raise LocalError("Node.js 20.9 or newer is required; use the documented local version.")
    print("Node:", node)
    npm = run_checked([executable("npm"), "--version"], label="npm version", timeout=15)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", npm):
        raise LocalError("Could not determine the npm version.")
    print("npm:", npm)
    version = run_checked([executable("docker"), "compose", "version", "--short"],
                          label="Docker Compose version", timeout=20)
    if (not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+[-.A-Za-z0-9]*", version)
            or int(version.lstrip("v").split(".")[0]) < 2):
        raise LocalError("Docker Compose v2 or newer is required.")
    print("Docker Compose:", version)


def require_local_docker() -> str:
    docker = executable("docker")
    context = os.environ.get("DOCKER_CONTEXT")
    host = os.environ.get("DOCKER_HOST")
    if context or not host:
        arguments = [docker, "context", "inspect"]
        if context:
            arguments.append(context)
        host = run_checked(arguments + ["--format", "{{.Endpoints.docker.Host}}"],
                           label="Docker context inspection", timeout=20)
    if not host.startswith(("npipe://", "unix://")):
        raise LocalError("Use a local Docker Desktop/Engine context (named pipe or Unix socket); remote endpoints are refused.")
    return docker


def compose_command(root: Path, config: dict[str, str]) -> list[str]:
    compose_file = root / "compose.local.yaml"
    if not compose_file.is_file():
        raise LocalError("compose.local.yaml is missing from this checkout.")
    return [require_local_docker(), "compose", "--env-file", str(root / "local" / ".env"),
            "--project-name", config["LOCAL_PROJECT_NAME"], "-f", str(compose_file)]


def backend_python(root: Path) -> Path:
    interpreter = root / "backend" / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not interpreter.is_file():
        raise LocalError("backend/.venv is missing. Run setup --install to install local dependencies.")
    version = run_checked([str(interpreter), "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"],
                          label="Backend Python version", timeout=15)
    if version != "3.13":
        raise LocalError("backend/.venv must use Python 3.13; existing environments are not replaced automatically.")
    return interpreter


def schema_revision(root: Path) -> str:
    source = (root / "backend" / "app" / "db" / "migration_policy.py").read_text(encoding="utf-8")
    match = re.search(r'^SERVICE_SCHEMA_REVISION = "([a-f0-9]+)"$', source, re.MULTILINE)
    if not match:
        raise LocalError("Cannot read the explicit service schema revision.")
    return match.group(1)


def classify_schema(relations: list[str], revisions: list[str], target: str) -> str:
    if not relations and not revisions:
        return "empty"
    if "public.alembic_version" in relations and revisions == [target]:
        return "ready"
    raise LocalError("Existing database is not empty and is not exactly at the service schema revision. "
                     "Automatic upgrade is refused; preserve the database and use a new dedicated test database.")


def setup(root: Path, *, install: bool) -> None:
    check_tools()
    local_path = root / "local" / ".env"
    config = load_config(root) if local_path.exists() else validate_config(
        {**DEFAULTS, **{key: secrets.token_urlsafe(32) for key in SECRET_KEYS}}
    )
    validate_settings(root, config, allow_missing=True)
    validate_environment(config)
    backend, frontend = expected_settings(config)
    for path, values in ((local_path, config), (root / "backend" / ".env", backend),
                         (root / "frontend" / ".env.local", frontend)):
        if not path.exists():
            write_new_env(path, values, root)
            print("Created", path.relative_to(root).as_posix(), "(values not printed).")
        else:
            print("Kept", path.relative_to(root).as_posix())
    if install:
        requirements = root / "backend" / "requirements-local.txt"
        if not requirements.is_file():
            raise LocalError("backend/requirements-local.txt is missing; installation was not started.")
        if not (root / "backend" / ".venv").exists():
            run_checked([sys.executable, "-m", "venv", str(root / "backend" / ".venv")],
                        cwd=root, label="Virtual environment creation", timeout=120)
        interpreter = backend_python(root)
        run_checked([str(interpreter), "-m", "pip", "install", "-r", str(requirements)],
                    cwd=root / "backend", env=child_environment(config), config=config,
                    label="Backend dependency installation", show_output=True)
        run_checked([executable("npm"), "ci"], cwd=root / "frontend",
                    env=child_environment(config, "frontend"), config=config,
                    label="Frontend dependency installation", show_output=True)
    print("Setup complete. No containers or application servers were started.")


def init_db(root: Path, config: dict[str, str]) -> None:
    interpreter = str(backend_python(root))
    env = child_environment(config)
    env["TEAM_LOCAL_PASSWORD"] = config["TEAM_LOCAL_PASSWORD"]
    revision = schema_revision(root)
    run_checked([interpreter, str(root / "scripts" / "local" / "db_preflight.py"),
                 "--expected-database", config["LOCAL_POSTGRES_DB"], "--revision", revision],
                cwd=root / "backend", env=env, config=config, label="Read-only database preflight",
                timeout=30, show_output=True)
    run_checked([interpreter, "-m", "alembic", "upgrade", revision], cwd=root / "backend",
                env=env, config=config, label="Explicit schema migration", show_output=True)
    run_checked([interpreter, "-m", "app.seeds.team_local", "--expected-database",
                 config["LOCAL_POSTGRES_DB"], "--apply"], cwd=root / "backend", env=env,
                config=config, label="Local team seed", show_output=True)


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def foreground(arguments: list[str], cwd: Path, env: dict[str, str], port: int, name: str) -> None:
    if port_open(port):
        raise LocalError(f"Port {port} is already in use. Stop your own {name} process or align the local port settings; no process was terminated.")
    print(f"Starting {name} on localhost:{port}. Use Ctrl+C in this terminal to stop it.", flush=True)
    try:
        result = subprocess.run(arguments, cwd=cwd, env=env)
    except KeyboardInterrupt:
        print(f"{name} interrupted.")
        return
    except OSError as error:
        raise LocalError(f"{name} could not start ({type(error).__name__}).") from None
    if result.returncode:
        raise LocalError(f"{name} exited with code {result.returncode}.")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    setup_parser = commands.add_parser("setup", help="Create missing local settings; preserve existing files")
    setup_parser.add_argument("--install", action="store_true",
                              help="Explicitly create .venv and install backend/frontend dependencies")
    for command, help_text in (
        ("check", "Check versions and settings without starting services"),
        ("up", "Start only local PostgreSQL and Redis containers"),
        ("init-db", "Initialize an empty dedicated test DB or seed the exact supported revision"),
        ("api", "Run the API in this terminal"),
        ("frontend", "Run Next.js in this terminal"),
        ("stop", "Stop PostgreSQL/Redis only; use Ctrl+C for API/frontend"),
        ("status", "Show local containers and API/frontend port availability"),
    ):
        commands.add_parser(command, help=help_text)
    return result


def main(argv: list[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    try:
        if arguments.command == "setup":
            setup(ROOT, install=arguments.install)
            return 0
        config = load_config()
        if arguments.command not in {"stop", "status"}:
            validate_settings(ROOT, config)
            validate_environment(config)
        if arguments.command == "check":
            check_tools()
            backend_python(ROOT)
            if not (ROOT / "frontend" / "node_modules").is_dir():
                raise LocalError("frontend/node_modules is missing. Run setup --install.")
            require_local_docker()
            print("Local settings match; existing files and databases were not changed.")
        elif arguments.command in {"up", "stop", "status"}:
            command = compose_command(ROOT, config)
            if arguments.command == "up":
                command += ["up", "-d", "--wait", "--wait-timeout", "60", "postgres", "redis"]
            elif arguments.command == "stop":
                command += ["stop", "postgres", "redis"]
            else:
                command += ["ps", "--all"]
            run_checked(command, cwd=ROOT, env=child_environment(config, "compose"), config=config,
                        label="Local Docker Compose", show_output=True)
            if arguments.command == "stop":
                print("DB/Redis stopped; volumes kept. Stop API/frontend with Ctrl+C in their terminals.")
            elif arguments.command == "status":
                for name, key in (("API", "LOCAL_API_PORT"), ("Frontend", "LOCAL_FRONTEND_PORT")):
                    state = "open (not a health check)" if port_open(int(config[key])) else "closed"
                    print(f"{name} localhost:{config[key]}: {state}")
        elif arguments.command == "init-db":
            init_db(ROOT, config)
        elif arguments.command == "api":
            foreground([str(backend_python(ROOT)), str(ROOT / "backend" / "scripts" / "run_local_api.py"),
                        "--port", config["LOCAL_API_PORT"]], ROOT / "backend", child_environment(config),
                       int(config["LOCAL_API_PORT"]), "API")
        elif arguments.command == "frontend":
            if not (ROOT / "frontend" / "node_modules").is_dir():
                raise LocalError("frontend/node_modules is missing. Run setup --install.")
            foreground([executable("npm"), "run", "dev", "--", "--hostname", "localhost",
                        "--port", config["LOCAL_FRONTEND_PORT"]], ROOT / "frontend",
                       child_environment(config, "frontend"), int(config["LOCAL_FRONTEND_PORT"]), "Frontend")
        return 0
    except LocalError as error:
        print("Local setup:", error, file=sys.stderr)
        return 2
    except (OSError, UnicodeError) as error:
        print(f"Local setup could not read or create its files ({type(error).__name__}); existing files were not overwritten.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Read-only guard, run with backend/.venv before any migration or seed."""
from __future__ import annotations

import argparse
import json
import os
import sys
from urllib.parse import urlsplit

from manage import LocalError, PG_ROUTING_KEYS, classify_schema, validate_database_name


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    database = args.expected_database
    try:
        validate_database_name(database)
    except LocalError as error:
        print(str(error), file=sys.stderr)
        return 2
    if any(key in os.environ for key in PG_ROUTING_KEYS):
        print("Inherited libpq routing variables are not allowed.", file=sys.stderr)
        return 2
    try:
        url = os.environ.get("DATABASE_URL", "")
        parsed = urlsplit(url)
        if (parsed.scheme != "postgresql+psycopg" or parsed.hostname != "127.0.0.1"
                or not parsed.port or parsed.path != "/" + database
                or not parsed.username or not parsed.password or parsed.query or parsed.fragment):
            raise LocalError("DATABASE_URL must explicitly select the configured loopback test database.")
        import psycopg

        dsn = url.replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                actual = connection.execute("SELECT current_database()").fetchone()[0]
                if actual != database:
                    raise LocalError("Connected database does not match the explicitly selected test database.")
                relations = [row[0] for row in connection.execute("""
                    SELECT n.nspname || '.' || c.relname
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema'
                      AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                    ORDER BY n.nspname, c.relname
                """).fetchall()]
                revisions = []
                if "public.alembic_version" in relations:
                    revisions = [row[0] for row in connection.execute(
                        "SELECT version_num FROM public.alembic_version ORDER BY version_num"
                    ).fetchall()]
                state = classify_schema(relations, revisions, args.revision)
        print(json.dumps({"database_verified": True, "schema_state": state, "target_revision": args.revision}))
        return 0
    except LocalError as error:
        print(str(error), file=sys.stderr)
        return 2
    except Exception as error:
        print(f"Read-only database check failed ({type(error).__name__}). Check local DB status, credentials and dependencies.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

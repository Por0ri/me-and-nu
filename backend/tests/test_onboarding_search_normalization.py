"""Search normalization must also fit the parser limits of Linux SQLite builds."""

import json
import sqlite3

import pytest
from sqlalchemy import column, create_engine, literal, or_, select, table

from app.repositories import onboarding_catalog_repository as works


@pytest.fixture
def shallow_sqlite():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        # Windows SQLite can parse the former deeply nested replacements.
        # A small expression limit catches that regression on either platform.
        connection.connection.driver_connection.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 32)
        yield connection
    engine.dispose()


@pytest.mark.parametrize("value, expected", [
    ("Fate/Zero", "FateZero"),
    ("Steins;Gate", "SteinsGate"),
    ("마법소녀 마도카☆마기카", "마법소녀마도카마기카"),
    ("A" + works.IGNORED_MARKS + "B%_\\", "AB%_\\"),
    (works.IGNORED_MARKS, ""),
    ("", ""),
    (None, None),
])
def test_normalization_preserves_literals_without_deep_expressions(shallow_sqlite, value, expected):
    assert shallow_sqlite.scalar(select(works._compact(literal(value)))) == expected


def test_name_and_json_alias_search_remain_correlated_with_shallow_expressions(shallow_sqlite):
    connection = shallow_sqlite
    connection.exec_driver_sql("CREATE TABLE search_fixture (work_id INTEGER, name TEXT, aliases JSON)")
    connection.exec_driver_sql("INSERT INTO search_fixture VALUES (?, ?, ?)", [
        (1, "F" + works.IGNORED_MARKS + "ate/Zero", json.dumps(["not this"])),
        (2, "Unrelated", json.dumps(["Steins" + works.IGNORED_MARKS + "Gate"])),
        (3, "100%_literal", json.dumps([])),
        (4, "ordinary", json.dumps(["100XXliteral"])),
    ])
    fixture = table("search_fixture", column("work_id"), column("name"), column("aliases"))
    for query, expected in [("fate zero", [1]), ("steins gate", [2]), ("100%_literal", [3]), ("absent", [])]:
        pattern = works._literal_pattern(works.search_key(query))
        statement = select(fixture.c.work_id).where(or_(
            works._compact(fixture.c.name).ilike(pattern, escape="\\"),
            works._AliasMatches(fixture.c.aliases, pattern),
        )).order_by(fixture.c.work_id)
        assert list(connection.scalars(statement)) == expected

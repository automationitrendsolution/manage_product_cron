"""The real save logic, against SQLite."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from app.database import ProductRepository, build_table
from app.exceptions import DatabaseError
from app.processor import to_row
from tests.conftest import make_listing

NOW = datetime(2026, 12, 26, 3, 30)
DAY1, DAY2 = date(2026, 12, 26), date(2026, 12, 27)


@pytest.fixture
def repository(tmp_path):
    repo = ProductRepository(create_engine(f"sqlite:///{tmp_path / 'test.db'}"))
    repo.prepare()
    yield repo
    repo.dispose()


def save(repo, *skus, day=DAY1, account="Econour", **changes):
    return repo.save([to_row(make_listing(s)) | changes for s in skus], day=day, account=account,
                     marketplace="United States", now=NOW)


def keys(repo):
    with repo.engine.connect() as connection:
        return sorted((r["snapshot_date"], r["account"], r["sku"])
                      for r in connection.execute(select(repo.table)).mappings())


def test_a_second_run_replaces_only_that_day_and_account(repository):
    save(repository, "A", "B")
    save(repository, "A", account="Mr.cotton")
    save(repository, "A", day=DAY2)
    assert save(repository, "A", "a") == 2
    assert keys(repository) == [(DAY1, "Econour", "A"), (DAY1, "Econour", "a"),
                                (DAY1, "Mr.cotton", "A"), (DAY2, "Econour", "A")]


def test_a_failure_changes_nothing(repository):
    save(repository, "A")
    with pytest.raises(DatabaseError, match="rolled back"):
        save(repository, "B", status=None)
    assert keys(repository) == [(DAY1, "Econour", "A")]
    with pytest.raises(ValueError):
        save(repository)


def test_a_table_that_is_not_ours_is_refused(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE manage_products (asin TEXT)"))
    with pytest.raises(DatabaseError, match="snapshot_date"):
        ProductRepository(engine).prepare()
    engine.dispose()


def test_mysql_skus_are_case_sensitive():
    sql = str(CreateTable(build_table()).compile(dialect=mysql.dialect()))
    assert "\tsku VARCHAR(100) COLLATE utf8mb4_bin NOT NULL" in sql
    assert "price NUMERIC(12, 2)" in sql and "AUTO_INCREMENT" in sql

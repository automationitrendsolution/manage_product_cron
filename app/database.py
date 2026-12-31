"""The ``manage_products`` table: one row per product per day.

A save replaces the day's rows of one account in a single transaction, so a
second run on the same day never leaves duplicates or half a day.  Other days
are never touched.  ``captured_at`` is UTC; ``snapshot_date`` is the India date.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger, Boolean, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint, create_engine, func, inspect, select,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .config import DEFAULT_TABLE, DatabaseConfig
from .exceptions import DatabaseError
from .logging_config import get_logger
from .processor import ALL_COLUMNS, GROUP_COLUMN

logger = get_logger("database")

_CHUNK = 500
_MONEY = Numeric(12, 2)
#: Every column that is not short text.
_TYPES: dict[str, Any] = {
    "title": String(500), "title_details": String(500), "image_url": String(500),
    "product_url": String(500), "sales_last_30_days": Numeric(14, 2), "is_parent": Boolean(),
    "date_created": DateTime(), "last_updated": DateTime(),
    **{name: _MONEY for name in (
        "price", "sale_price", "business_price", "min_price", "max_price", "featured_offer_price",
        "featured_offer_shipping", "lowest_price", "lowest_price_shipping", "competitive_price",
        "estimated_total_fees", "estimated_fba_fees")},
    **{name: Integer() for name in (
        "sales_rank", "available_quantity", "on_hand_quantity", "inbound_quantity",
        "unfulfillable_quantity", "reserved_fc_transfer", "reserved_customer_order",
        "reserved_fc_processing", "units_sold_last_30_days", "page_views_last_30_days",
        "number_of_children")},
}


def build_table(name: str = DEFAULT_TABLE) -> Table:
    # Two of our SKUs differ only in upper/lower case; MySQL's usual collation
    # would treat them as the same product.
    sku = String(100).with_variant(mysql.VARCHAR(100, collation="utf8mb4_bin"), "mysql")
    types = {**_TYPES, "sku": sku, "parent_sku": sku}
    return Table(
        name,
        MetaData(),
        Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True,
               autoincrement=True),
        Column("snapshot_date", Date, nullable=False),
        Column("account", String(100), nullable=False),
        Column("marketplace", String(50), nullable=False),
        *(Column(column, types.get(column, String(100)), nullable=column not in ("sku", "status"),
                 index=column == "asin") for column in ALL_COLUMNS),
        Column("captured_at", DateTime, nullable=False),
        UniqueConstraint("snapshot_date", "account", "marketplace", "sku",
                         name=f"uq_{name}"[:64]),
        mysql_charset="utf8mb4",
        mysql_engine="InnoDB",
    )


class ProductRepository:
    def __init__(self, engine: Engine, table_name: str = DEFAULT_TABLE) -> None:
        self.engine = engine
        self.table = build_table(table_name)

    @classmethod
    def connect(cls, config: DatabaseConfig) -> ProductRepository:
        engine = create_engine(config.url, pool_pre_ping=True, connect_args=config.connect_args())
        return cls(engine, config.table)

    def prepare(self) -> None:
        """Create the table if there is none; refuse one that is not ours."""
        try:
            inspector = inspect(self.engine)
            if not inspector.has_table(self.table.name):
                self.table.create(self.engine)
                logger.info("Created the table %s", self.table.name)
                return
            existing = {column["name"] for column in inspector.get_columns(self.table.name)}
        except SQLAlchemyError as exc:
            raise _error("Could not reach or prepare the database", exc) from exc
        missing = sorted({column.name for column in self.table.columns} - existing)
        if missing:
            raise DatabaseError(
                f"Table {self.table.name} exists but has no column(s) {', '.join(missing)}. "
                "Nothing was changed; check DB_TABLE in .env."
            )

    def count_grouped(self, *, day: date, account: str, marketplace: str) -> int:
        """How many of ``day``'s saved rows have a listing group."""
        columns = self.table.c
        query = select(func.count(columns[GROUP_COLUMN])).where(
            columns.snapshot_date == day, columns.account == account,
            columns.marketplace == marketplace)
        try:
            with self.engine.connect() as connection:
                return connection.execute(query).scalar_one()
        except SQLAlchemyError as exc:
            raise _error("Could not read the rows saved earlier", exc) from exc

    def save(self, rows: Sequence[dict[str, Any]], *, day: date, account: str, marketplace: str,
             now: datetime) -> int:
        """Store a complete read as ``day``'s rows.  Returns how many it replaced."""
        if not rows:
            raise ValueError("refusing to replace a day with nothing")
        table = self.table
        key = {"snapshot_date": day, "account": account, "marketplace": marketplace}
        records = [{**key, **row, "captured_at": now} for row in rows]
        try:
            with self.engine.begin() as connection:
                replaced = connection.execute(
                    table.delete().where(*(table.c[name] == value for name, value in key.items()))
                ).rowcount
                for start in range(0, len(records), _CHUNK):
                    connection.execute(table.insert(), records[start:start + _CHUNK])
        except SQLAlchemyError as exc:
            raise _error("Saving failed and was rolled back", exc) from exc
        return replaced

    def dispose(self) -> None:
        self.engine.dispose()


def _error(message: str, exc: SQLAlchemyError) -> DatabaseError:
    # str(exc) would include the SQL and row values; the driver's text is enough.
    return DatabaseError(f"{message}: {getattr(exc, 'orig', None) or type(exc).__name__}")

"""Build one fresh in-memory world: schema + committed seed CSVs + an optional per-task overlay.

Each trial calls load_world() and gets its own connection, so trials can run in parallel and never
see each other's writes. The overlay is SQL (INSERT / UPDATE statements) that adds the rows one task
needs on top of the shared base world.
"""

from __future__ import annotations

import csv
from pathlib import Path

import duckdb

from boarding_pass.env.layout import SEED_DIR, TABLES

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class SeedError(RuntimeError):
    """A seed CSV is missing or its columns do not match the schema."""


def load_world(overlay: str | Path | None = None, *, seed_dir: Path = SEED_DIR) -> duckdb.DuckDBPyConnection:
    """New in-memory database with the base world loaded, then the overlay applied.

    overlay: a Path is read as a .sql file; a str is the SQL text itself. Any constraint the
    overlay breaks raises a duckdb error (the connection is then useless; build a new one).
    """
    con = duckdb.connect(":memory:")
    con.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
    for table, columns in TABLES.items():  # TABLES is in foreign-key order
        path = seed_dir / f"{table}.csv"
        if not path.exists():
            raise SeedError(f"missing seed file {path}")
        with path.open(encoding="utf-8", newline="") as fh:
            header = next(csv.reader(fh))
        schema_cols = [r[0] for r in con.execute(f"DESCRIBE {table}").fetchall()]
        if header != columns or header != schema_cols:
            raise SeedError(f"{path.name}: columns {header} do not match the schema {schema_cols}")
        # COPY uses the table's own column types (a PIN like '0123' stays text); empty field = NULL.
        con.execute(f"COPY {table} FROM '{path.as_posix()}' (FORMAT csv, HEADER true)")
    if overlay is not None:
        sql = overlay.read_text(encoding="utf-8") if isinstance(overlay, Path) else overlay
        con.execute(sql)
    return con

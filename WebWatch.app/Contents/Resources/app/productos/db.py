"""Base de datos del módulo Productos (SQLite) y sus migraciones de esquema.

Cada migración sube PRAGMA user_version en uno. Solo se añaden migraciones al final de MIGRATIONS:
nunca se cambia una que ya se publicó.
"""
import sqlite3
from contextlib import contextmanager

from nucleo.base import DATA

DB_NAME = "productos.db"

MIGRATIONS = [
    # 1 · catálogo, tiendas y precios
    """
    CREATE TABLE products (
        id INTEGER PRIMARY KEY,
        asin TEXT,
        ean TEXT,
        title TEXT NOT NULL DEFAULT '',
        brand TEXT,
        category TEXT,
        image_url TEXT,
        status TEXT NOT NULL DEFAULT 'vigilando'
            CHECK (status IN ('candidato', 'vigilando', 'descartado', 'no_vigilar', 'archivado')),
        score REAL,
        target_price REAL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX products_asin ON products(asin);
    CREATE INDEX products_status ON products(status);

    CREATE TABLE listings (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        key TEXT NOT NULL UNIQUE,              -- id del vigilante (el de antes si se migró)
        shop TEXT,                             -- amazon_es, aliexpress, pccomponentes…
        url TEXT NOT NULL,
        extraction_method TEXT NOT NULL DEFAULT 'auto'
            CHECK (extraction_method IN ('auto', 'jsonld', 'selector', 'api')),
        selector_config TEXT NOT NULL DEFAULT '',
        priority INTEGER NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1,
        options_json TEXT NOT NULL DEFAULT '{}',  -- reglas de aviso, frecuencia, forma de lectura…
        legacy_id TEXT,                        -- vigilante de config.json del que viene (para deshacer)
        created_at TEXT NOT NULL
    );
    CREATE INDEX listings_product ON listings(product_id);

    CREATE TABLE prices (
        id INTEGER PRIMARY KEY,
        listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
        price REAL NOT NULL,
        currency TEXT,
        in_stock INTEGER,
        captured_at TEXT NOT NULL
    );
    CREATE INDEX prices_listing_time ON prices(listing_id, captured_at);
    """,
]


def db_path():
    return DATA / DB_NAME


def migrate(con):
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[ver:], start=ver + 1):
        try:
            con.executescript("BEGIN;" + sql + f"PRAGMA user_version = {i}; COMMIT;")
        except Exception:
            if con.in_transaction:
                con.rollback()
            raise
    return con


def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path(), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")  # el panel lee mientras la revisión escribe
    return migrate(con)


@contextmanager
def session():
    """Conexión con transacción: confirma al salir bien, deshace si hay error."""
    con = connect()
    try:
        with con:
            yield con
    finally:
        con.close()

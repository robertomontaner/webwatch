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
    # 2 · radar: chollos vistos en Pepper, salud de las fuentes, tareas programadas y respuestas
    """
    ALTER TABLE products ADD COLUMN target_source TEXT;      -- manual, chollometro, mydealz, hotukdeals
    ALTER TABLE products ADD COLUMN asin_verified INTEGER;   -- 1 si se vio en amazon.es
    UPDATE products SET target_source = 'manual' WHERE target_price IS NOT NULL;

    CREATE TABLE sightings (
        id INTEGER PRIMARY KEY,
        product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
        source TEXT NOT NULL,                  -- mydealz, hotukdeals, chollometro, amazon_movers…
        external_id TEXT NOT NULL,
        title TEXT,
        url TEXT,
        merchant TEXT,
        category_raw TEXT,
        category TEXT,
        temperature REAL,                      -- grados actuales
        temperature_max REAL,
        rank INTEGER,
        price_seen REAL,
        currency TEXT,
        price_eur REAL,
        country TEXT,
        shop_url TEXT,                         -- enlace real a la tienda (tras la redirección de Pepper)
        asin TEXT,
        resolved INTEGER NOT NULL DEFAULT 0,   -- 1: ya se buscó el enlace a la tienda
        posted_at TEXT,
        first_seen_at TEXT NOT NULL,
        seen_at TEXT NOT NULL,
        refreshed_at TEXT,
        raw_json TEXT,
        UNIQUE (source, external_id)
    );
    CREATE INDEX sightings_product ON sightings(product_id);
    CREATE INDEX sightings_asin ON sightings(asin);

    CREATE TABLE source_health (
        source TEXT PRIMARY KEY,
        last_run_at TEXT,
        items_found INTEGER,
        ok INTEGER,
        error_message TEXT,
        fails INTEGER NOT NULL DEFAULT 0,
        paused_until TEXT
    );

    CREATE TABLE jobs (
        name TEXT PRIMARY KEY,
        last_run_at TEXT,
        next_run_at TEXT,
        last_ok INTEGER,
        last_error TEXT
    );

    CREATE TABLE feedback (
        id INTEGER PRIMARY KEY,
        product_id INTEGER REFERENCES products(id) ON DELETE CASCADE,
        alert_id INTEGER,
        action TEXT NOT NULL CHECK (action IN ('publicado', 'descartado', 'no_vigilar', 'vigilar')),
        created_at TEXT NOT NULL
    );
    """,
    # 3 · imagen, velocidad de grados y comprobación en Chollometro
    """
    ALTER TABLE sightings ADD COLUMN image_url TEXT;
    ALTER TABLE sightings ADD COLUMN speed REAL;               -- grados por hora desde que se publicó (máx.)
    ALTER TABLE products ADD COLUMN es_checked_at TEXT;        -- última búsqueda en Chollometro
    ALTER TABLE products ADD COLUMN es_status TEXT;            -- sin_chollo, activo, pasado

    CREATE TABLE es_matches (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        thread_id TEXT NOT NULL,
        title TEXT,
        price REAL,
        temperature REAL,
        published_at TEXT,
        expired INTEGER,
        merchant TEXT,
        url TEXT,
        image_url TEXT,
        score REAL,                                            -- parecido del título (0-1)
        checked_at TEXT NOT NULL,
        UNIQUE (product_id, thread_id)
    );
    """,
    # 4 · de dónde llegó el chollo: NULL = radar, 'buscador' = lo añadiste tú desde el buscador
    """
    ALTER TABLE sightings ADD COLUMN via TEXT;
    """,
    # 5 · precio de referencia y comentarios del chollo; alertas (búsquedas guardadas que repite el radar)
    """
    ALTER TABLE sightings ADD COLUMN next_best_price REAL;    -- precio de referencia que da la web (misma moneda)
    ALTER TABLE sightings ADD COLUMN comment_count INTEGER;

    CREATE TABLE alerts (
        id INTEGER PRIMARY KEY,
        query TEXT NOT NULL,
        overrides TEXT,                                        -- JSON {site: texto} corregido a mano
        every_hours REAL NOT NULL DEFAULT 6,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        last_run_at TEXT,
        last_found INTEGER NOT NULL DEFAULT 0,                 -- candidatos nuevos en la última vuelta
        total_found INTEGER NOT NULL DEFAULT 0,
        last_error TEXT
    );
    """,
    # 6 · aviso de «para publicar» (una vez por producto)
    """
    ALTER TABLE products ADD COLUMN notified_at TEXT;
    """,
    # 7 · descubrir en amazon.es (ofertas, más vendidos, novedades), historial de precios propio y búsquedas
    """
    CREATE TABLE amz_items (
        asin TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        image_url TEXT,
        category TEXT,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        price REAL,                                  -- último precio visto en amazon.es
        deal_seen TEXT,                              -- última vez que estaba en Ofertas
        basis_price REAL,                            -- precio de referencia de la oferta («Mediano», «Recomendado»…)
        basis_label TEXT,
        badge TEXT,                                  -- «Oferta flash», «Oferta Prime limitada»…
        rating REAL,
        reviews INTEGER,
        list_key TEXT,                               -- lista donde se vio por última vez (mas_vendidos:electronics…)
        list_seen TEXT,
        rank INTEGER,
        rank_prev INTEGER,
        is_new_release INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'nuevo' CHECK (status IN ('nuevo', 'vigilando', 'descartado')),
        product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
        es_status TEXT,
        es_checked_at TEXT,
        es_url TEXT,
        notified_at TEXT,
        notified_price REAL
    );
    CREATE TABLE amz_prices (
        asin TEXT NOT NULL REFERENCES amz_items(asin) ON DELETE CASCADE,
        at TEXT NOT NULL,
        price REAL NOT NULL,
        source TEXT
    );
    CREATE INDEX amz_prices_asin ON amz_prices (asin, at);
    CREATE TABLE amz_lists (
        key TEXT PRIMARY KEY,
        reads INTEGER NOT NULL DEFAULT 0,
        last_read TEXT
    );
    CREATE TABLE search_log (
        id INTEGER PRIMARY KEY,
        query TEXT NOT NULL,
        at TEXT NOT NULL
    );
    """,
    # 8 · 🎯 monitorizar: tus intereses y lo que se encuentra de cada uno (se crean con tus búsquedas y alertas)
    """
    CREATE TABLE interests (
        id INTEGER PRIMARY KEY,
        query TEXT NOT NULL UNIQUE COLLATE NOCASE,
        exclude TEXT,                                -- palabras que descartan un resultado
        min_price REAL,                              -- si no, el 40 % del precio típico de los primeros resultados
        max_price REAL,
        band_min REAL,                               -- mínimo automático calculado en la última búsqueda
        enabled INTEGER NOT NULL DEFAULT 1,
        origin TEXT NOT NULL DEFAULT 'manual',       -- busqueda | alerta | manual
        created_at TEXT NOT NULL,
        last_run_at TEXT,
        last_found INTEGER NOT NULL DEFAULT 0,
        runs INTEGER NOT NULL DEFAULT 0,
        last_error TEXT
    );
    CREATE TABLE interest_hits (
        interest_id INTEGER NOT NULL REFERENCES interests(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,                          -- amazon | chollometro
        ref TEXT NOT NULL,                           -- ASIN o id del chollo
        title TEXT NOT NULL DEFAULT '',
        url TEXT,
        image_url TEXT,
        price REAL,
        basis_price REAL,
        rating REAL,
        reviews INTEGER,
        expired INTEGER NOT NULL DEFAULT 0,
        temperature REAL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        min_seen REAL,
        min_before REAL,                             -- mínimo antes de la última lectura (para ver bajadas)
        hidden INTEGER NOT NULL DEFAULT 0,           -- 1: no encaja con excluir/precios · 2: «No es esto»
        notified_price REAL,
        PRIMARY KEY (interest_id, kind, ref)
    );
    INSERT OR IGNORE INTO interests (query, origin, created_at)
        SELECT query, 'alerta', created_at FROM alerts WHERE enabled = 1;
    INSERT OR IGNORE INTO interests (query, origin, created_at)
        SELECT TRIM(query), 'busqueda', MIN(at) FROM search_log
        WHERE at >= datetime('now', 'localtime', '-60 days') AND LENGTH(TRIM(query)) >= 3 GROUP BY LOWER(TRIM(query));
    """,    # 9 · ASIN de los chollos de Chollometro de un interés (para poder vigilarlos en amazon.es)
    """
    ALTER TABLE interest_hits ADD COLUMN asin TEXT;
    ALTER TABLE interest_hits ADD COLUMN merchant TEXT;
    ALTER TABLE amz_items ADD COLUMN es_manual INTEGER NOT NULL DEFAULT 0;  -- «ya publicado» marcado a mano
    UPDATE interest_hits SET asin = ref WHERE kind = 'amazon';
    """,
    # 10 · 🔁 vuelve el chollo: chollos pasados de Chollometro (de Amazon) y el precio de hoy de sus productos
    """
    CREATE TABLE past_deals (
        thread_id TEXT PRIMARY KEY,
        title TEXT,
        url TEXT,
        image_url TEXT,
        price REAL,
        next_best_price REAL,
        temperature REAL,
        published_at TEXT,
        expired INTEGER NOT NULL DEFAULT 0,
        query TEXT,                                  -- búsqueda con la que se encontró («amazon» o un interés)
        asin TEXT,
        resolved INTEGER NOT NULL DEFAULT 0,         -- 1: ya se siguió el enlace para sacar el ASIN
        found_at TEXT NOT NULL,
        seen_at TEXT NOT NULL
    );
    CREATE INDEX past_deals_asin ON past_deals (asin);
    CREATE TABLE past_prices (
        asin TEXT PRIMARY KEY,
        price REAL,                                  -- NULL: amazon.es no lo devolvió (agotado o retirado)
        checked_at TEXT NOT NULL
    );
    CREATE TABLE harvest (
        query TEXT PRIMARY KEY,
        page INTEGER NOT NULL DEFAULT 0,             -- última página leída (vuelve a 0 al llegar al final)
        last_at TEXT
    );
    """,
    # 11 · la comprobación en Chollometro era floja (daba por libre lo ya publicado): lo «libre» se vuelve a buscar
    """
    UPDATE amz_items SET es_status = NULL, es_checked_at = NULL, es_url = NULL
        WHERE es_manual = 0 AND es_status IN ('sin_chollo', 'pasado');
    """,
    # 12 · vuelve el chollo en otras tiendas: tienda del chollo (el producto va en `asin` como URL)
    """
    ALTER TABLE past_deals ADD COLUMN shop TEXT;        -- 'amazon' o la clave de comeback.shops
    ALTER TABLE past_deals ADD COLUMN merchant TEXT;    -- nombre de la tienda en Chollometro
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


@contextmanager
def autocommit():
    """Conexión en la que cada sentencia se guarda al momento: para tareas que alternan red y escrituras
    (así no bloquean la base de datos mientras esperan a una web)."""
    con = connect()
    con.isolation_level = None
    try:
        yield con
    finally:
        con.close()

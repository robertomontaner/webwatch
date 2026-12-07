"""Catálogo de productos: altas, cambios y lectura, y su traducción a «vigilantes» para el resto de la app.

Un vigilante de producto = un listing (una tienda) de un producto. Su id es listings.key, que para los
vigilantes migrados es el mismo id que tenían en config.json: así se conservan su estado y su historial.
"""
import json
import re
from urllib.parse import urlparse

from nucleo.base import now, store_of
from productos.db import session

# Opciones del vigilante que se guardan en listings.options_json (el resto va en columnas)
OPTION_KEYS = ("render", "interval", "screenshot", "drop_percent", "any_change", "notify_min", "notify_stock",
               "auto_name")
ASIN_RX = re.compile(r"/(?:dp|gp/product|gp/aw/d|exec/obidos/ASIN)/([A-Z0-9]{10})")


def shop_of(url):
    """amazon_es, amazon_de, aliexpress, pccomponentes…"""
    host = urlparse(url or "").netloc.lower().removeprefix("www.")
    st = store_of(url)
    if st == "amazon":
        tld = host.rsplit("amazon.", 1)[-1] if "amazon." in host else "es"
        return "amazon_" + tld.replace(".", "_")
    if st == "aliexpress":
        return "aliexpress"
    return host.split(".")[-2] if host.count(".") >= 1 else host or None


def asin_of(url):
    if store_of(url) != "amazon":
        return None
    m = ASIN_RX.search(url or "")
    return m.group(1) if m else None


def _watch(row):
    opts = json.loads(row["options_json"] or "{}")
    w = {"id": row["key"], "name": row["title"] or row["url"], "url": row["url"], "type": "product",
         "selector": row["selector_config"] or "", "enabled": bool(row["active"]) and row["status"] == "vigilando",
         "below": row["target_price"], "module": "productos", "product_id": row["product_id"],
         "listing_id": row["id"], "shop": row["shop"], "status": row["status"]}
    w.update({k: opts.get(k) for k in OPTION_KEYS if k in opts})
    w.setdefault("render", "auto")
    w.setdefault("interval", None)
    w.setdefault("notify_stock", True)
    return w


_SELECT = """SELECT l.*, p.title, p.status, p.target_price FROM listings l JOIN products p ON p.id = l.product_id"""


def as_watches():
    """Listings de productos que se vigilan (manuales o promovidos), como vigilantes."""
    with session() as con:
        rows = con.execute(_SELECT + " WHERE p.status = 'vigilando' ORDER BY l.id").fetchall()
    return [_watch(r) for r in rows]


def get(key):
    with session() as con:
        r = con.execute(_SELECT + " WHERE l.key = ?", (key,)).fetchone()
    return _watch(r) if r else None


def save_watch(w, legacy_id=None):
    """Alta o cambio desde un vigilante limpio (clean_watch). Devuelve la key."""
    t = now()
    opts = {k: w.get(k) for k in OPTION_KEYS if w.get(k) is not None}
    method = "selector" if w.get("selector") else "auto"
    with session() as con:
        row = con.execute("SELECT id, product_id FROM listings WHERE key = ?", (w["id"],)).fetchone()
        if row:
            con.execute("UPDATE products SET title = ?, target_price = ?, target_source = ?, asin = COALESCE(?, asin), "
                        "updated_at = ? WHERE id = ?",
                        (w["name"], w.get("below"), "manual" if w.get("below") is not None else None,
                         asin_of(w["url"]), t, row["product_id"]))
            con.execute("UPDATE listings SET url = ?, shop = ?, selector_config = ?, extraction_method = ?, "
                        "active = ?, options_json = ? WHERE id = ?",
                        (w["url"], shop_of(w["url"]), w.get("selector") or "", method,
                         int(w.get("enabled", True)), json.dumps(opts), row["id"]))
        else:
            pid = con.execute("INSERT INTO products (asin, title, status, target_price, target_source, created_at, "
                              "updated_at) VALUES (?, ?, 'vigilando', ?, ?, ?, ?)",
                              (asin_of(w["url"]), w["name"], w.get("below"),
                               "manual" if w.get("below") is not None else None, t, t)).lastrowid
            con.execute("INSERT INTO listings (product_id, key, shop, url, extraction_method, selector_config, "
                        "active, options_json, legacy_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (pid, w["id"], shop_of(w["url"]), w["url"], method, w.get("selector") or "",
                         int(w.get("enabled", True)), json.dumps(opts), legacy_id, t))
    return w["id"]


def delete(key):
    """Borra el listing y, si el producto se queda sin tiendas, también el producto (y sus precios)."""
    with session() as con:
        row = con.execute("SELECT id, product_id FROM listings WHERE key = ?", (key,)).fetchone()
        if not row:
            return False
        con.execute("DELETE FROM listings WHERE id = ?", (row["id"],))
        if not con.execute("SELECT 1 FROM listings WHERE product_id = ?", (row["product_id"],)).fetchone():
            con.execute("DELETE FROM products WHERE id = ?", (row["product_id"],))
    return True


def toggle(key):
    with session() as con:
        return con.execute("UPDATE listings SET active = 1 - active WHERE key = ?", (key,)).rowcount > 0


def set_target(key, price):
    with session() as con:
        return con.execute("UPDATE products SET target_price = ?, target_source = 'manual', updated_at = ? WHERE id = "
                           "(SELECT product_id FROM listings WHERE key = ?)", (price, now(), key)).rowcount > 0


def rename(key, title):
    """Pone el título leído de la tienda (solo si el vigilante pedía nombre automático)."""
    with session() as con:
        row = con.execute("SELECT id, product_id, options_json FROM listings WHERE key = ?", (key,)).fetchone()
        if not row:
            return
        opts = json.loads(row["options_json"] or "{}")
        opts.pop("auto_name", None)
        con.execute("UPDATE listings SET options_json = ? WHERE id = ?", (json.dumps(opts), row["id"]))
        con.execute("UPDATE products SET title = ?, updated_at = ? WHERE id = ?", (title, now(), row["product_id"]))


def record_price(key, t, price, currency, available):
    with session() as con:
        row = con.execute("SELECT id FROM listings WHERE key = ?", (key,)).fetchone()
        if row and price is not None:
            con.execute("INSERT INTO prices (listing_id, price, currency, in_stock, captured_at) VALUES (?, ?, ?, ?, ?)",
                        (row["id"], price, currency, None if available is None else int(bool(available)), t))


def prices_of(keys, limit=120):
    """{key: [[fecha, precio], …]} con las últimas `limit` lecturas de cada listing (para gráficos)."""
    if not keys:
        return {}
    marks = ",".join("?" * len(keys))
    with session() as con:
        rows = con.execute(f"""
            SELECT key, captured_at, price FROM (
                SELECT l.key, p.captured_at, p.price,
                       ROW_NUMBER() OVER (PARTITION BY p.listing_id ORDER BY p.captured_at DESC, p.id DESC) AS n
                FROM prices p JOIN listings l ON l.id = p.listing_id WHERE l.key IN ({marks}))
            WHERE n <= ? ORDER BY key, captured_at""", (*keys, limit)).fetchall()
    out = {k: [] for k in keys}
    for r in rows:
        out[r["key"]].append([r["captured_at"], r["price"]])
    return out

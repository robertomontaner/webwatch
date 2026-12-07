"""Fuente Pepper (mydealz, hotukdeals, Chollometro): lee los chollos «hot» por RSS, los guarda como sightings
y enlaza los de Amazon con su ASIN (creando el producto como «candidato»).

Para llegar a la tienda basta con una petición a Pepper (/visit/threadmain/<id> responde 302 con la URL de
la tienda dentro): no se pide nada a Amazon.
"""
import html as htmlmod
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlparse

from nucleo.base import guess_currency, now, parse_price, store_of
from productos import fx
from productos.ajustes import category_for
from productos.catalogo import ASIN_RX

TEMP_RX = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*°\s*-\s*")
ID_RX = re.compile(r"-(\d+)/?$")


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml_text):
    """Chollos del RSS: external_id, title, temperature, merchant, price, currency, category_raw, url, posted_at."""
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    out = []
    for item in root.iter("item"):
        d = {"merchant": None, "price_raw": None, "category_raw": None, "title": "", "url": "", "posted_at": None,
             "image_url": None}
        for ch in item:
            tag = _local(ch.tag)
            if tag == "title":
                d["title"] = (ch.text or "").strip()
            elif tag == "link":
                d["url"] = (ch.text or "").strip()
            elif tag == "category":
                d["category_raw"] = (ch.text or "").strip() or None
            elif tag == "merchant":
                d["merchant"] = ch.get("name")
                d["price_raw"] = ch.get("price")
            elif tag in ("content", "thumbnail") and ch.get("url") and not d["image_url"]:
                d["image_url"] = bigger_image(ch.get("url"))
            elif tag == "pubDate" and ch.text:
                try:
                    d["posted_at"] = parsedate_to_datetime(ch.text).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                except (TypeError, ValueError):
                    pass
        m = ID_RX.search(d["url"])
        if not m:
            continue
        d["external_id"] = m.group(1)
        t = TEMP_RX.match(d["title"])
        d["temperature"] = float(t.group(1).replace(",", ".")) if t else None
        d["title"] = TEMP_RX.sub("", d["title"]).strip()
        d["price"] = parse_price(d["price_raw"]) if d["price_raw"] else None
        d["currency"] = guess_currency(d["price_raw"] or "") if d["price"] is not None else None
        d["speed"] = speed(d["temperature"], d["posted_at"])
        out.append(d)
    return out


def bigger_image(url):
    """Las miniaturas del RSS son de 150x150; el mismo servidor da 300x300 cambiando la ruta."""
    return re.sub(r"/re/\d+x\d+/", "/re/300x300/", url or "") or None


def speed(temperature, posted_at, at=None):
    """Grados por hora desde que se publicó el chollo (mínimo 15 min, para no disparar los recién publicados)."""
    if temperature is None or not posted_at:
        return None
    try:
        hours = ((at or datetime.now()) - datetime.strptime(posted_at, "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
    except ValueError:
        return None
    return round(temperature / max(hours, 0.25), 1)


def shop_url_from_redirect(location):
    """De la redirección de Pepper (…/redirect?url=https%3A%2F%2Fwww.amazon.es%2Fdp%2F…) saca la URL de la tienda."""
    if not location:
        return None
    q = parse_qs(urlparse(location).query)
    if q.get("url"):
        return q["url"][0]
    host = urlparse(location).netloc
    return location if host and not any(p in host for p in ("mydealz", "hotukdeals", "chollometro", "pepper")) else None


def asin_from_url(url):
    if store_of(url or "") != "amazon":
        return None
    m = ASIN_RX.search(url)
    return m.group(1) if m else None


def temperature_from_page(page_html, external_id):
    """Temperatura actual del hilo principal en la página del chollo (no la de los chollos de la barra lateral)."""
    x = htmlmod.unescape(page_html)
    i = x.find(f'"threadId":"{external_id}","issueReported')
    if i < 0:
        i = x.find(f'"threadId":"{external_id}"')
    if i < 0:
        return None
    temps = re.findall(r'"temperature":(-?[\d.]+)', x[max(0, i - 800):i])
    return float(temps[-1]) if temps else None


def image_from_page(page_html, external_id, image_host):
    """Imagen principal del hilo en la página del chollo (para los que no la trajeron por RSS)."""
    if not image_host:
        return None
    m = re.search(r'"path":"(threads\\?/raw\\?/[^"]+)","name":"(%s_\d+)"' % re.escape(external_id), page_html)
    if not m:
        m = re.search(r'"path":"(threads\\?/raw\\?/[^"]+)","name":"(%s_\d+)"' % re.escape(external_id),
                      htmlmod.unescape(page_html))
    if not m:
        return None
    path = m.group(1).replace("\\/", "/")
    return f"https://{image_host}/{path}/{m.group(2)}/re/300x300/qt/60/{m.group(2)}.jpg"


def merchant_ok(merchant, wanted):
    m = (merchant or "").lower()
    return any(w.lower() in m for w in wanted or [])


# ---------------------------------------------------------------- guardar y enlazar
def upsert_sighting(con, source, d, site_cfg, categories, table):
    """Inserta o actualiza el chollo. Devuelve (id, es_nuevo)."""
    t = now()
    cat = category_for(site_cfg.get("category_map"), categories, d.get("category_raw"), d["title"])
    row = con.execute("SELECT id, temperature_max FROM sightings WHERE source = ? AND external_id = ?",
                      (source, d["external_id"])).fetchone()
    eur = fx.to_eur(d.get("price"), d.get("currency"), table)
    if row:
        tmax = max(x for x in (row["temperature_max"], d.get("temperature"), -1e9) if x is not None)
        con.execute("UPDATE sightings SET title = ?, temperature = COALESCE(?, temperature), temperature_max = ?, "
                    "price_seen = COALESCE(?, price_seen), currency = COALESCE(?, currency), "
                    "price_eur = COALESCE(?, price_eur), category = COALESCE(?, category), seen_at = ?, "
                    "image_url = COALESCE(image_url, ?), speed = MAX(COALESCE(speed, 0), COALESCE(?, 0)), "
                    "next_best_price = COALESCE(?, next_best_price), comment_count = COALESCE(?, comment_count) WHERE id = ?",
                    (d["title"], d.get("temperature"), tmax if tmax > -1e9 else None, d.get("price"),
                     d.get("currency"), eur, cat, t, d.get("image_url"), d.get("speed"), d.get("next_best_price"),
                     d.get("comment_count"), row["id"]))
        return row["id"], False
    cur = con.execute(
        "INSERT INTO sightings (source, external_id, title, url, merchant, category_raw, category, temperature, "
        "temperature_max, price_seen, currency, price_eur, country, posted_at, first_seen_at, seen_at, raw_json, "
        "image_url, speed, next_best_price, comment_count, via) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (source, d["external_id"], d["title"], d["url"], d.get("merchant"), d.get("category_raw"), cat,
         d.get("temperature"), d.get("temperature"), d.get("price"), d.get("currency"), eur, site_cfg.get("country"),
         d.get("posted_at"), t, t, json.dumps({k: d.get(k) for k in ("price_raw", "merchant")}, ensure_ascii=False),
         d.get("image_url"), d.get("speed"), d.get("next_best_price"), d.get("comment_count"), d.get("via")))
    return cur.lastrowid, True


def from_card(card, currency, via=None):
    """Tarjeta de una página de Pepper (búsqueda, lista de nuevos) → el mismo formato que parse_feed."""
    d = {"external_id": str(card["thread_id"]), "title": card.get("title") or "", "url": card.get("url") or "",
         "merchant": card.get("merchant"), "category_raw": card.get("group"), "temperature": card.get("temperature"),
         "price": card.get("price"), "currency": currency, "posted_at": card.get("published_at"),
         "image_url": card.get("image_url"), "price_raw": None, "next_best_price": card.get("next_best_price"),
         "comment_count": card.get("comment_count"), "via": via}
    d["speed"] = speed(d["temperature"], d["posted_at"]) if not card.get("expired") else None
    return d


def link_product(con, sighting_id):
    """Enlaza el chollo con su producto por ASIN; crea el candidato si no existe. Devuelve product_id o None."""
    s = con.execute("SELECT * FROM sightings WHERE id = ?", (sighting_id,)).fetchone()
    if not s or not s["asin"]:
        return None
    t = now()
    es = urlparse(s["shop_url"] or "").netloc.endswith("amazon.es")
    p = con.execute("SELECT id, status FROM products WHERE asin = ? ORDER BY id LIMIT 1", (s["asin"],)).fetchone()
    if p:
        pid = p["id"]
        # «Ahora no» (descartado) o archivado: vuelve a candidatos si aparece otro chollo. «Nunca»: no vuelve.
        back = p["status"] in ("descartado", "archivado")
        con.execute("UPDATE products SET category = COALESCE(category, ?), asin_verified = MAX(COALESCE(asin_verified, 0), ?), "
                    "image_url = COALESCE(image_url, ?), status = CASE WHEN ? THEN 'candidato' ELSE status END, "
                    "updated_at = ? WHERE id = ?", (s["category"], int(es), s["image_url"], int(back), t, pid))
    else:
        pid = con.execute("INSERT INTO products (asin, title, category, status, asin_verified, image_url, created_at, "
                          "updated_at) VALUES (?, ?, ?, 'candidato', ?, ?, ?, ?)",
                          (s["asin"], s["title"] or s["asin"], s["category"], int(es), s["image_url"], t, t)).lastrowid
    con.execute("UPDATE sightings SET product_id = ? WHERE id = ?", (pid, sighting_id))
    return pid


def resolve(con, polite, source, site_cfg, sighting_id):
    """Busca el enlace real a la tienda (una petición a Pepper) y, si es Amazon, el ASIN."""
    s = con.execute("SELECT external_id FROM sightings WHERE id = ?", (sighting_id,)).fetchone()
    r = polite.get(f"{site_cfg['base'].rstrip('/')}/visit/threadmain/{s['external_id']}", allow_redirects=False)
    shop = shop_url_from_redirect(r.headers.get("Location"))
    asin = asin_from_url(shop)
    con.execute("UPDATE sightings SET shop_url = ?, asin = ?, resolved = 1 WHERE id = ?", (shop, asin, sighting_id))
    return link_product(con, sighting_id) if asin else None


def read_site(con, polite, source, site_cfg, radar_cfg, table, budget):
    """Lee los feeds de una web. Devuelve estadísticas. budget = peticiones de enlace que quedan en esta vuelta."""
    stats = {"items": 0, "kept": 0, "new": 0, "linked": 0, "resolved": 0, "candidates_new": 0}
    pep = radar_cfg.get("pepper", {})
    cats = radar_cfg.get("categories", {})
    # El feed «hot» trae cada chollo al entrar en hot (100-200°): aquí se guarda todo lo que pase de
    # feed_min_temperature; min_temperature («caliente de verdad») se aplica luego, con la temperatura máxima.
    min_t = float(site_cfg.get("feed_min_temperature") or 0)
    for path in site_cfg.get("feeds", []):
        r = polite.get(site_cfg["base"].rstrip("/") + path)
        r.raise_for_status()
        items = parse_feed(r.content)
        stats["items"] += len(items)
        for d in items:
            if d["temperature"] is None or d["temperature"] < min_t:
                continue
            sid, is_new = upsert_sighting(con, source, d, site_cfg, cats, table)
            stats["kept"] += 1
            stats["new"] += int(is_new)
            s = con.execute("SELECT resolved, category, product_id FROM sightings WHERE id = ?", (sid,)).fetchone()
            if s["resolved"] or not s["category"] or not merchant_ok(d.get("merchant"), pep.get("merchants")):
                continue
            if budget[0] <= 0:
                continue  # se enlazará en la siguiente vuelta
            budget[0] -= 1
            before = con.execute("SELECT COUNT(*) FROM products WHERE status = 'candidato'").fetchone()[0]
            pid = resolve(con, polite, source, site_cfg, sid)
            stats["resolved"] += 1
            if pid:
                stats["linked"] += 1
                after = con.execute("SELECT COUNT(*) FROM products WHERE status = 'candidato'").fetchone()[0]
                stats["candidates_new"] += max(0, after - before)
    if site_cfg.get("new_page"):
        new_page(con, polite, source, site_cfg, radar_cfg, table, budget, stats)
    fill_images(con)
    return stats


def new_page(con, polite, source, site_cfg, radar_cfg, table, budget, stats):
    """Lista de chollos nuevos (los últimos 30-50 minutos): guarda los que ya suben deprisa, antes de que lleguen
    al feed «hot». Así se ven al nacer («🚀 Despega»)."""
    from .chollometro import parse_cards
    pep = radar_cfg.get("pepper", {})
    m = radar_cfg.get("methods") or {}
    min_speed = float(m.get("new_min_degrees_per_hour", 60))
    r = polite.get(site_cfg["base"].rstrip("/") + site_cfg["new_page"])
    r.raise_for_status()
    cards = parse_cards(r.text, site_cfg["base"], site_cfg.get("deal_path", "/deals/"), site_cfg.get("image_host"))
    cur = "GBP" if site_cfg.get("country") == "GB" else "EUR"
    stats["new_page"] = len(cards)
    for card in cards:
        d = from_card(card, cur, via="nuevos")
        if card.get("expired") or (d["speed"] or 0) < min_speed:
            continue
        sid, is_new = upsert_sighting(con, source, d, site_cfg, radar_cfg.get("categories"), table)
        stats["kept"] += 1
        stats["new"] += int(is_new)
        s = con.execute("SELECT resolved, category FROM sightings WHERE id = ?", (sid,)).fetchone()
        if s["resolved"] or not s["category"] or not merchant_ok(d.get("merchant"), pep.get("merchants")):
            continue
        if budget[0] <= 0:
            continue
        budget[0] -= 1
        stats["resolved"] += 1
        if resolve(con, polite, source, site_cfg, sid):
            stats["linked"] += 1


def fill_images(con):
    """La foto puede llegar en una lectura posterior del feed: se copia al producto que aún no la tiene."""
    con.execute("UPDATE products SET image_url = (SELECT image_url FROM sightings WHERE product_id = products.id "
                "AND image_url IS NOT NULL ORDER BY COALESCE(temperature_max, temperature) DESC LIMIT 1) "
                "WHERE image_url IS NULL AND EXISTS (SELECT 1 FROM sightings WHERE product_id = products.id "
                "AND image_url IS NOT NULL)")


def refresh_temperatures(con, polite, radar_cfg, sites):
    """Relee la temperatura de los chollos enlazados recientes (en la página del chollo, con frecuencia baja).
    También rellena la imagen de los que no la tienen."""
    rc = radar_cfg.get("pepper", {}).get("refresh", {})
    site_cfgs = radar_cfg.get("pepper", {}).get("sites", {})
    rows = con.execute(
        "SELECT id, source, external_id, url, posted_at FROM sightings WHERE product_id IS NOT NULL AND source IN ({}) "
        "AND ((first_seen_at >= datetime('now', 'localtime', ?) "
        "      AND (refreshed_at IS NULL OR refreshed_at <= datetime('now', 'localtime', ?))) "
        "     OR (image_url IS NULL AND refreshed_at IS NULL OR image_url IS NULL AND refreshed_at <= datetime('now', 'localtime', '-1 days'))) "
        "ORDER BY COALESCE(refreshed_at, '') LIMIT ?".format(",".join("?" * len(sites))),
        (*sites, f"-{int(rc.get('max_age_days', 3))} days", f"-{float(rc.get('every_hours', 6))} hours",
         int(rc.get("max_per_run", 20)))).fetchall()
    n = 0
    for s in rows:
        r = polite.get(s["url"])
        if r.status_code == 404:
            con.execute("UPDATE sightings SET refreshed_at = ? WHERE id = ?", (now(), s["id"]))
            continue
        temp = temperature_from_page(r.text, s["external_id"])
        img = image_from_page(r.text, s["external_id"], (site_cfgs.get(s["source"]) or {}).get("image_host"))
        con.execute("UPDATE sightings SET temperature = COALESCE(?, temperature), "
                    "temperature_max = MAX(COALESCE(temperature_max, 0), COALESCE(?, 0)), refreshed_at = ?, "
                    "image_url = COALESCE(image_url, ?), speed = MAX(COALESCE(speed, 0), COALESCE(?, 0)) WHERE id = ?",
                    (temp, temp, now(), img, speed(temp, s["posted_at"]), s["id"]))
        if img:
            con.execute("UPDATE products SET image_url = COALESCE(image_url, ?) WHERE id = "
                        "(SELECT product_id FROM sightings WHERE id = ?)", (img, s["id"]))
        n += 1
    return n

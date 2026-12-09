"""🔁 Vuelve el chollo: lo que ya fue chollo caliente en Chollometro y vuelve a ese precio en amazon.es.

Tres pasos, todos con pocas peticiones:
1. Cosecha: la búsqueda de Chollometro ordenada por grados (`sortBy=temp`) da los chollos más calientes del último
   año, caducados incluidos. Se guardan los de Amazon; el ASIN sale de la redirección del chollo (una petición).
2. Precios: una sola búsqueda de amazon.es con varios ASIN separados por «|» devuelve el precio de todos.
3. Publicable: el último chollo caliente caducó, no hay otro activo y el precio de hoy es igual o menor.
"""
from datetime import datetime, timedelta
from urllib.parse import quote, quote_plus

from nucleo.base import now
from productos import amazon_es, chollometro, pepper

FMT = "%Y-%m-%d %H:%M:%S"
MAIN = "amazon"  # búsqueda general: todos los chollos de Amazon, de más a menos calientes


def _cfg(cfg):
    return cfg.get("comeback") or {}


def _ago(days):
    return (datetime.now() - timedelta(days=days)).strftime(FMT)


def _is_amazon(c):
    return "amazon" in f"{c.get('merchant') or ''} {c.get('link_host') or ''}".lower()


# ---------------------------------------------------------------- 1 · cosecha de chollos pasados
def queries(con, cfg):
    """Búsquedas que se cosechan: la general, las de radar.yaml y tus intereses activos."""
    out = [MAIN] + [str(q).strip() for q in (_cfg(cfg).get("queries") or []) if str(q).strip()]
    out += [r["query"] for r in con.execute("SELECT query FROM interests WHERE enabled = 1")]
    seen, uniq = set(), []
    for q in out:
        if q.lower() not in seen:
            seen.add(q.lower())
            uniq.append(q)
    return uniq


def store(con, deals, query, cc, t=None):
    """Guarda los chollos de Amazon de una página de resultados. Devuelve cuántos valen."""
    t = t or now()
    min_t, limit = float(cc.get("min_temperature", 300)), _ago(float(cc.get("max_age_days", 400)))
    n = 0
    for c in deals:
        if not _is_amazon(c) or not c.get("price") or (c.get("temperature") or 0) < min_t \
                or (c.get("published_at") or "") < limit:
            continue
        con.execute("""INSERT INTO past_deals (thread_id, title, url, image_url, price, next_best_price, temperature,
                         published_at, expired, query, found_at, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(thread_id) DO UPDATE SET price = excluded.price, temperature = excluded.temperature,
                         expired = excluded.expired, seen_at = excluded.seen_at,
                         query = CASE WHEN past_deals.query = ? THEN excluded.query ELSE past_deals.query END""",
                    (str(c["thread_id"]), c["title"], c.get("url"), c.get("image_url"), c["price"],
                     c.get("next_best_price"), c["temperature"], c["published_at"], int(bool(c["expired"])), query, t, t,
                     MAIN))
        n += 1
    return n


def harvest(con, polite, base, cfg):
    """Lee unas páginas de chollos pasados y saca el ASIN de unos cuantos. Devuelve estadísticas."""
    cc = _cfg(cfg)
    st = {"pages": 0, "deals": 0, "resolved": 0}
    qs = queries(con, cfg)
    for q in qs:
        con.execute("INSERT OR IGNORE INTO harvest (query) VALUES (?)", (q,))
    q_marks = ",".join("?" * len(qs))
    for i in range(int(cc.get("pages_per_run", 2))):
        # cada vuelta: una página de la lista general de Amazon (la más rica) y el resto, de las demás búsquedas por turno
        h = con.execute("SELECT * FROM harvest WHERE query = ?", (MAIN,)).fetchone() if i == 0 else con.execute(
            f"SELECT * FROM harvest WHERE query IN ({q_marks}) AND query <> ? ORDER BY last_at IS NOT NULL, last_at LIMIT 1",
            qs + [MAIN]).fetchone()
        if not h:
            break
        page = h["page"] + 1
        r = polite.get(f"{base.rstrip('/')}/search?q={quote_plus(h['query'])}&sortBy=temp&page={page}")
        r.raise_for_status()
        deals = chollometro.parse_results(r.text)
        kept = store(con, deals, h["query"], cc)
        st["pages"] += 1
        st["deals"] += kept
        top = int(cc.get("max_pages", 60) if h["query"] == MAIN else cc.get("max_pages_query", 3))
        cold = not deals or max((d.get("temperature") or 0) for d in deals) < float(cc.get("min_temperature", 300))
        con.execute("UPDATE harvest SET page = ?, last_at = ? WHERE query = ?",
                    (0 if cold or page >= top else page, now(), h["query"]))  # al llegar al final, vuelta a empezar
    todo = con.execute("SELECT thread_id FROM past_deals WHERE resolved = 0 ORDER BY temperature DESC LIMIT ?",
                       (int(cc.get("resolves_per_run", 15)),)).fetchall()
    for d in todo:
        r = polite.get(f"{base.rstrip('/')}/visit/threadmain/{d['thread_id']}", allow_redirects=False)
        asin = pepper.asin_from_url(pepper.shop_url_from_redirect(r.headers.get("Location")))
        con.execute("UPDATE past_deals SET asin = ?, resolved = 1 WHERE thread_id = ?", (asin, d["thread_id"]))
        st["resolved"] += 1
    return st


# ---------------------------------------------------------------- 2 · precios en amazon.es, por lotes
def due_asins(con, cfg, n):
    """Los ASIN con chollo pasado a los que más falta les hace mirar el precio (los nunca mirados, primero)."""
    cc = _cfg(cfg)
    rows = con.execute("""SELECT d.asin, MAX(d.temperature) AS temp, p.checked_at FROM past_deals d
                          LEFT JOIN past_prices p ON p.asin = d.asin
                          LEFT JOIN amz_items a ON a.asin = d.asin
                          WHERE d.asin IS NOT NULL AND d.published_at >= ? AND COALESCE(a.status, 'nuevo') <> 'descartado'
                            AND (p.checked_at IS NULL OR p.checked_at <= ?)
                          GROUP BY d.asin ORDER BY p.checked_at IS NOT NULL, p.checked_at, temp DESC LIMIT ?""",
                       (_ago(float(cc.get("max_age_days", 400))), _ago(float(cc.get("recheck_hours", 6)) / 24), n)).fetchall()
    return [r["asin"] for r in rows]


def batch_url(asins):
    return f"{amazon_es.BASE}/s?k={quote('|'.join(asins))}"


def store_prices(con, asins, items, t=None):
    """Apunta el precio de cada ASIN pedido (None si amazon.es no lo devuelve: agotado o retirado)."""
    t = t or now()
    got = {x["asin"]: x for x in items}
    for a in asins:
        x = got.get(a)
        con.execute("INSERT INTO past_prices (asin, price, checked_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(asin) DO UPDATE SET price = excluded.price, checked_at = excluded.checked_at",
                    (a, x["price"] if x else None, t))
        if x and x.get("price"):
            amazon_es._upsert(con, x, t, None)
            amazon_es._record_price(con, a, x["price"], "vuelve", t)
    return sum(1 for a in asins if a in got)


def check_prices(con, fetcher, cfg, sleep=None):
    from nucleo.fetch import detect_block
    from productos import intereses
    cc = _cfg(cfg)
    size = int(cc.get("batch_size", 12))
    todo = due_asins(con, cfg, size * int(cc.get("batches_per_run", 2)))
    st = {"asked": 0, "priced": 0}
    for i in range(0, len(todo), size):
        if i and sleep:
            sleep()
        lot = todo[i:i + size]
        html = fetcher.browser(batch_url(lot), None)
        detect_block(html, "amazon")
        st["asked"] += len(lot)
        st["priced"] += store_prices(con, lot, intereses.parse_search(html))
    return st


# ---------------------------------------------------------------- 3 · lo publicable
def local_active(con, asin, active_days=30):
    """¿Hay un chollo vivo de este ASIN entre lo que WebWatch ya ha leído de Chollometro? Devuelve su URL."""
    r = con.execute("SELECT url FROM past_deals WHERE asin = ? AND expired = 0 AND published_at >= ? "
                    "ORDER BY published_at DESC LIMIT 1", (asin, _ago(active_days))).fetchone()
    if r:
        return r["url"] or True
    r = con.execute("SELECT url FROM sightings WHERE source = 'chollometro' AND asin = ? AND posted_at >= ? "
                    "ORDER BY posted_at DESC LIMIT 1", (asin, _ago(7))).fetchone()  # del feed: recién publicado
    return (r["url"] or True) if r else None


def listing(con, cfg):
    """Productos cuyo último chollo caliente caducó y hoy están a ese precio o menos (sin chollo activo conocido)."""
    cc = _cfg(cfg)
    tol = 1 + float(cc.get("tolerance", 0.03))
    rows = con.execute("""
        SELECT d.asin, d.thread_id, d.title AS deal_title, d.url AS deal_url, d.price AS deal_price,
               d.temperature AS deal_temp, d.published_at AS deal_at, d.expired, d.query, d.image_url AS deal_image,
               p.price, p.checked_at,
               a.title, a.image_url, a.rating, a.reviews, a.status, a.es_status, a.es_url, a.es_manual,
               a.es_checked_at, a.notified_price, a.category,
               (SELECT COUNT(*) FROM past_deals x WHERE x.asin = d.asin) AS deals_n,
               (SELECT MIN(x.price) FROM past_deals x WHERE x.asin = d.asin) AS best_price
        FROM past_deals d
        JOIN past_prices p ON p.asin = d.asin
        LEFT JOIN amz_items a ON a.asin = d.asin
        WHERE d.asin IS NOT NULL AND d.published_at >= ? AND p.price IS NOT NULL AND p.checked_at >= ?
          AND d.published_at = (SELECT MAX(x.published_at) FROM past_deals x WHERE x.asin = d.asin)
          AND COALESCE(a.status, 'nuevo') <> 'descartado'
        ORDER BY d.temperature DESC""", (_ago(float(cc.get("max_age_days", 400))), _ago(2))).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if not d["expired"] or d["price"] > d["deal_price"] * tol or local_active(con, d["asin"]):
            continue
        d["title"] = d["title"] or d["deal_title"]
        d["image_url"] = d["image_url"] or d["deal_image"]
        d["status"] = d["status"] or "nuevo"
        d["url"] = f"{amazon_es.BASE}/dp/{d['asin']}"
        d["saving"] = round(1 - d["price"] / d["deal_price"], 3) if d["deal_price"] else 0
        d["signals"] = ["vuelve"]
        out.append(d)
    return out


def stats(con, cfg):
    cc = _cfg(cfg)
    r = con.execute("""SELECT COUNT(DISTINCT asin) AS products, SUM(resolved = 0) AS pending FROM past_deals
                       WHERE published_at >= ?""", (_ago(float(cc.get("max_age_days", 400))),)).fetchone()
    p = con.execute("SELECT COUNT(*) AS n, MAX(checked_at) AS last FROM past_prices WHERE checked_at >= ?",
                    (_ago(1),)).fetchone()
    return {"products": r["products"] or 0, "pending": r["pending"] or 0, "checked_today": p["n"], "last_check": p["last"]}


def to_notify(items, cfg):
    """Solo lo ya buscado en Chollometro y libre; una vez por producto (otra si baja un 5 % más)."""
    cc = _cfg(cfg)
    if not cc.get("notify", True):
        return []
    out = [it for it in items if it["status"] == "nuevo" and it["es_status"] in ("sin_chollo", "pasado")
           and not (it["notified_price"] and it["price"] > it["notified_price"] * 0.95)]
    return out[:int(cc.get("max_alerts_per_run", 3))]


def message(it):
    eur = lambda v: f"{v:.2f} €".replace(".", ",")  # noqa: E731
    return "\n".join([
        f"🔁 Vuelve el chollo: {it['title'][:110]}",
        f"{eur(it['price'])} en amazon.es · fue chollo a {eur(it['deal_price'])} "
        f"({it['deal_temp']:.0f}°, {it['deal_at'][:10]}, ya caducado)",
        "🥇 Sin chollo activo en Chollometro: lo puedes publicar",
        it["url"], f"Chollo anterior: {it['deal_url']}"])


def notify_new(con, items, cfg, send):
    sent = 0
    for it in to_notify(items, cfg):
        send(message(it))
        con.execute("UPDATE amz_items SET notified_at = ?, notified_price = ? WHERE asin = ?", (now(), it["price"], it["asin"]))
        sent += 1
    return sent

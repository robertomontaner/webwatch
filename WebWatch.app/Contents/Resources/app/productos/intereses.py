"""🎯 Monitorizar: tus intereses («consola nintendo switch 2», «aspiradora sin cable»).

Cada búsqueda que haces se guarda como interés (y lo puedes quitar). El radar los busca solos en amazon.es (con el
navegador del bot) y en Chollometro, se queda con lo que de verdad es eso y avisa cuando baja.

Qué cuenta como «es eso»:
- Los primeros resultados de Amazon (su orden ya es bueno), sin patrocinados.
- Rango de precio: fuera lo que cuesta menos del 40 % del precio típico de los cinco primeros (juegos, fundas y
  accesorios cuando buscas la consola) o más de tu precio máximo.
- Palabras a excluir y resultados marcados «No es esto».
"""
import re
import statistics
from datetime import datetime, timedelta
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from nucleo.base import now
from productos import amazon_es, chollometro, gustos, tiendas

FMT = "%Y-%m-%d %H:%M:%S"


# ---------------------------------------------------------------- lista de intereses
def listing(con):
    rows = con.execute("SELECT * FROM interests ORDER BY enabled DESC, created_at DESC").fetchall()
    hits = con.execute("SELECT * FROM interest_hits WHERE hidden = 0 ORDER BY price IS NULL, price").fetchall()
    by = {}
    for h in hits:
        by.setdefault(h["interest_id"], []).append(dict(h))
    asins = {h["asin"] for h in hits if h["asin"]}
    status = {}
    if asins:
        q = ",".join("?" * len(asins))
        status = {r["asin"]: dict(r) for r in con.execute(
            f"SELECT asin, status, es_status, es_url, es_manual FROM amz_items WHERE asin IN ({q})", list(asins))}
    recent = (datetime.now() - timedelta(hours=NEW_HOURS)).strftime(FMT)
    base = _baselines(con)
    out = []
    for r in rows:
        d = dict(r)
        hs = by.get(r["id"], [])
        for h in hs:
            h["drop"] = bool(h["min_before"] and h["price"] and h["price"] < h["min_before"] * 0.95)
            h["new"] = _is_new(h, base, recent)
            a = status.get(h["asin"]) or {}
            h["watching"] = a.get("status") == "vigilando"
            h["es_status"], h["es_url"], h["es_manual"] = a.get("es_status"), a.get("es_url"), a.get("es_manual")
        hs.sort(key=lambda h: (not h["drop"], not h["new"], h["kind"] != "chollometro", h["price"] or 9e9))
        d["hits"] = hs
        d["new_n"] = sum(h["new"] for h in hs)
        d["best"] = min((h["price"] for h in hs if h["price"] and h["kind"] != "chollometro"), default=None)
        out.append(d)
    return out


def add(con, query, origin="manual"):
    """Añade (o reactiva) un interés. Devuelve su id."""
    q = re.sub(r"\s+", " ", (query or "").strip())
    if len(q) < 3:
        raise ValueError("Escribe al menos 3 letras")
    r = con.execute("SELECT id FROM interests WHERE query = ? COLLATE NOCASE", (q,)).fetchone()
    if r:
        con.execute("UPDATE interests SET enabled = 1 WHERE id = ?", (r["id"],))
        return r["id"]
    return con.execute("INSERT INTO interests (query, origin, created_at) VALUES (?, ?, ?)", (q[:120], origin, now())).lastrowid


def act(con, b):
    """Acciones del panel: borrar, pausar, editar (excluir/precios) y «No es esto» sobre un resultado."""
    a, iid = b.get("action"), int(b.get("id") or 0)
    if a == "add":
        return {"ok": True, "id": add(con, b.get("query"))}
    if not con.execute("SELECT 1 FROM interests WHERE id = ?", (iid,)).fetchone():
        raise ValueError("Ese interés ya no existe")
    if a == "delete":
        con.execute("DELETE FROM interest_hits WHERE interest_id = ?", (iid,))
        con.execute("DELETE FROM interests WHERE id = ?", (iid,))
    elif a == "toggle":
        con.execute("UPDATE interests SET enabled = 1 - enabled WHERE id = ?", (iid,))
    elif a == "edit":
        def price(v):
            return float(str(v).replace(",", ".")) if str(v or "").strip() else None
        con.execute("UPDATE interests SET exclude = ?, min_price = ?, max_price = ? WHERE id = ?",
                    ((b.get("exclude") or "").strip()[:200] or None, price(b.get("min_price")), price(b.get("max_price")), iid))
        _refilter(con, iid)
    elif a == "hide":
        con.execute("UPDATE interest_hits SET hidden = 2 WHERE interest_id = ? AND kind = ? AND ref = ?",  # 2: a mano
                    (iid, b.get("kind"), b.get("ref")))
    else:
        raise ValueError("Acción no válida")
    return {"ok": True}


NEW_HOURS = 48


def _baselines(con):
    """Primera vez que cada búsqueda dio resultados en cada sitio (Amazon, Chollometro, cada tienda)."""
    return {(r["interest_id"], r["kind"], r["m"]): r["t"] for r in con.execute(
        "SELECT interest_id, kind, CASE WHEN kind = 'tienda' THEN merchant ELSE '' END AS m, MIN(first_seen) AS t "
        "FROM interest_hits GROUP BY 1, 2, 3")}


def _is_new(h, base, recent):
    """Apareció hace poco y después de la primera lectura de ese sitio para esa búsqueda: novedad (se ve en el
    panel). Lo que sale la primera vez que se busca en un sitio no cuenta."""
    first = base.get((h["interest_id"], h["kind"], h["merchant"] if h["kind"] == "tienda" else ""))
    return bool(first and h["first_seen"] >= recent and h["first_seen"] > first)


def due(con, every_hours, limit):
    return con.execute("SELECT * FROM interests WHERE enabled = 1 AND (last_run_at IS NULL OR last_run_at <= ?) "
                       "ORDER BY COALESCE(last_run_at, ''), id LIMIT ?",
                       ((datetime.now() - timedelta(hours=every_hours)).strftime(FMT), limit)).fetchall()


# ---------------------------------------------------------------- amazon.es: página de búsqueda
def search_url(query):
    return f"{amazon_es.BASE}/s?k={quote_plus(query)}"


def _reviews(text):
    t = (text or "").strip("() \xa0").replace("\xa0", " ").lower()
    m = re.match(r"([\d.,]+)\s*(mil)?", t)
    if not m:
        return None
    n = float(m.group(1).replace(".", "").replace(",", ".")) if m.group(2) else float(m.group(1).replace(".", "").replace(",", ""))
    return int(n * 1000) if m.group(2) else int(n)


def _price(el):
    if not el:
        return None
    m = re.search(r"([\d.]+,\d{2}|\d+)", el.get_text())
    return float(m.group(1).replace(".", "").replace(",", ".")) if m else None


def parse_search(page_html):
    """Resultados orgánicos (sin «Patrocinado») con precio."""
    soup = BeautifulSoup(page_html, "html.parser")
    out = []
    for r in soup.select('div[data-component-type="s-search-result"]'):
        asin = r.get("data-asin")
        if not asin or any(s.get_text(strip=True) == "Patrocinado" for s in r.select("span")):
            continue
        price = _price(r.select_one(".a-price:not(.a-text-price) .a-offscreen"))
        if price is None:
            continue
        h2 = r.select_one("h2")
        rt = r.select_one(".a-icon-alt")
        rv = next((a for a in r.select("a") if re.match(r"^\([\d.,\s\xa0mil]+\)$", a.get_text(strip=True))), None)
        img = r.select_one("img.s-image")
        out.append({
            "asin": asin, "title": h2.get_text(" ", strip=True) if h2 else "", "price": price,
            "basis_price": _price(r.select_one(".a-text-price .a-offscreen")),
            "rating": float(rt.get_text().split()[0].replace(",", ".")) if rt and re.match(r"[\d,]+", rt.get_text()) else None,
            "reviews": _reviews(rv.get_text(strip=True)) if rv else None,
            "image_url": img.get("src") if img else None,
        })
    return out


# ---------------------------------------------------------------- relevancia
def _excluded(title, exclude):
    ws = set(gustos.words(title))
    return any(x in ws for x in gustos.words(exclude or ""))


def price_band(prices, it):
    """(mínimo, máximo) para este interés: el del usuario o el 40 % del precio típico de los primeros resultados."""
    lo = it["min_price"]
    if lo is None and len(prices) >= 3:
        lo = round(statistics.median(prices[:5]) * 0.4, 2)
    return lo, it["max_price"]


def relevant(items, it, top=20):
    items = [x for x in items if not _excluded(x["title"], it["exclude"])][:top]
    lo, hi = price_band([x["price"] for x in items if x["price"]], it)
    return [x for x in items if x["price"] and (lo is None or x["price"] >= lo) and (hi is None or x["price"] <= hi)], (lo, hi)


# ---------------------------------------------------------------- guardar y ejecutar
def _save_hit(con, iid, kind, d, t):
    old = con.execute("SELECT price, min_seen FROM interest_hits WHERE interest_id = ? AND kind = ? AND ref = ?",
                      (iid, kind, d["ref"])).fetchone()
    min_before = old["min_seen"] if old else None
    con.execute("""INSERT INTO interest_hits (interest_id, kind, ref, title, url, image_url, price, basis_price, rating,
                     reviews, expired, temperature, first_seen, last_seen, min_seen, min_before, asin, merchant)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                   ON CONFLICT(interest_id, kind, ref) DO UPDATE SET title = excluded.title, url = excluded.url,
                     image_url = COALESCE(excluded.image_url, image_url), price = excluded.price,
                     basis_price = excluded.basis_price, rating = excluded.rating, reviews = excluded.reviews,
                     expired = excluded.expired, temperature = excluded.temperature, last_seen = excluded.last_seen,
                     asin = COALESCE(excluded.asin, asin), merchant = COALESCE(excluded.merchant, merchant), min_before = min_seen, min_seen = MIN(COALESCE(min_seen, excluded.price), excluded.price)""",
                (iid, kind, d["ref"], d["title"], d["url"], d.get("image_url"), d["price"], d.get("basis_price"),
                 d.get("rating"), d.get("reviews"), int(bool(d.get("expired"))), d.get("temperature"), t, t, d["price"],
                 d.get("asin") if kind != "chollometro" else None, "Amazon" if kind == "amazon" else d.get("merchant")))
    return min_before


def run_one(con, it, fetcher, polite, cfg, log=print):
    """Busca un interés en amazon.es, en Chollometro y en las otras tiendas.
    Devuelve {"amazon": n, "chollometro": n, "tiendas": n}."""
    from nucleo.fetch import detect_block
    t = now()
    stats = {"amazon": 0, "chollometro": 0, "tiendas": 0}
    html = fetcher.browser(search_url(it["query"]), None)
    detect_block(html, "amazon")
    found, (lo, hi) = relevant(parse_search(html), it, int((cfg.get("monitor") or {}).get("top_results", 20)))
    seen = set()
    for x in found:
        amazon_es._upsert(con, x, t, None)  # historial compartido con ✨ Descubrir
        amazon_es._record_price(con, x["asin"], x["price"], "busqueda", t)
        _save_hit(con, it["id"], "amazon", dict(x, ref=x["asin"], url=f"{amazon_es.BASE}/dp/{x['asin']}"), t)
        seen.add(x["asin"])
        stats["amazon"] += 1
    base = (((cfg.get("pepper") or {}).get("sites") or {}).get("chollometro") or {}).get("base")
    if base and polite is not None:
        r = polite.get(f"{base.rstrip('/')}/search?q={quote_plus(it['query'])}")
        r.raise_for_status()
        limit = (datetime.now() - timedelta(days=30)).strftime(FMT)
        for c in chollometro.parse_results(r.text):
            if c["expired"] or (c["published_at"] or "") < limit or not c["price"] or _excluded(c["title"], it["exclude"]):
                continue
            if (lo is not None and c["price"] < lo) or (hi is not None and c["price"] > hi):
                continue
            main, ws = gustos.words(it["query"])[:3], set(gustos.words(c["title"]))
            if sum(w in ws for w in main) < min(2, len(main)):
                continue  # la búsqueda de Pepper es floja: tienen que estar las palabras principales
            _save_hit(con, it["id"], "chollometro", dict(c, ref=str(c["thread_id"])), t)
            stats["chollometro"] += 1
    if polite is not None:
        stats["tiendas"] = _run_shops(con, it, polite, cfg, lo, hi, t, log)
    # lo que ya no sale en Amazon (agotado, otra búsqueda) no se borra: se queda con su última fecha
    con.execute("UPDATE interests SET last_run_at = ?, last_found = ?, last_error = NULL, band_min = ?, "
                "runs = runs + 1 WHERE id = ?",
                (t, stats["amazon"] + stats["chollometro"] + stats["tiendas"], lo, it["id"]))
    log(f"[{now()}] Radar · interés «{it['query']}»: {stats}", flush=True)
    return stats


def _on_topic(title, query):
    """Los buscadores de las tiendas devuelven de todo: tienen que estar las palabras principales de la búsqueda."""
    main, ws = gustos.words(query)[:3], set(gustos.words(title))
    return bool(main) and sum(w in ws for w in main) >= min(2, len(main))


def _run_shops(con, it, polite, cfg, lo, hi, t, log=print):
    """Las otras tiendas, una petición a cada una. La que falla (bloqueo, formato nuevo) se salta."""
    top = int((cfg.get("monitor") or {}).get("shop_results", 8))
    n = 0
    for key, shop in tiendas.shops(cfg).items():
        try:
            found = tiendas.search(polite, shop, it["query"])
        except Exception as e:  # noqa: BLE001
            log(f"[{now()}] Radar · «{it['query']}» en {shop.get('name', key)}: {type(e).__name__}: {str(e)[:80]}",
                flush=True)
            continue
        kept = 0
        for x in found:
            if kept >= top:
                break
            if _excluded(x["title"], it["exclude"]) or not _on_topic(x["title"], it["query"]):
                continue
            if (lo is not None and x["price"] < lo) or (hi is not None and x["price"] > hi):
                continue
            name = shop.get("name") or key
            # la URL hace de identificador (como el ASIN): historial y estado en Chollometro compartidos
            amazon_es._upsert(con, {"asin": x["url"], "title": x["title"], "price": x["price"],
                                    "image_url": x["image_url"], "rating": x["rating"], "reviews": x["reviews"]}, t, None)
            amazon_es._record_price(con, x["url"], x["price"], "busqueda", t)
            _save_hit(con, it["id"], "tienda", dict(x, ref=x["url"], asin=x["url"], merchant=name), t)
            kept += 1
        n += kept
    return n


def _refilter(con, iid):
    """Tras editar excluir/precios: oculta los resultados que ya no encajan (sin volver a buscar)."""
    it = con.execute("SELECT * FROM interests WHERE id = ?", (iid,)).fetchone()
    lo = it["min_price"] if it["min_price"] is not None else it["band_min"]
    for h in con.execute("SELECT kind, ref, title, price FROM interest_hits WHERE interest_id = ?", (iid,)).fetchall():
        bad = _excluded(h["title"], it["exclude"]) or (h["price"] and ((lo is not None and h["price"] < lo) or
                                                                       (it["max_price"] is not None and h["price"] > it["max_price"])))
        con.execute("UPDATE interest_hits SET hidden = ? WHERE interest_id = ? AND kind = ? AND ref = ? AND hidden <> 2",
                    (int(bool(bad)), iid, h["kind"], h["ref"]))


# ---------------------------------------------------------------- comprobar en Chollometro y avisos
def _interesting(h, big):
    """(orden, motivo) de un resultado que merece aviso de Telegram; None si no."""
    p = h["price"]
    if not p or h["kind"] == "chollometro":
        return None
    if h["max_price"] and p <= h["max_price"] and (h["min_before"] is None or h["min_before"] > h["max_price"]):
        return 0, f"🎯 Por debajo de tu máximo ({h['max_price']:.2f} €)".replace(".", ",")
    if h["min_before"] and p <= h["min_before"] * (1 - big):
        return 1, f"📉 Baja un {round((1 - p / h['min_before']) * 100)} %: antes {h['min_before']:.2f} €".replace(".", ",")
    return None


def _latest(con):
    return con.execute("""SELECT h.*, i.query, i.max_price, i.runs, a.es_status, a.es_checked_at,
                                 a.es_manual, a.es_url
                          FROM interest_hits h JOIN interests i ON i.id = h.interest_id
                          LEFT JOIN amz_items a ON a.asin = h.asin
                          WHERE h.hidden = 0 AND i.enabled = 1 AND h.last_seen = i.last_run_at""").fetchall()


def to_check(con, mc, n):
    """Resultados que toca comprobar en Chollometro: primero lo que va a avisar, luego bajadas y novedades, y el
    resto por precio. Los ya comprobados hace poco no se repiten."""
    big = float(mc.get("telegram_drop", 0.15))
    old = (datetime.now() - timedelta(hours=float(mc.get("es_recheck_hours", 6)))).strftime(FMT)
    recent = (datetime.now() - timedelta(hours=NEW_HOURS)).strftime(FMT)
    base = _baselines(con)
    rows = []
    for h in _latest(con):
        if h["kind"] == "chollometro" or not h["asin"] or not h["price"] or h["es_manual"]:
            continue
        if h["es_checked_at"] and h["es_checked_at"] > old:
            continue
        drop = bool(h["min_before"] and h["price"] < h["min_before"] * 0.95)
        rank = 0 if _interesting(h, big) else 1 if drop else 2 if _is_new(h, base, recent) else 3
        rows.append((rank, h["es_checked_at"] or "", h["price"], h))
    rows.sort(key=lambda r: r[:3])
    seen, out = set(), []
    for *_, h in rows:
        if h["asin"] not in seen:
            seen.add(h["asin"])
            out.append(h)
    return out[:n]


def to_notify(con, mc=None, again=0.05):
    """Telegram, solo lo muy interesante: entra por debajo de tu precio máximo, o baja mucho (15 %) respecto al
    mínimo visto y no está ya publicado en Chollometro. Las novedades y las bajadas pequeñas se ven en el panel."""
    big = float((mc or {}).get("telegram_drop", 0.15))
    out = []
    for h in _latest(con):
        p = h["price"]
        if not p or (h["notified_price"] and p > h["notified_price"] * (1 - again)):
            continue
        why = _interesting(h, big)
        if not why or (why[0] == 1 and h["es_status"] == "activo"):
            continue
        out.append((why[0], h, why[1]))
    out.sort(key=lambda x: (x[0], x[1]["price"]))
    return [(h, why) for _, h, why in out]


ES_LINE = {"sin_chollo": "🥇 Libre: no está en Chollometro", "pasado": "🥇 Libre: solo hay chollos caducados",
           "activo": "🔥 Ya está publicado en Chollometro"}


def message(h, why):
    shop = "amazon.es" if h["kind"] == "amazon" else h["merchant"] or "tienda"
    es = ES_LINE.get(h["es_status"], "Chollometro: sin comprobar")
    return (f"🎯 {h['query']}: {why}\n{h['title'][:110]}\n" + f"{h['price']:.2f} €".replace(".", ",") +
            f" · {shop}\n{es}\n{h['url']}")


def notify_new(con, send, max_per_run=5, mc=None):
    sent = 0
    for h, why in to_notify(con, mc)[:max_per_run]:
        send(message(h, why))
        con.execute("UPDATE interest_hits SET notified_price = ? WHERE interest_id = ? AND kind = ? AND ref = ?",
                    (h["price"], h["interest_id"], h["kind"], h["ref"]))
        sent += 1
    return sent

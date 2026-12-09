"""Descubrir en amazon.es: ofertas por categoría, más vendidos y novedades, leídos con el navegador del bot.

- Pocas páginas por hora y con pausa al azar entre ellas. Si Amazon pide captcha se lanza Blocked y quien llama
  pausa la fuente hasta el día siguiente: nunca se intenta saltar.
- Cada producto visto se guarda con su precio (amz_prices): así hay historial propio para ver bajadas y errores
  de precio aunque Amazon no lo enseñe.
- «Sube en ventas» se calcula comparando el puesto en Más vendidos entre lecturas (la página «Productos del
  momento» de amazon.es sale vacía sin sesión).
"""
import json
import random
import re
import statistics
import time
from datetime import datetime, timedelta
from urllib.parse import quote

from bs4 import BeautifulSoup

from nucleo.base import now

BASE = "https://www.amazon.es"
FMT = "%Y-%m-%d %H:%M:%S"
TRUSTED = ("mediano", "más bajo", "mas bajo")  # referencias de precio real (no el «recomendado» del fabricante)
LISTS = {"mas_vendidos": "bestsellers", "novedades": "new-releases"}
SIGNALS = {"error": "💥 Error de precio", "bajada": "📉 Bajada", "flash": "⚡ Flash", "sube": "📈 Sube en ventas"}


# ---------------------------------------------------------------- lectura de páginas
def deals_url(department):
    w = json.dumps(json.dumps({"state": {"refinementFilters": {"departments": [str(department)]}}, "version": 1}))
    return f"{BASE}/deals?discounts-widget={quote(quote(w, safe=''), safe='')}"


def list_url(kind, slug):
    return f"{BASE}/gp/{LISTS[kind]}/{slug}"


def _num(x):
    try:
        return float(str(x).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _text(fragments):
    return "".join(f.get("text", "") for f in ((fragments or {}).get("content") or {}).get("fragments") or []).strip()


def parse_deals(page_html):
    """Ofertas de la página /deals: van en el JSON con el que la página monta su rejilla."""
    soup = BeautifulSoup(page_html, "html.parser")
    dec = json.JSONDecoder()
    out, seen = [], set()
    for sc in soup.find_all("script"):
        t = sc.string or ""
        if '"productSearchResponse"' not in t:
            continue
        for m in re.finditer(r"mountWidget\(", t):
            j = t.find("{", m.end())
            try:
                obj, _ = dec.raw_decode(t, j)
            except ValueError:
                continue
            for p in ((obj.get("productSearchResponse") or {}).get("products") or []):
                asin = p.get("asin")
                pr = p.get("price") or {}
                price = _num((pr.get("priceToPay") or {}).get("price"))
                if not asin or asin in seen or price is None:
                    continue
                seen.add(asin)
                basis = pr.get("basisPrice") or {}
                img = (p.get("image") or {}).get("hiRes") or (p.get("image") or {}).get("lowRes") or {}
                rev = p.get("customerReviews") or {}
                out.append({
                    "asin": asin, "title": (p.get("title") or "").strip(), "price": price,
                    "basis_price": _num(basis.get("price")), "basis_label": (basis.get("label") or "").strip(" :") or None,
                    "badge": _text((p.get("dealBadge") or {}).get("messaging")) or None,
                    "rating": _num(((rev.get("rating") or {}).get("shortDisplayString"))),
                    "reviews": (rev.get("count") or {}).get("value"),
                    "image_url": f"{img['baseUrl']}._AC_SL300_.{img.get('extension', 'jpg')}" if img.get("baseUrl") else None,
                    "departments": ((p.get("meta") or {}).get("departmentIds") or []),
                })
    return out


def parse_list(page_html):
    """Más vendidos / Novedades: tarjetas con puesto, título, precio y valoración."""
    soup = BeautifulSoup(page_html, "html.parser")
    out, seen = [], set()
    for card in soup.select(".zg-grid-general-faceout"):
        box = card.find_parent(attrs={"data-asin": True}) or card
        a = card.find("a", href=re.compile(r"/dp/[A-Z0-9]{10}"))
        asin = box.get("data-asin") or (re.search(r"/dp/([A-Z0-9]{10})", a["href"]).group(1) if a else None)
        if not asin or asin in seen:
            continue
        seen.add(asin)
        rank_el = box.select_one(".zg-bdg-text")
        img = card.find("img")
        title_el = card.select_one("[class*='line-clamp']")
        price_el = card.select_one("[class*='p13n-sc-price']") or card.select_one(".a-color-price")
        rating_el = card.select_one(".a-icon-alt")
        rev_el = card.select_one(".a-size-small")
        price = None
        if price_el:
            m = re.search(r"([\d.]+,\d{2}|\d+)", price_el.get_text())
            price = _num(m.group(1).replace(".", "")) if m else None
        out.append({
            "asin": asin,
            "rank": int(re.sub(r"\D", "", rank_el.get_text()) or 0) or None if rank_el else None,
            "title": (title_el.get_text(" ", strip=True) if title_el else (img.get("alt") if img else "")) or "",
            "price": price,
            "rating": _num(re.match(r"([\d,]+)", rating_el.get_text()).group(1)) if rating_el and re.match(r"[\d,]+", rating_el.get_text()) else None,
            "reviews": int(re.sub(r"\D", "", rev_el.get_text()) or 0) or None if rev_el else None,
            "image_url": img.get("src") if img else None,
        })
    return out


# ---------------------------------------------------------------- guardar
def _record_price(con, asin, price, source, t):
    if price is None:
        return
    last = con.execute("SELECT price, at FROM amz_prices WHERE asin = ? ORDER BY at DESC LIMIT 1", (asin,)).fetchone()
    stale = (datetime.now() - timedelta(hours=6)).strftime(FMT)
    if not last or last["price"] != price or last["at"] <= stale:
        con.execute("INSERT INTO amz_prices (asin, at, price, source) VALUES (?, ?, ?, ?)", (asin, t, price, source))


def _upsert(con, d, t, category):
    con.execute("""INSERT INTO amz_items (asin, title, image_url, category, first_seen, last_seen, price, rating, reviews)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(asin) DO UPDATE SET title = CASE WHEN excluded.title <> '' THEN excluded.title ELSE title END,
                     image_url = COALESCE(excluded.image_url, image_url), category = COALESCE(category, excluded.category),
                     last_seen = excluded.last_seen, price = COALESCE(excluded.price, price),
                     rating = COALESCE(excluded.rating, rating), reviews = COALESCE(excluded.reviews, reviews)""",
                (d["asin"], d.get("title") or "", d.get("image_url"), category, t, t, d.get("price"), d.get("rating"),
                 d.get("reviews")))


def store_deals(con, items, category, t=None):
    t = t or now()
    for d in items:
        _upsert(con, d, t, category)
        con.execute("UPDATE amz_items SET deal_seen = ?, basis_price = ?, basis_label = ?, badge = ? WHERE asin = ?",
                    (t, d.get("basis_price"), d.get("basis_label"), d.get("badge"), d["asin"]))
        _record_price(con, d["asin"], d["price"], "ofertas", t)
    return len(items)


def store_list(con, kind, slug, items, category, t=None):
    t = t or now()
    key = f"{kind}:{slug}"
    for d in items:
        _upsert(con, d, t, category)
        old = con.execute("SELECT list_key, rank FROM amz_items WHERE asin = ?", (d["asin"],)).fetchone()
        prev = old["rank"] if old and old["list_key"] == key else None
        con.execute("UPDATE amz_items SET list_key = ?, list_seen = ?, rank = ?, rank_prev = ?, "
                    "is_new_release = MAX(is_new_release, ?) WHERE asin = ?",
                    (key, t, d.get("rank"), prev, int(kind == "novedades"), d["asin"]))
        _record_price(con, d["asin"], d.get("price"), kind, t)
    con.execute("INSERT INTO amz_lists (key, reads, last_read) VALUES (?, 1, ?) ON CONFLICT(key) DO UPDATE SET "
                "reads = reads + 1, last_read = excluded.last_read", (key, t))
    return len(items)


def _category_maps(acfg):
    dep = {str(d): c for c, ds in (acfg.get("departments") or {}).items() for d in (ds or [])}
    lst = {s: c for c, ss in (acfg.get("lists") or {}).items() for s in (ss or [])}
    return dep, lst


def read(fetcher, con, acfg, which, log=print, sleep=time.sleep):
    """Lee las páginas de `which` («ofertas» o «listas»). Devuelve {página: productos}. Blocked se propaga."""
    from nucleo.fetch import detect_block
    dep, lst = _category_maps(acfg)
    lo, hi = acfg.get("pause_seconds", (5, 10))
    pages = []
    if which == "ofertas":
        pages = [(f"ofertas:{d}", deals_url(d), c) for d, c in dep.items()]
    else:
        pages = [(f"{k}:{s}", list_url(k, s), c) for k in (acfg.get("list_kinds") or list(LISTS)) for s, c in lst.items()]
    stats = {}
    for n, (key, url, cat) in enumerate(pages):
        if n:
            sleep(random.uniform(lo, hi))
        html = fetcher.browser(url, None)
        detect_block(html, "amazon")
        if which == "ofertas":
            stats[key] = store_deals(con, parse_deals(html), cat)
        else:
            kind, slug = key.split(":", 1)
            stats[key] = store_list(con, kind, slug, parse_list(html), cat)
        log(f"[{now()}] Radar · amazon.es {key}: {stats[key]} productos", flush=True)
    return stats


# ---------------------------------------------------------------- señales y lista
def _history(con, asins):
    out = {a: [] for a in asins}
    if not asins:
        return out
    q = ",".join("?" * len(asins))
    for r in con.execute(f"SELECT asin, at, price FROM amz_prices WHERE asin IN ({q}) "
                         "AND at >= datetime('now', 'localtime', '-60 days') ORDER BY at", list(asins)):
        out[r["asin"]].append((r["at"], r["price"]))
    return out


def signals_of(it, hist, reads, sig, t_now=None):
    """Señales de un producto a partir de lo guardado. `hist`: [(at, precio)] ordenado; `reads`: lecturas de su lista."""
    t_now = t_now or datetime.now()
    fresh_deal = (t_now - timedelta(hours=float(sig.get("deal_hours", 3)))).strftime(FMT)
    fresh_list = (t_now - timedelta(days=1)).strftime(FMT)
    price = it["price"]
    out, info = [], {}
    deal = bool(it["deal_seen"] and it["deal_seen"] >= fresh_deal)
    disc = None
    if deal and it["basis_price"] and price and it["basis_price"] > price:
        disc = 1 - price / it["basis_price"]
        trusted = (it["basis_label"] or "").lower().startswith(TRUSTED)
        info.update(discount=round(disc, 3), basis_trusted=trusted)
        lim = float(sig.get("error_discount_trusted", 0.5)) if trusted else float(sig.get("error_discount", 0.7))
        if disc >= lim:
            out.append("error")
        elif trusted and disc >= float(sig.get("drop_trusted", 0.25)):
            out.append("bajada")  # frente a su precio mediano o el más bajo: bajada de verdad (el «recomendado», no)
    if deal and re.search(r"flash|limitada", it["badge"] or "", re.I):
        out.append("flash")
    # historial propio: el precio de ahora frente a lo visto antes (sin contar las últimas 2 horas)
    cut = (t_now - timedelta(hours=2)).strftime(FMT)
    before = [p for at, p in hist if at < cut]
    if price and before:
        low, med = min(before), statistics.median(before)
        info.update(min_before=low, median=med, seen=len(before))
        if price <= low * (1 - float(sig.get("drop_vs_min", 0.05))) and "bajada" not in out:
            out.append("bajada")
        if len(before) >= 3 and price <= med * (1 - float(sig.get("error_vs_median", 0.5))) and "error" not in out:
            out.append("error")
    if it["list_seen"] and it["list_seen"] >= fresh_list and it["list_key"] and it["list_key"].startswith("mas_vendidos"):
        if it["rank"] and reads > 1:
            if it["rank_prev"] is None and it["rank"] <= int(sig.get("enter_top", 20)):
                out.append("sube")
                info["rank_move"] = "entra"
            elif it["rank_prev"] and it["rank_prev"] - it["rank"] >= int(sig.get("rise_positions", 5)):
                out.append("sube")
                info["rank_move"] = it["rank_prev"] - it["rank"]
    return out, info


def nota(sigs, info, it, sig):
    """0-100: cuánto merece la pena mirarlo."""
    n = 0.0
    n += min(info.get("discount") or 0, 0.7) / 0.7 * (35 if info.get("basis_trusted") else 15)
    n += 35 if "error" in sigs else 0
    n += 20 if "bajada" in sigs else 0
    n += 5 if "flash" in sigs else 0
    n += 20 if "sube" in sigs else 0
    if it["rating"] is not None and it["rating"] < float(sig.get("min_rating", 3.8)):
        n -= 15
    if it["reviews"] is not None and it["reviews"] < int(sig.get("min_reviews", 20)):
        n -= 8
    if it["es_status"] == "activo":
        n -= 20
    return max(0, min(100, round(n)))


def listing(con, acfg, statuses=("nuevo",), limit=400, days=3):
    sig = acfg.get("signals") or {}
    q = ",".join("?" * len(statuses))
    rows = con.execute(f"SELECT * FROM amz_items WHERE status IN ({q}) AND asin NOT LIKE 'http%' "  # solo Amazon
                       "AND last_seen >= datetime('now', 'localtime', ?) "
                       "ORDER BY last_seen DESC LIMIT 800", (*statuses, f"-{days} days")).fetchall()
    reads = {r["key"]: r["reads"] for r in con.execute("SELECT key, reads FROM amz_lists")}
    hist = _history(con, [r["asin"] for r in rows])
    out = []
    for r in rows:
        it = dict(r)
        sigs, info = signals_of(it, hist[it["asin"]], reads.get(it["list_key"], 0), sig)
        it.update(signals=sigs, nota=nota(sigs, info, it, sig), url=f"{BASE}/dp/{it['asin']}", **info)
        it["history"] = [p for _, p in hist[it["asin"]][-30:]]
        out.append(it)
    out.sort(key=lambda x: -x["nota"])  # estable: a igual nota, lo visto más recientemente
    return out[:limit]


def solid(it, sig, reviews=None):
    """Vendedor con opiniones y buena nota: fuera el producto genérico sin historia."""
    if it["rating"] is not None and it["rating"] < float(sig.get("min_rating", 4.0)):
        return False
    return (it["reviews"] or 0) >= int(reviews if reviews is not None else sig.get("min_reviews", 50))


def sections(items, acfg, n=20):
    """✨ Descubrir: bajadas de verdad y tendencias (lo de Chollometro lo añade quien llama)."""
    sig = acfg.get("signals") or {}
    baj = [x for x in items if {"error", "bajada"} & set(x["signals"]) and solid(x, sig)]
    sube = [x for x in items if "sube" in x["signals"] and solid(x, sig, 20)]
    sube.sort(key=lambda x: (x.get("rank_move") != "entra", -(x["rank_move"] if isinstance(x.get("rank_move"), int) else 99)))
    return {"bajadas": baj[:n], "tendencias": sube[:n]}


# ---------------------------------------------------------------- avisos
def hot(it, sig):
    """¿Merece aviso? Solo errores de precio claros, y nunca de vendedores sin opiniones."""
    return "error" in it["signals"] and solid(it, sig)


def to_notify(items, acfg, need_check=True):
    """Lo que hay que avisar. Con need_check, solo lo ya buscado en Chollometro (y sin chollo activo)."""
    nc = acfg.get("notify") or {}
    if not nc.get("enabled", True):
        return []
    sig = acfg.get("signals") or {}
    again = float(nc.get("again_drop", 0.1))
    out = []
    for it in items:
        if not hot(it, sig) or it["es_status"] == "activo" or not it["price"]:
            continue
        if need_check and it["es_status"] is None:
            continue
        if it["notified_price"] and it["price"] > it["notified_price"] * (1 - again):
            continue
        out.append(it)
    out.sort(key=lambda x: -x["nota"])
    return out[:int(nc.get("max_per_run", 5))]


def message(it):
    s = it["signals"]
    lines = [f"💥 Posible error de precio en amazon.es: {it['title'][:110]}"]
    price = f"{it['price']:.2f} €".replace(".", ",")
    if it.get("discount"):
        lines.append(f"{price} (−{it['discount'] * 100:.0f} % sobre {it['basis_price']:.2f} € {it['basis_label'] or ''})".replace(".", ",", 1))
    elif it.get("min_before"):
        lines.append(f"{price} · antes lo vi a {it['min_before']:.2f} € como mínimo".replace(".", ","))
    else:
        lines.append(price)
    tags = [SIGNALS[x] for x in s if x in SIGNALS and x != "error"]
    if tags:
        lines.append(" · ".join(tags))
    lines.append({"activo": "⚠️ Ya hay un chollo activo en Chollometro", "pasado": "Chollometro: solo chollos pasados",
                  "sin_chollo": "🥇 Libre en Chollometro"}.get(it["es_status"], "Chollometro: sin comprobar"))
    lines.append(it["url"])
    return "\n".join(lines)


def notify_new(con, items, acfg, send, need_check=True):
    sent = 0
    for it in to_notify(items, acfg, need_check):
        send(message(it))
        con.execute("UPDATE amz_items SET notified_at = ?, notified_price = ? WHERE asin = ?", (now(), it["price"], it["asin"]))
        sent += 1
    return sent


# ---------------------------------------------------------------- Chollometro y respuestas
def check_es(con, polite, base, es_cfg, asin, title, price=None):
    """¿Está ya en Chollometro? Del paso más barato al más seguro:
    1. lo que WebWatch ya ha leído de Chollometro con ese mismo ASIN (sin red);
    2. hasta tres búsquedas, de la más concreta a la más abierta (los títulos de Amazon llevan cifras que dejan
       la búsqueda sin resultados), quitando el relleno que Chollometro devuelve cuando no encuentra nada;
    3. un chollo vivo cuenta si el título se parece, o si es de Amazon y lleva la misma marca y modelo (otro color);
    4. y, de los vivos de Amazon que quedan en duda, se sigue el enlace de unos pocos: mismo ASIN = publicado."""
    from productos import chollometro, pepper, vuelve
    r = con.execute("SELECT es_manual, es_status, price FROM amz_items WHERE asin = ?", (asin,)).fetchone()
    if r and r["es_manual"]:
        return r["es_status"]  # lo marcaste tú: manda sobre la búsqueda automática
    price = price or (r["price"] if r else None)
    days = int(es_cfg.get("active_days", 30))
    local = vuelve.local_active(con, asin, days)
    if local:
        con.execute("UPDATE amz_items SET es_status = 'activo', es_checked_at = ?, es_url = ? WHERE asin = ?",
                    (now(), local if isinstance(local, str) else None, asin))
        return "activo"
    qs = chollometro.queries_for(title)[:int(es_cfg.get("max_queries", 3))]
    if not qs:
        return None
    min_s = float(es_cfg.get("min_score", 0.6))
    if not chollometro.has_brand(title):  # sin marca («Auriculares Bluetooth 5.3…») el parecido engaña: casi exacto
        min_s = max(min_s, float(es_cfg.get("min_score_generic", 0.9)))
    limit = (datetime.now() - timedelta(days=days)).strftime(FMT)
    live = lambda f: not f["expired"] and (f["published_at"] or "") >= limit  # noqa: E731
    found, st, act = {}, "sin_chollo", None
    for q in qs:
        for f in chollometro.relevant(title, chollometro.search_raw(polite, base, q)):
            f["score"] = chollometro.score(title, f["title"])
            found.setdefault(str(f["thread_id"]), f)
        # parecido de título solo vale dentro de la misma tienda (entre tiendas confunde marcas: «pilas Hama» con
        # «pilas Amazon Basics»); de otra tienda cuenta si es la misma marca y modelo
        hits = sorted((f for f in found.values() if live(f) and (
            chollometro.same_model(title, f["title"]) or (vuelve.same_shop(f, asin) and f["score"] >= min_s))),
            key=lambda f: f["published_at"] or "", reverse=True)
        if hits:
            st, act = "activo", hits[0]["url"]
            break
    if st != "activo":
        near = float(es_cfg.get("price_near", 0.15))

        def gap(f):
            return abs(f["price"] - price) / price if price and f.get("price") else 9
        doubt = sorted((f for f in found.values() if live(f) and vuelve.same_shop(f, asin) and (
            gap(f) <= near or f["score"] >= float(es_cfg.get("exact_min_score", 0.3)))), key=gap)
        for f in doubt[:int(es_cfg.get("exact_checks", 3))]:
            rr = polite.get(f"{base.rstrip('/')}/visit/threadmain/{f['thread_id']}", allow_redirects=False)
            if vuelve.key_from_redirect(rr.headers.get("Location"), asin) == asin:
                st, act = "activo", f["url"]
                break
    if st != "activo" and any(f["score"] >= min_s for f in found.values()):
        st = "pasado"
    con.execute("UPDATE amz_items SET es_status = ?, es_checked_at = ?, es_url = ? WHERE asin = ?",
                (st, now(), act if st == "activo" else None, asin))
    return st


def check_top(con, polite, base, es_cfg, items, n, min_nota=30, recheck_days=2, sig=None):
    """Busca en Chollometro los mejores productos aún sin comprobar (o comprobados hace días)."""
    old = (datetime.now() - timedelta(days=recheck_days)).strftime(FMT)
    stats = {"checked": 0}
    sig = sig or {}
    # primero lo que merece aviso (para no avisar de algo ya publicado), luego por nota
    first = [it for it in items if hot(it, sig) and not it["es_checked_at"]]
    for it in first + [it for it in items if it not in first]:
        if stats["checked"] >= n:
            break
        if (it["nota"] < min_nota and it not in first) or (it["es_checked_at"] and it["es_checked_at"] > old):
            continue
        st = check_es(con, polite, base, es_cfg, it["asin"], it["title"], it.get("price"))
        it["es_status"] = st
        stats["checked"] += 1
        stats[st] = stats.get(st, 0) + 1
    return stats


def act(con, asin, action):
    """Descartar / recuperar / vigilar. «vigilar» crea (o reutiliza) el producto; quien llama lo pone a vigilar."""
    it = con.execute("SELECT * FROM amz_items WHERE asin = ?", (asin,)).fetchone()
    if not it:
        raise ValueError("Ese producto ya no está")
    if action == "descartar":
        con.execute("UPDATE amz_items SET status = 'descartado' WHERE asin = ?", (asin,))
        return {"ok": True, "status": "descartado"}
    if action == "publicado":  # ya está en Chollometro aunque la búsqueda no lo encontrara
        con.execute("UPDATE amz_items SET es_status = 'activo', es_manual = 1, es_checked_at = ?, es_url = NULL "
                    "WHERE asin = ?", (now(), asin))
        return {"ok": True, "es_status": "activo"}
    if action == "no_publicado":  # deshacer: se vuelve a buscar en la próxima vuelta
        con.execute("UPDATE amz_items SET es_status = NULL, es_manual = 0, es_checked_at = NULL, es_url = NULL "
                    "WHERE asin = ?", (asin,))
        return {"ok": True, "es_status": None}
    if action == "recuperar":
        con.execute("UPDATE amz_items SET status = 'nuevo' WHERE asin = ?", (asin,))
        return {"ok": True, "status": "nuevo"}
    if action != "vigilar":
        raise ValueError("Acción no válida")
    p = con.execute("SELECT id FROM products WHERE asin = ? ORDER BY id LIMIT 1", (asin,)).fetchone()
    t = now()
    if p:
        pid = p["id"]
    else:
        pid = con.execute("INSERT INTO products (asin, title, image_url, category, status, created_at, updated_at) "
                          "VALUES (?, ?, ?, ?, 'candidato', ?, ?)",
                          (asin, it["title"], it["image_url"], it["category"], t, t)).lastrowid
    con.execute("UPDATE amz_items SET status = 'vigilando', product_id = ? WHERE asin = ?", (pid, asin))
    return {"ok": True, "status": "vigilando", "product_id": pid}

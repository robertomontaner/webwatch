"""Candidatos del radar: listado con sus motivos y respuestas (vigilar, ahora no, nunca).

- «Ahora no» (descartado): desaparece, pero vuelve a candidatos si sale otro chollo del mismo producto.
- «Nunca» (no_vigilar): no vuelve aunque reaparezca.
"""
import json
from urllib.parse import urlparse

from nucleo.base import now
from productos.db import session

ACTIONS = {"vigilar": "vigilando", "descartar": "descartado", "no_vigilar": "no_vigilar", "recuperar": "candidato"}
FEEDBACK = {"vigilar": "vigilar", "descartar": "descartado", "no_vigilar": "no_vigilar"}
FOREIGN = {"mydealz", "hotukdeals"}


def _shop(url):
    """amazon.de, amazon.co.uk, amazon.es… (de dónde viene la oferta)"""
    host = urlparse(url or "").netloc.lower().removeprefix("www.")
    return host or None


LOWEST = ["bestpreis", "tiefstpreis", "bestprice", "best price", "lowest price", "all time low", "all-time low",
          "historic low", "minimo historico", "precio minimo", "precio mas bajo", "nuevo minimo"]


def _age_hours(posted_at):
    from datetime import datetime
    try:
        return round((datetime.now() - datetime.strptime(posted_at[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1)
    except (TypeError, ValueError):
        return None


def _fold(text):
    import unicodedata
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def methods_of(sources, es_status, fast, title="", m=None):
    """Cómo se descubrió (filtro «Método» del panel)."""
    m = m or {}
    names = {s["source"] for s in sources}
    out = []
    if any(s.get("searched") for s in sources):
        out.append("buscado")
    if any(s.get("alerted") for s in sources):
        out.append("alerta")
    if any(s.get("born") for s in sources):
        out.append("despega")
    if names & FOREIGN:
        out.append("fuera")
    if "chollometro" in names or es_status in ("activo", "pasado"):
        out.append("espana")
    if any((s.get("speed") or 0) >= fast for s in sources):
        out.append("rapido")
    if any((s.get("discount") or 0) >= float(m.get("big_discount", 0.4)) for s in sources):
        out.append("descuento")
    words = m.get("lowest_words") or LOWEST
    text = _fold(" ".join([title or ""] + [s.get("titles") or "" for s in sources]))
    if any(_fold(w) in text for w in words):
        out.append("minimo")
    if len(names & {"mydealz", "hotukdeals", "chollometro"}) >= 2:
        out.append("paises")
    return out


def listing(statuses=("candidato",), limit=150, fast=60, meth=None, sources=None):
    """sources: webs activas; los productos vistos solo en webs apagadas (p. ej. mydealz) no salen."""
    marks = ",".join("?" * len(statuses))
    with session() as con:
        prods = con.execute(f"SELECT * FROM products WHERE status IN ({marks}) ORDER BY updated_at DESC LIMIT 500",
                            statuses).fetchall()
        if not prods:
            return []
        ids = [p["id"] for p in prods]
        pm = ",".join("?" * len(ids))
        srows = con.execute(f"""
            SELECT product_id, source, COUNT(*) AS n, MAX(COALESCE(temperature_max, temperature)) AS temp,
                   MAX(speed) AS speed, MIN(price_eur) AS price_eur, MAX(image_url) AS image_url, MAX(via = 'buscador') AS searched,
                   MAX(via LIKE 'alerta%') AS alerted, MAX(via = 'nuevos') AS born,
                   MAX(CASE WHEN next_best_price > 0 AND price_seen > 0 AND price_seen < next_best_price
                            THEN 1 - price_seen / next_best_price END) AS discount,
                   MAX(next_best_price) AS next_best_price, MAX(comment_count) AS comments,
                   GROUP_CONCAT(title, ' | ') AS titles, MAX(seen_at) AS last_seen,
                   MIN(first_seen_at) AS first_seen, MIN(posted_at) AS posted_at,
                   GROUP_CONCAT(DISTINCT shop_url) AS shops,
                   (SELECT url FROM sightings s2 WHERE s2.product_id = s.product_id AND s2.source = s.source
                    ORDER BY COALESCE(temperature_max, temperature) DESC LIMIT 1) AS url,
                   (SELECT price_seen FROM sightings s3 WHERE s3.product_id = s.product_id AND s3.source = s.source
                    AND price_eur IS NOT NULL ORDER BY price_eur LIMIT 1) AS price_seen,
                   (SELECT currency FROM sightings s4 WHERE s4.product_id = s.product_id AND s4.source = s.source
                    AND price_eur IS NOT NULL ORDER BY price_eur LIMIT 1) AS currency
            FROM sightings s WHERE product_id IN ({pm}) GROUP BY product_id, source""", ids).fetchall()
        mrows = con.execute(f"SELECT * FROM es_matches WHERE product_id IN ({pm}) "
                            "ORDER BY score DESC, published_at DESC", ids).fetchall()
    by, es = {}, {}
    for r in srows:
        d = dict(r)
        d["shops"] = sorted({_shop(u) for u in (d.pop("shops") or "").split(",") if _shop(u)})
        by.setdefault(r["product_id"], []).append(d)
    for m in mrows:
        es.setdefault(m["product_id"], []).append(dict(m))
    out = []
    for p in prods:
        srcs = sorted(by.get(p["id"], []), key=lambda x: -(x["temp"] or 0))
        if sources is not None and srcs:
            srcs = [s for s in srcs if s["source"] in sources]
            if not srcs:
                continue
        names = {s["source"] for s in srcs}
        best = min((s for s in srcs if s["price_eur"] is not None), key=lambda s: s["price_eur"], default=None)
        matches = es.get(p["id"], [])
        checked = bool(p["es_checked_at"])
        out.append({
            "id": p["id"], "asin": p["asin"], "title": p["title"], "category": p["category"], "status": p["status"],
            "image_url": p["image_url"] or next((s["image_url"] for s in srcs if s["image_url"]), None)
                         or next((m["image_url"] for m in matches if m["image_url"]), None),
            "target_price": p["target_price"], "target_source": p["target_source"],
            "asin_verified": bool(p["asin_verified"]), "created_at": p["created_at"], "updated_at": p["updated_at"],
            "url_es": f"https://www.amazon.es/dp/{p['asin']}" if p["asin"] else None,
            "sources": srcs, "n_sources": len(names), "max_temp": max([s["temp"] or 0 for s in srcs] or [0]),
            "speed": max([s["speed"] or 0 for s in srcs] or [0]),
            "shops": sorted({sh for s in srcs for sh in s["shops"]}),
            "price_eur": best["price_eur"] if best else None,
            "price_seen": best["price_seen"] if best else None, "currency": best["currency"] if best else None,
            "price_source": best["source"] if best else None,
            "last_seen": max([s["last_seen"] for s in srcs] or [p["updated_at"]]),
            "es_status": p["es_status"] if checked else None, "es_checked_at": p["es_checked_at"],
            "es_matches": matches[:5],
            "methods": methods_of(srcs, p["es_status"] if checked else None, fast, p["title"], meth),
            "discount": max([s["discount"] or 0 for s in srcs] or [0]) or None,
            # Caliente fuera y, buscado en Chollometro, sin chollo activo: aquí vamos por delante (comprobado)
            "ahead_of_es": bool(names & FOREIGN) and checked and p["es_status"] != "activo",
        })
        posted = [s["posted_at"] for s in srcs if s["posted_at"]]
        out[-1]["age_h"] = _age_hours(min(posted)) if posted else None
    for c in out:
        for s in c["sources"]:
            s.pop("titles", None)  # solo para calcular los métodos
    out.sort(key=lambda c: c["last_seen"] or "", reverse=True)
    out.sort(key=lambda c: (-int(c["ahead_of_es"]), -c["n_sources"], -c["max_temp"]))  # estable: empata por reciente
    return out[:limit]


def act(product_id, action):
    """Respuesta a un candidato. «vigilar» crea el listing de amazon.es y lo pone a vigilar."""
    if action not in ACTIONS:
        raise ValueError("Acción no válida")
    t = now()
    with session() as con:
        p = con.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if not p:
            raise ValueError("Ese producto ya no existe")
        if action == "vigilar":
            if not p["asin"]:
                raise ValueError("Este candidato no tiene ASIN de Amazon")
            if not con.execute("SELECT 1 FROM listings WHERE product_id = ?", (product_id,)).fetchone():
                opts = {"notify_min": True, "notify_stock": True}
                con.execute("INSERT INTO listings (product_id, key, shop, url, extraction_method, active, options_json, "
                            "created_at) VALUES (?, ?, 'amazon_es', ?, 'auto', 1, ?, ?)",
                            (product_id, f"p{product_id}", f"https://www.amazon.es/dp/{p['asin']}", json.dumps(opts), t))
        con.execute("UPDATE products SET status = ?, updated_at = ? WHERE id = ?", (ACTIONS[action], t, product_id))
        if action in FEEDBACK:
            con.execute("INSERT INTO feedback (product_id, action, created_at) VALUES (?, ?, ?)",
                        (product_id, FEEDBACK[action], t))
    return {"ok": True, "status": ACTIONS[action]}


def health():
    with session() as con:
        h = [dict(r) for r in con.execute("SELECT * FROM source_health ORDER BY source")]
        j = [dict(r) for r in con.execute("SELECT * FROM jobs ORDER BY name")]
    return {"sources": h, "jobs": j}

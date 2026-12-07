"""Candidatos del radar: listado con sus motivos y respuestas (vigilar ya, descartar, no vigilar)."""
import json

from nucleo.base import now
from productos.db import session

ACTIONS = {"vigilar": "vigilando", "descartar": "descartado", "no_vigilar": "no_vigilar", "recuperar": "candidato"}
FEEDBACK = {"vigilar": "vigilar", "descartar": "descartado", "no_vigilar": "no_vigilar"}


def listing(statuses=("candidato",), limit=150):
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
                   MIN(price_eur) AS price_eur, MAX(seen_at) AS last_seen, MIN(first_seen_at) AS first_seen,
                   (SELECT url FROM sightings s2 WHERE s2.product_id = s.product_id AND s2.source = s.source
                    ORDER BY COALESCE(temperature_max, temperature) DESC LIMIT 1) AS url,
                   (SELECT price_seen || ' ' || COALESCE(currency, '') FROM sightings s3
                    WHERE s3.product_id = s.product_id AND s3.source = s.source
                    ORDER BY price_eur LIMIT 1) AS price_orig
            FROM sightings s WHERE product_id IN ({pm}) GROUP BY product_id, source""", ids).fetchall()
    by = {}
    for r in srows:
        by.setdefault(r["product_id"], []).append(dict(r))
    out = []
    for p in prods:
        srcs = sorted(by.get(p["id"], []), key=lambda x: -(x["temp"] or 0))
        names = {s["source"] for s in srcs}
        out.append({
            "id": p["id"], "asin": p["asin"], "title": p["title"], "category": p["category"], "status": p["status"],
            "target_price": p["target_price"], "target_source": p["target_source"],
            "asin_verified": bool(p["asin_verified"]), "created_at": p["created_at"], "updated_at": p["updated_at"],
            "url_es": f"https://www.amazon.es/dp/{p['asin']}" if p["asin"] else None,
            "sources": srcs, "n_sources": len(names), "max_temp": max([s["temp"] or 0 for s in srcs] or [0]),
            "last_seen": max([s["last_seen"] for s in srcs] or [p["updated_at"]]),
            # Caliente fuera y aún sin chollo en Chollometro: llegar antes que nadie
            "ahead_of_es": bool(names & {"mydealz", "hotukdeals"}) and "chollometro" not in names,
        })
    out.sort(key=lambda c: c["last_seen"] or "", reverse=True)
    out.sort(key=lambda c: (-c["n_sources"], -int(c["ahead_of_es"]), -c["max_temp"]))  # estable: empata por reciente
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

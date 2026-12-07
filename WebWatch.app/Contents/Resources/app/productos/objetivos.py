"""Precio objetivo de cada producto a partir de chollos pasados (tarea chollometro_history).

- Con chollos de Chollometro que llegaron a la temperatura mínima (vistos en su feed o encontrados al buscar
  el producto en Chollometro): el precio más bajo de esos chollos.
- Si no hay historial español, el de mydealz/hotukdeals pasado a euros, marcado como referencia orientativa.
- Nunca se toca un objetivo que pusiste tú (target_source = 'manual').
"""
from nucleo.base import now

FOREIGN = ("mydealz", "hotukdeals")


def update(con, radar_cfg):
    tc = radar_cfg.get("targets", {})
    min_es = float(tc.get("chollometro_min_temperature")
                   or radar_cfg.get("pepper", {}).get("sites", {}).get("chollometro", {}).get("min_temperature") or 0)
    min_score = float(radar_cfg.get("es_check", {}).get("target_min_score", 0.8))
    rows = con.execute("SELECT id, target_price, target_source FROM products "
                       "WHERE COALESCE(target_source, '') != 'manual' AND status != 'no_vigilar'").fetchall()
    changed = 0
    for p in rows:
        es = con.execute("SELECT MIN(price_eur) FROM sightings WHERE product_id = ? AND source = 'chollometro' "
                         "AND price_eur IS NOT NULL AND COALESCE(temperature_max, temperature, 0) >= ?",
                         (p["id"], min_es)).fetchone()[0]
        # Historial de la búsqueda en Chollometro: solo chollos de Amazon muy parecidos (mismo producto)
        hist = con.execute("SELECT MIN(price) FROM es_matches WHERE product_id = ? AND price > 0 AND score >= ? "
                           "AND LOWER(COALESCE(merchant, '')) LIKE '%amazon%' AND COALESCE(temperature, 0) >= ?",
                           (p["id"], min_score, min_es)).fetchone()[0]
        es = min([x for x in (es, hist) if x is not None], default=None)
        new, src = (es, "chollometro") if es is not None else (None, None)
        if new is None and tc.get("foreign_fallback", True):
            r = con.execute("SELECT source, price_eur FROM sightings WHERE product_id = ? AND source IN (?, ?) "
                            "AND price_eur IS NOT NULL ORDER BY price_eur LIMIT 1", (p["id"], *FOREIGN)).fetchone()
            if r:
                new, src = r["price_eur"], r["source"]
        if new is not None and (new != p["target_price"] or src != p["target_source"]):
            con.execute("UPDATE products SET target_price = ?, target_source = ?, updated_at = ? WHERE id = ?",
                        (new, src, now(), p["id"]))
            changed += 1
    return changed

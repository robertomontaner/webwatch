"""Modo «para publicar»: lo que está caliente fuera y aún no tiene chollo activo en Chollometro.

Carriles de cada candidato:
  publicar     caliente en mydealz/hotukdeals, buscado en Chollometro y sin chollo activo: puedes ser el primero.
  comprobando  caliente fuera pero aún sin buscar en Chollometro (se busca en la misma vuelta del radar).
  esperar      ya está publicado en España (chollo activo en Chollometro, o salió en su feed): para la próxima bajada.

Cada candidato nuevo de fuera se busca en Chollometro en cuanto aparece y, si queda en «publicar» y está caliente,
se avisa una vez (escritorio y Telegram) con los enlaces.
"""
from datetime import datetime

from nucleo.base import now

from . import chollometro

FOREIGN = {"mydealz", "hotukdeals"}
FMT = "%Y-%m-%d %H:%M:%S"


def lane_of(names, checked, es_status):
    if es_status == "activo" or not (set(names) & FOREIGN):
        return "esperar"
    return "publicar" if checked else "comprobando"


def age_hours(posted_at, at=None):
    try:
        return max(0.0, ((at or datetime.now()) - datetime.strptime(posted_at, FMT)).total_seconds() / 3600)
    except (TypeError, ValueError):
        return None


def priority(speed, age_h):
    """Lo que sube deprisa y es reciente, primero (más de un día de antigüedad pesa mucho)."""
    return round((speed or 0) / (1 + (age_h if age_h is not None else 24) / 6), 1)


def check_new(con, polite, base, es_cfg, limit=10):
    """Busca en Chollometro, ya, los candidatos de fuera que aún no se han buscado (los más nuevos primero)."""
    rows = con.execute(
        "SELECT p.id, p.title FROM products p WHERE p.status = 'candidato' AND p.es_checked_at IS NULL "
        "AND EXISTS (SELECT 1 FROM sightings s WHERE s.product_id = p.id AND s.source IN ('mydealz', 'hotukdeals')) "
        "ORDER BY p.created_at DESC LIMIT ?", (int(limit),)).fetchall()
    out = {"checked": 0, "activo": 0, "pasado": 0, "sin_chollo": 0}
    for p in rows:
        st = chollometro.check_product(con, polite, base, p, es_cfg)
        out["checked"] += 1
        if st:
            out[st] += 1
    return out


def hot_enough(c, min_temp, min_speed):
    for s in c["sources"]:
        if s["source"] in FOREIGN and ((s["temp"] or 0) >= float(min_temp.get(s["source"]) or 300)
                                       or (s["speed"] or 0) >= min_speed):
            return True
    return "despega" in c["methods"]


def to_notify(cands, cfg):
    """Candidatos a avisar: en «publicar», calientes, recientes y sin avisar todavía."""
    pc = cfg.get("publish") or {}
    sites = (cfg.get("pepper") or {}).get("sites") or {}
    min_temp = {k: (v or {}).get("min_temperature") for k, v in sites.items()}
    max_age = float(pc.get("max_age_hours", 6))
    out = []
    for c in cands:
        if c["lane"] != "publicar" or c.get("notified_at"):
            continue
        if c["age_h"] is None or c["age_h"] > max_age:
            continue  # ya no es «el primero»: no avisa (lo ves en la pestaña)
        if hot_enough(c, min_temp, float(pc.get("min_speed", 300))):
            out.append(c)
    out.sort(key=lambda c: -c["priority"])
    return out[:int(pc.get("max_per_run", 5))]


def message(c):
    src = max(c["sources"], key=lambda s: s["temp"] or 0)
    name = {"mydealz": "mydealz 🇩🇪", "hotukdeals": "hotukdeals 🇬🇧"}.get(src["source"], src["source"])
    speed = f" (+{round(src['speed'])}°/h)" if src.get("speed") else ""
    price = f" · {c['price_eur']:.2f} €".replace(".", ",") if c.get("price_eur") else ""
    es = "sin chollos en Chollometro" if c["es_status"] == "sin_chollo" else "solo chollos pasados en Chollometro"
    lines = [f"🥇 Para publicar: {c['title'][:110]}",
             f"{round(src['temp'] or 0)}° en {name}{speed}{price} · {es}"]
    shops = [x for x in c["shops"] if x != "amazon.es"]
    if c.get("asin"):
        for sh in shops[:1]:
            lines.append(f"Oferta: https://www.{sh}/dp/{c['asin']}")
        lines.append(f"amazon.es: https://www.amazon.es/dp/{c['asin']}")
    if src.get("url"):
        lines.append(f"Chollo: {src['url']}")
    return "\n".join(lines)


def notify_new(con, cands, cfg, send):
    """Avisa de los nuevos «para publicar». send(texto). Devuelve cuántos."""
    n = 0
    for c in to_notify(cands, cfg):
        send(message(c))
        con.execute("UPDATE products SET notified_at = ? WHERE id = ?", (now(), c["id"]))
        n += 1
    return n

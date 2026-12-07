"""Paso de los vigilantes de precio de config.json al módulo Productos, y vuelta atrás.

- Antes de tocar nada copia config.json, state.json e historial a backups/antes-de-productos-<fecha>/.
- Cada vigilante de precio pasa a un producto + un listing con la misma id (se conservan su estado y su
  historial) y se importan sus precios guardados.
- El vigilante original no se borra: se mueve a config["migrated"] con «migrated_to». revert() lo devuelve
  a config["watches"] con los cambios que hayas hecho después (nombre, objetivo, reglas) y quita sus listings.
"""
import fcntl
import json
import shutil
from datetime import datetime

from nucleo.base import CONFIG_PATH, DATA, HISTORY_PATH, STATE_PATH, load_json, now, save_json
from nucleo.config import load_config, save_config
from productos import catalogo
from productos.db import db_path, session

LOCK = DATA / ".productos-migracion.lock"


def backup(tag="antes-de-productos"):
    dest = DATA / "backups" / f"{tag}-{datetime.now():%Y%m%d-%H%M%S}"
    dest.mkdir(parents=True, exist_ok=True)
    for f in (CONFIG_PATH, STATE_PATH, HISTORY_PATH, db_path()):
        if f.exists():
            shutil.copy2(f, dest / f.name)
    return dest


def pending(cfg=None):
    cfg = cfg or load_config()
    return [w for w in cfg["watches"] if w.get("type") in ("product", "price")]


def _import_prices(key, st):
    data = st.get("data") or {}
    rows = [(t, p) for t, p in (st.get("prices") or []) if p is not None]
    with session() as con:
        lid = con.execute("SELECT id FROM listings WHERE key = ?", (key,)).fetchone()["id"]
        if con.execute("SELECT 1 FROM prices WHERE listing_id = ?", (lid,)).fetchone():
            return 0  # ya importados (migración repetida)
        con.executemany("INSERT INTO prices (listing_id, price, currency, in_stock, captured_at) VALUES (?, ?, ?, NULL, ?)",
                        [(lid, p, data.get("currency"), t) for t, p in rows])
    return len(rows)


def migrate():
    """Migra los vigilantes de precio pendientes. Devuelve la lista de lo migrado (vacía si no había nada)."""
    with open(LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # tick de launchd y app pueden arrancar a la vez
        cfg = load_config()
        todo = pending(cfg)
        if cfg.pop("productos_revertido", None):  # migración pedida a mano después de deshacerla
            save_config(cfg)
        if not todo:
            return []
        dest = backup()
        state = load_json(STATE_PATH, {})
        done = []
        for w in todo:
            w = dict(w, type="product")
            if not catalogo.get(w["id"]):
                catalogo.save_watch(w, legacy_id=w["id"])
            n = _import_prices(w["id"], state.get(w["id"], {}))
            done.append({"id": w["id"], "name": w["name"], "prices": n})
        ids = {d["id"] for d in done}
        cfg["migrated"] = cfg.get("migrated", []) + [
            dict(w, migrated_to=f"productos:{w['id']}", migrated_at=now()) for w in cfg["watches"] if w["id"] in ids]
        cfg["watches"] = [w for w in cfg["watches"] if w["id"] not in ids]
        save_config(cfg)
        print(f"Productos: migrados {len(done)} vigilantes de precio (copia en {dest})", flush=True)
        return done


def revert():
    """Deshace la migración: los vigilantes vuelven a config.json tal como están ahora en Productos."""
    with open(LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cfg = load_config()
        moved = cfg.get("migrated", [])
        if not moved:
            return []
        dest = backup("antes-de-deshacer-productos")
        state = load_json(STATE_PATH, {})
        back = []
        for orig in moved:
            w = {k: v for k, v in orig.items() if k not in ("migrated_to", "migrated_at")}
            cur = catalogo.get(w["id"])
            if cur:
                # los precios leídos desde la migración vuelven al historial de state.json
                prices = catalogo.prices_of([w["id"]], limit=500).get(w["id"]) or []
                if prices:
                    state.setdefault(w["id"], {})["prices"] = prices
                w.update({k: cur.get(k) for k in ("name", "url", "selector", "below", "render", "interval",
                                                  "screenshot", "drop_percent", "any_change", "notify_min",
                                                  "notify_stock") if k in cur})
                w["enabled"] = cur["enabled"]
                catalogo.delete(w["id"])
            if all(x["id"] != w["id"] for x in cfg["watches"]):
                cfg["watches"].append(w)
            back.append(w["id"])
        cfg["migrated"] = []
        cfg["productos_revertido"] = True  # que ensure() no vuelva a migrar sola
        save_config(cfg)
        save_json(STATE_PATH, state)
        print(f"Productos: devueltos {len(back)} vigilantes a Páginas (copia en {dest})", flush=True)
        return back


def ensure():
    """Se llama al arrancar la revisión y el panel: migra si queda algo pendiente. Nunca rompe la app."""
    try:
        cfg = load_config()
        if pending(cfg) and not cfg.get("productos_revertido"):
            return migrate()
    except Exception as e:  # noqa: BLE001
        print("Productos: no pude migrar los vigilantes de precio:", json.dumps(str(e))[:200], flush=True)
    return []

"""Tareas programadas del radar. Las lanza el tick de launchd (cada 10 min) con cmd_tick: cada tarea tiene su
frecuencia (con variación al azar) y se guarda cuándo toca la siguiente en la tabla jobs.

Si una fuente bloquea (403/429/503 repetidos o un reto anti-bot) se pausa sola hasta el día siguiente y se
avisa una vez. Nunca se intenta saltar el bloqueo.
"""
import fcntl
import random
import time
from datetime import datetime, timedelta

from nucleo.base import DATA, now
from nucleo.fetch import Blocked, Polite
from productos import ajustes, buscar, chollometro, fx, objetivos, pepper
from productos.db import autocommit, session

LOCK = DATA / ".radar.lock"
FMT = "%Y-%m-%d %H:%M:%S"


def _jobs(cfg):
    """[(nombre, cada_segundos, fuente, función)]"""
    pep = cfg.get("pepper", {})
    if not pep.get("enabled", True):
        return []
    out = []
    for site, sc in (pep.get("sites") or {}).items():
        if sc and sc.get("feeds"):
            out.append((f"pepper:{site}", float(sc.get("every_minutes", 30)) * 60, site, "read"))
    ec = cfg.get("es_check") or {}
    if ec.get("max_per_run", 10) and (pep.get("sites") or {}).get("chollometro"):
        out.append(("chollometro_check", float(ec.get("every_minutes", 60)) * 60, "chollometro", "es_check"))
    rc = pep.get("refresh") or {}
    if rc.get("max_per_run", 20):
        out.append(("pepper_refresh", float(rc.get("every_hours", 6)) * 3600, None, "refresh"))
    return out


def _next(every):
    return (datetime.now() + timedelta(seconds=every * random.uniform(0.85, 1.15))).strftime(FMT)


def _paused(con, source):
    r = con.execute("SELECT paused_until FROM source_health WHERE source = ?", (source,)).fetchone()
    return bool(r and r["paused_until"] and r["paused_until"] > now())


def _health(con, source, ok, items=None, error=None, pause=False):
    t = now()
    until = None
    if pause:
        tomorrow = (datetime.now() + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
        until = max(tomorrow, datetime.now() + timedelta(hours=12)).strftime(FMT)
    con.execute("""INSERT INTO source_health (source, last_run_at, items_found, ok, error_message, fails, paused_until)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source) DO UPDATE SET last_run_at = excluded.last_run_at,
                     items_found = COALESCE(excluded.items_found, items_found), ok = excluded.ok,
                     error_message = excluded.error_message,
                     fails = CASE WHEN excluded.ok = 1 THEN 0 ELSE fails + 1 END,
                     paused_until = excluded.paused_until""",
                (source, t, items, int(ok), error, 0 if ok else 1, until))
    return until


def _notify_pause(source, msg, until):
    try:
        import webwatch as ww
        cfg = ww.load_config()
        text = f"⚠️ Radar · {source} en pausa hasta {until[:16]}: {msg}. No insisto para no empeorar el bloqueo."
        if cfg.get("notify_desktop", True):
            ww.notify_desktop("WebWatch · Fuente en pausa", text)
        ww.notify_telegram(cfg, text)
    except Exception as e:  # noqa: BLE001
        print("Radar: no pude avisar de la pausa:", e, flush=True)


def has_due():
    """¿Le toca a alguna tarea? (sin red: solo mira la tabla jobs)"""
    jobs = _jobs(ajustes.load())
    with session() as con:
        nxt = {r["name"]: r["next_run_at"] for r in con.execute("SELECT name, next_run_at FROM jobs")}
    t = now()
    return any(not nxt.get(name) or nxt[name] <= t for name, *_ in jobs)


def run_due(force=None, log=print):
    """Ejecuta las tareas a las que les toca (o las de `force`: lista de nombres). Devuelve un resumen."""
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return {"busy": True}
    summary = {}
    try:
        cfg = ajustes.load()
        jobs = _jobs(cfg)
        with session() as con:
            last = {r["name"]: r for r in con.execute("SELECT * FROM jobs")}
        t = now()
        due = [j for j in jobs if (force and j[0] in force) or
               (not force and (j[0] not in last or not last[j[0]]["next_run_at"] or last[j[0]]["next_run_at"] <= t))]
        if not due:
            return summary
        pep = cfg.get("pepper", {})
        polite = Polite(pause=tuple(pep.get("pause_seconds", (2, 5))))
        table = fx.rates(cfg.get("fx_fallback"))
        budget = [int(pep.get("max_resolves_per_run", 15))]
        read_any = False
        for name, every, source, kind in due:
            started = time.time()
            ok, err = True, None
            try:
                with autocommit() as con:
                    if kind == "read":
                        if _paused(con, source):
                            summary[name] = "en pausa"
                            continue
                        st = pepper.read_site(con, polite, source, pep["sites"][source], cfg, table, budget)
                        _health(con, source, True, items=st["items"])
                        read_any = True
                        summary[name] = st
                    elif kind == "es_check":
                        if _paused(con, source):
                            summary[name] = "en pausa"
                            continue
                        summary[name] = chollometro.check_due(con, polite, pep["sites"]["chollometro"]["base"],
                                                              cfg.get("es_check") or {})
                        read_any = True  # puede cambiar los precios objetivo
                    elif kind == "refresh":
                        sites = [s for s in (pep.get("sites") or {}) if not _paused(con, s)]
                        summary[name] = {"refreshed": pepper.refresh_temperatures(con, polite, cfg, sites)} if sites else {}
            except Blocked as e:
                ok, err = False, str(e)
                if source:
                    with session() as con:
                        until = _health(con, source, False, error=err, pause=True)
                    _notify_pause(source, err, until)
                summary[name] = f"bloqueo: {err}"
            except Exception as e:  # noqa: BLE001
                ok, err = False, f"{type(e).__name__}: {e}"[:300]
                if source:
                    with session() as con:
                        _health(con, source, False, error=err)
                summary[name] = f"error: {err}"
            with session() as con:
                con.execute("INSERT INTO jobs (name, last_run_at, next_run_at, last_ok, last_error) VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at, "
                            "next_run_at = excluded.next_run_at, last_ok = excluded.last_ok, last_error = excluded.last_error",
                            (name, now(), _next(every), int(ok), err))
            log(f"[{now()}] Radar · {name}: {summary.get(name)} ({time.time() - started:.0f} s)", flush=True)
        if read_any:  # chollometro_history: después de cada lectura de Pepper
            with session() as con:
                summary["chollometro_history"] = {"targets_changed": objetivos.update(con, cfg)}
        return summary
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


# ---------------------------------------------------------------- buscador a demanda
def _search_client(cfg):
    pep = cfg.get("pepper", {})
    lo, hi = pep.get("pause_seconds", (2, 5))
    return Polite(pause=(min(lo, 1), min(hi, 2)))  # pocas peticiones y las pide el usuario: pausa corta


def search(query, overrides=None, log=print):
    """Busca en todas las webs (las que no estén en pausa por bloqueo). No guarda nada."""
    query = (query or "").strip()
    if len(query) < 2:
        raise ValueError("Escribe qué quieres buscar")
    cfg = ajustes.load()
    sites = dict((cfg.get("pepper") or {}).get("sites") or {})
    with autocommit() as con:
        paused = [s for s in sites if _paused(con, s)]
    for s in paused:
        sites.pop(s)
    cfg["pepper"] = dict(cfg.get("pepper") or {}, sites=sites)
    auto = buscar.queries(query, cfg)
    out = buscar.search(_search_client(cfg), cfg, query, overrides, fx.rates(cfg.get("fx_fallback")), log, auto)
    for s in paused:
        out[s] = {"query": "", "error": "en pausa hasta mañana (la web bloqueó)"}
    for s, (txt, how) in auto.items():
        if s in out:
            out[s]["auto"], out[s]["how"] = txt, how
    return {"query": query, "sites": out, "translate_help": buscar.traduccion.HELP}


def add_from_search(site, item):
    cfg = ajustes.load()
    with autocommit() as con:
        if _paused(con, site):
            raise ValueError(f"{site} está en pausa hasta mañana")
        try:
            pid, msg = buscar.add(con, _search_client(cfg), cfg, site, item, fx.rates(cfg.get("fx_fallback")))
        except Blocked as e:
            _health(con, site, False, error=str(e), pause=True)
            raise ValueError(f"{site} ha bloqueado: se pausa hasta mañana") from e
        if pid:
            objetivos.update(con, cfg)
    return {"ok": bool(pid), "id": pid, "message": msg}

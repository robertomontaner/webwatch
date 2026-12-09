"""Tareas programadas del radar. Las lanza el tick de launchd (cada 10 min) con cmd_tick: cada tarea tiene su
frecuencia (con variación al azar) y se guarda cuándo toca la siguiente en la tabla jobs.

Dos funciones:
- ✨ Descubrir (la app busca sola): ofertas y Más vendidos de amazon.es, y lo que arrasa en Chollometro.
- 🎯 Monitorizar: tus intereses (lo que buscas), buscados en amazon.es y Chollometro.

Si una fuente bloquea (403/429/503 repetidos o un reto anti-bot) se pausa sola hasta el día siguiente y se
avisa una vez. Nunca se intenta saltar el bloqueo.
"""
import fcntl
import random
import time
from datetime import datetime, timedelta

from nucleo.base import DATA, now
from nucleo.fetch import Blocked, Polite
from productos import ajustes, amazon_es, candidatos, fx, intereses, objetivos, pepper, tiendas, vuelve
from productos.db import autocommit, session

LOCK = DATA / ".radar.lock"
FMT = "%Y-%m-%d %H:%M:%S"


def _jobs(cfg):
    """[(nombre, cada_segundos, fuente, función)]"""
    out = []
    ac = cfg.get("amazon") or {}
    if ac.get("enabled", True):
        out.append(("amazon:ofertas", float(ac.get("ofertas_every_minutes", 60)) * 60, "amazon_es", "amazon"))
        out.append(("amazon:listas", float(ac.get("listas_every_hours", 3)) * 3600, "amazon_es", "amazon"))
    mc = cfg.get("monitor") or {}
    if mc.get("enabled", True):
        out.append(("intereses", float(mc.get("check_minutes", 30)) * 60, "amazon_es", "monitor"))
    cb = cfg.get("comeback") or {}
    if cb.get("enabled", True):
        out.append(("vuelve", float(cb.get("check_minutes", 30)) * 60, "amazon_es", "comeback"))
    pep = cfg.get("pepper", {})
    if not pep.get("enabled", True):
        return out
    for site, sc in (pep.get("sites") or {}).items():
        if sc and sc.get("feeds"):
            out.append((f"pepper:{site}", float(sc.get("every_minutes", 30)) * 60, site, "read"))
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


def _notify(title, text, telegram=True):
    """Escritorio siempre (si está activo); Telegram solo si radar.yaml lo permite."""
    try:
        import webwatch as ww
        cfg = ww.load_config()
        if cfg.get("notify_desktop", True):
            ww.notify_desktop(title, "\n".join(text.split("\n")[:2]))
        if telegram and ajustes.load().get("notify_telegram", True):
            ww.notify_telegram(cfg, text)
    except Exception as e:  # noqa: BLE001
        print("Radar: no pude avisar:", e, flush=True)


def _notify_pause(source, msg, until):
    _notify("WebWatch · Fuente en pausa",
            f"⚠️ Radar · {source} en pausa hasta {until[:16]}: {msg}. No insisto para no empeorar el bloqueo.",
            telegram=False)


def _send_discover(text):
    _notify("WebWatch · 💥 Error de precio", text)


def _send_comeback(text):
    _notify("WebWatch · 🔁 Vuelve el chollo", text)


def _send_interest(text):
    _notify("WebWatch · 🎯 Tus intereses", text)


def _block(source, e):
    with session() as con:
        until = _health(con, source, False, error=str(e), pause=True)
    _notify_pause(source, str(e), until)


def _discover_step(cfg, polite, log):
    """Tras leer amazon.es: busca en Chollometro las bajadas aún sin comprobar y avisa de los errores de precio."""
    out = {}
    ac = cfg.get("amazon") or {}
    base = (((cfg.get("pepper") or {}).get("sites") or {}).get("chollometro") or {}).get("base")
    try:
        with autocommit() as con:
            items = amazon_es.listing(con, ac)
            sec = amazon_es.sections(items, ac)
            can_check = bool(base) and not _paused(con, "chollometro")
            if can_check:
                ec = cfg.get("es_check") or {}
                out["discover_check"] = amazon_es.check_top(con, polite, base, ec, sec["bajadas"],
                                                            int(ac.get("es_check_per_run", 6)), min_nota=0,
                                                            recheck_days=float(ac.get("es_recheck_hours", 6)) / 24,
                                                            sig=ac.get("signals") or {})
            out["discover_notified"] = amazon_es.notify_new(con, items, ac, _send_discover, need_check=can_check)
    except Blocked as e:
        _block("chollometro", e)
        out["discover_check"] = f"bloqueo: {e}"
    except Exception as e:  # noqa: BLE001
        out["discover"] = f"error: {type(e).__name__}: {e}"[:300]
    log(f"[{now()}] Radar · descubrir: {out}", flush=True)
    return out


def _browser():
    from nucleo.base import has_playwright
    from nucleo.fetch import Fetcher
    if not has_playwright():
        raise RuntimeError("falta el navegador del bot (Playwright)")
    return Fetcher({})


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
    fetcher = None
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
        read_any = amazon_read = monitored = comeback = False
        monitor_ran = False
        for name, every, source, kind in due:
            started = time.time()
            ok, err = True, None
            try:
                with autocommit() as con:
                    if source and kind not in ("monitor", "comeback") and _paused(con, source):
                        summary[name] = "en pausa"
                        continue
                    if kind == "read":
                        st = pepper.read_site(con, polite, source, pep["sites"][source], cfg, table, budget)
                        _health(con, source, True, items=st["items"])
                        read_any = True
                        summary[name] = st
                    elif kind == "amazon":
                        fetcher = fetcher or _browser()
                        st = amazon_es.read(fetcher, con, cfg.get("amazon") or {}, name.split(":", 1)[1], log)
                        _health(con, source, True, items=sum(st.values()))
                        amazon_read = True
                        summary[name] = st
                    elif kind == "monitor":
                        summary[name] = _monitor(con, cfg, polite, lambda: fetcher or _browser(), log)
                        fetcher = summary[name].pop("_fetcher", fetcher)
                        monitored = monitored or bool(summary[name].get("searched"))
                        monitor_ran = True
                    elif kind == "comeback":
                        summary[name], fetcher = _comeback(con, cfg, polite, fetcher)
                        comeback = True
                    elif kind == "refresh":
                        sites = [s for s in (pep.get("sites") or {}) if not _paused(con, s)]
                        summary[name] = {"refreshed": pepper.refresh_temperatures(con, polite, cfg, sites)} if sites else {}
            except Blocked as e:
                ok, err = False, str(e)
                if source:
                    _block(source, e)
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
        if fetcher is not None:
            fetcher.close()
            fetcher = None
        if amazon_read:
            summary.update(_discover_step(cfg, polite, log))
        if comeback:
            summary.update(_comeback_step(cfg, polite, log))
        if monitor_ran:
            summary.update(_monitor_step(cfg, polite, log))
        if read_any:
            with session() as con:
                summary["chollometro_history"] = {"targets_changed": objetivos.update(con, cfg)}
        return summary
    finally:
        if fetcher is not None:
            fetcher.close()
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _chollometro_base(cfg):
    return (((cfg.get("pepper") or {}).get("sites") or {}).get("chollometro") or {}).get("base") \
        or "https://www.chollometro.com"


def _comeback(con, cfg, polite, fetcher):
    """🔁 Vuelve el chollo: cosecha chollos pasados de Chollometro y mira el precio de sus productos en amazon.es."""
    st = {}
    if _paused(con, "chollometro"):
        st["harvest"] = "Chollometro en pausa"
    else:
        try:
            st.update(vuelve.harvest(con, polite, _chollometro_base(cfg), cfg))
        except Blocked as e:
            _block("chollometro", e)
            st["harvest"] = f"bloqueo: {e}"
    if _paused(con, "amazon_es"):
        st["prices"] = "amazon.es en pausa"
    elif vuelve.due_asins(con, cfg, 1):
        fetcher = fetcher or _browser()
        lo, hi = (cfg.get("amazon") or {}).get("pause_seconds", (5, 10))
        st.update(vuelve.check_prices(con, fetcher, cfg, lambda: time.sleep(random.uniform(lo, hi))))
    if vuelve.shops(cfg):
        st.update(vuelve.check_shop_prices(con, polite, cfg))
    return st, fetcher


def _comeback_step(cfg, polite, log):
    """Lo que vuelve a precio de chollo se busca en Chollometro (por si ya lo publicó alguien) y se avisa de lo libre."""
    out = {}
    cc, ec = cfg.get("comeback") or {}, cfg.get("es_check") or {}
    try:
        with autocommit() as con:
            items = vuelve.listing(con, cfg)
            if not _paused(con, "chollometro"):
                old = (datetime.now() - timedelta(hours=float(cc.get("es_recheck_hours", 6)))).strftime(FMT)
                n = 0
                for it in items:
                    if n >= int(cc.get("es_checks_per_run", 8)):
                        break
                    if it["es_manual"] or (it["es_checked_at"] and it["es_checked_at"] > old):
                        continue
                    it["es_status"] = amazon_es.check_es(con, polite, _chollometro_base(cfg), ec, it["asin"],
                                                         it["title"], it["price"])
                    n += 1
                out["vuelve_comprobados"] = n
            out["vuelve_publicables"] = sum(1 for it in items if it["es_status"] in ("sin_chollo", "pasado"))
            out["vuelve_avisos"] = vuelve.notify_new(con, items, cfg, _send_comeback)
    except Blocked as e:
        _block("chollometro", e)
        out["vuelve"] = f"bloqueo: {e}"
    except Exception as e:  # noqa: BLE001
        out["vuelve"] = f"error: {type(e).__name__}: {e}"[:300]
    log(f"[{now()}] Radar · vuelve el chollo: {out}", flush=True)
    return out


def _monitor_step(cfg, polite, log=print):
    """Tras buscar: comprueba en Chollometro lo encontrado (unos pocos por vuelta, lo importante primero) y avisa
    por Telegram solo de lo muy interesante."""
    mc = cfg.get("monitor") or {}
    base = _chollometro_base(cfg)
    out = {"intereses_comprobados": 0}
    with autocommit() as con:
        if base and not _paused(con, "chollometro"):
            for h in intereses.to_check(con, mc, int(mc.get("es_checks_per_run", 10))):
                try:
                    amazon_es.check_es(con, polite, base, cfg.get("es_check") or {}, h["asin"], h["title"], h["price"])
                    out["intereses_comprobados"] += 1
                except Blocked as e:
                    _block("chollometro", e)
                    break
                except Exception as e:  # noqa: BLE001
                    log(f"[{now()}] Radar · comprobar «{h['title'][:40]}»: {type(e).__name__}: {e}", flush=True)
        out["intereses_avisos"] = intereses.notify_new(con, _send_interest, int(mc.get("max_alerts_per_run", 3)), mc)
    return out


def _monitor(con, cfg, polite, get_fetcher, log):
    """Busca los intereses a los que les toca (pocos por vuelta)."""
    mc = cfg.get("monitor") or {}
    if _paused(con, "amazon_es"):
        return {"searched": 0, "skipped": "amazon.es en pausa"}
    todo = intereses.due(con, float(mc.get("every_hours", 2)), int(mc.get("max_per_run", 6)))
    if not todo:
        return {"searched": 0}
    fetcher = get_fetcher()
    lo, hi = (cfg.get("amazon") or {}).get("pause_seconds", (5, 10))
    es = None if _paused(con, "chollometro") else polite
    out = {"searched": 0, "found": 0, "_fetcher": fetcher}
    for n, it in enumerate(todo):
        if n:
            time.sleep(random.uniform(lo, hi))
        try:
            st = intereses.run_one(con, it, fetcher, es, cfg, log)
        except Blocked as e:
            if "chollometro" in str(e).lower():
                _block("chollometro", e)
                es = None
                continue
            raise
        except Exception as e:  # noqa: BLE001
            con.execute("UPDATE interests SET last_run_at = ?, last_error = ? WHERE id = ?",
                        (now(), f"{type(e).__name__}: {e}"[:200], it["id"]))
            continue
        out["searched"] += 1
        out["found"] += sum(st.values())
    return out


# ---------------------------------------------------------------- panel
def discover_view():
    """✨ Descubrir: bajadas de verdad en amazon.es, lo que arrasa en Chollometro y tendencias."""
    cfg = ajustes.load()
    ac = cfg.get("amazon") or {}
    with autocommit() as con:
        items = amazon_es.listing(con, ac)
        sec = amazon_es.sections(items, ac)
        done = amazon_es.listing(con, ac, statuses=("vigilando", "descartado"), limit=100, days=30)
        back, back_stats = vuelve.listing(con, cfg), vuelve.stats(con, cfg)
    hot = int(((cfg.get("discover") or {}).get("chollometro_min_temperature")) or 300)
    limit = (datetime.now() - timedelta(hours=48)).strftime(FMT)
    cands = candidatos.listing(sources={"chollometro"}, limit=300)
    sec["chollometro"] = sorted([c for c in cands if c["max_temp"] >= hot and (c["last_seen"] or "") >= limit],
                                key=lambda c: -c["max_temp"])[:20]
    sec["done"] = done
    sec["vuelve"] = back
    sec["vuelve_stats"] = back_stats
    sec["enabled"] = bool(ac.get("enabled", True))
    return sec


def discover_act(asin, action):
    if action == "vigilar" and vuelve.is_url(asin):
        return _watch_shop(asin)
    with session() as con:
        r = amazon_es.act(con, asin, action)
    if action == "vigilar":
        candidatos.act(r["product_id"], "vigilar")
    return r


def _watch_shop(url):
    """«Vigilar» un producto de otra tienda: un vigilante de producto normal con su URL."""
    import json
    from productos.catalogo import shop_of
    t = now()
    with session() as con:
        it = con.execute("SELECT * FROM amz_items WHERE asin = ?", (url,)).fetchone()
        if not it:
            raise ValueError("Ese producto ya no está")
        pid = it["product_id"]
        if not pid or not con.execute("SELECT 1 FROM products WHERE id = ?", (pid,)).fetchone():
            pid = con.execute("INSERT INTO products (title, image_url, status, created_at, updated_at) "
                              "VALUES (?, ?, 'vigilando', ?, ?)", (it["title"] or url, it["image_url"], t, t)).lastrowid
            con.execute("INSERT INTO listings (product_id, key, shop, url, extraction_method, active, options_json, "
                        "created_at) VALUES (?, ?, ?, ?, 'auto', 1, ?, ?)",
                        (pid, f"p{pid}", shop_of(url), url, json.dumps({"notify_min": True, "notify_stock": True}), t))
        con.execute("UPDATE amz_items SET status = 'vigilando', product_id = ? WHERE asin = ?", (pid, url))
    return {"ok": True, "status": "vigilando", "product_id": pid}


def discover_recheck(asin):
    cfg = ajustes.load()
    base = (((cfg.get("pepper") or {}).get("sites") or {}).get("chollometro") or {}).get("base")
    with autocommit() as con:
        if not base or _paused(con, "chollometro"):
            raise ValueError("Chollometro está en pausa hasta mañana (bloqueó)")
        it = con.execute("SELECT asin, title FROM amz_items WHERE asin = ?", (asin,)).fetchone()
        if not it:
            raise ValueError("producto no encontrado")
        try:
            st = amazon_es.check_es(con, _search_client(cfg), base, cfg.get("es_check") or {}, it["asin"], it["title"])
        except Blocked as e:
            _health(con, "chollometro", False, error=str(e), pause=True)
            raise ValueError("Chollometro ha bloqueado: se pausa hasta mañana") from e
        url = con.execute("SELECT es_url FROM amz_items WHERE asin = ?", (asin,)).fetchone()["es_url"]
    msg = {"sin_chollo": "🥇 Libre: no hay ningún chollo de esto en Chollometro",
           "pasado": "🥇 Libre: solo hay chollos pasados (caducados)",
           "activo": "🔥 Ya está publicado en Chollometro"}.get(st, "No se pudo comprobar")
    return {"ok": True, "es_status": st, "message": msg, "active_url": url}


def _search_client(cfg):
    pep = cfg.get("pepper", {})
    lo, hi = pep.get("pause_seconds", (2, 5))
    return Polite(pause=(min(lo, 1), min(hi, 2)))  # pocas peticiones y las pide el usuario: pausa corta


def monitor_view():
    with autocommit() as con:
        out = intereses.listing(con)
    can = {v.get("name") for v in tiendas.shops(ajustes.load()).values() if v.get("watch")}
    for i in out:
        for h in i["hits"]:
            h["can_watch"] = h["kind"] != "tienda" or h["merchant"] in can
    return {"interests": out}


def monitor_act(b):
    if b.get("action") == "watch":
        return monitor_watch(int(b.get("id") or 0), b.get("kind"), str(b.get("ref") or ""))
    with session() as con:
        return intereses.act(con, b)


def monitor_watch(iid, kind, ref):
    """«Vigilar» un resultado de un interés: pasa a Vigilando en amazon.es. Un chollo de Chollometro se sigue
    hasta la tienda (una petición a Chollometro) para sacar el ASIN; si no es de Amazon, no se puede."""
    with session() as con:
        h = con.execute("SELECT * FROM interest_hits WHERE interest_id = ? AND kind = ? AND ref = ?", (iid, kind, ref)).fetchone()
        if not h:
            raise ValueError("Ese resultado ya no está")
        h = dict(h)
    if kind == "tienda":
        shop = next((v for v in tiendas.shops(ajustes.load()).values() if (v.get("name") or "") == h["merchant"]), {})
        if not shop.get("watch"):
            raise ValueError(f"La página de producto de {h['merchant']} no deja leer el precio: no lo puedo vigilar")
        return _watch_shop(ref)
    asin = h["asin"] or (ref if kind == "amazon" else None)
    if not asin and h["merchant"] and "amazon" not in h["merchant"].lower():
        raise ValueError(f"Este chollo es de {h['merchant']}, no de Amazon: no lo puedo vigilar en amazon.es")
    if not asin:
        cfg = ajustes.load()
        base = (((cfg.get("pepper") or {}).get("sites") or {}).get("chollometro") or {}).get("base")
        if not base:
            raise ValueError("Chollometro no está configurado")
        r = _search_client(cfg).get(f"{base.rstrip('/')}/visit/threadmain/{ref}", allow_redirects=False)
        asin = pepper.asin_from_url(pepper.shop_url_from_redirect(r.headers.get("Location")))
        if not asin:
            raise ValueError("Este chollo no es de Amazon: no lo puedo vigilar en amazon.es")
    with session() as con:
        con.execute("UPDATE interest_hits SET asin = ? WHERE interest_id = ? AND kind = ? AND ref = ?", (asin, iid, kind, ref))
        if not con.execute("SELECT 1 FROM amz_items WHERE asin = ?", (asin,)).fetchone():
            amazon_es._upsert(con, {"asin": asin, "title": h["title"], "image_url": h["image_url"],
                                    "price": h["price"] if kind == "amazon" else None,
                                    "rating": h["rating"], "reviews": h["reviews"]}, now(), None)
    return discover_act(asin, "vigilar")


def monitor_search(query):
    """Buscar = añadir interés y buscarlo ya (si el radar está ocupado, en su próxima vuelta)."""
    cfg = ajustes.load()
    with session() as con:
        iid = intereses.add(con, query, origin="busqueda")
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return {"ok": True, "id": iid, "message": "Guardado. El radar está buscando ahora: lo verás en unos minutos."}
    try:
        with autocommit() as con:
            if _paused(con, "amazon_es"):
                return {"ok": True, "id": iid, "message": "Guardado. amazon.es está en pausa (captcha) hasta mañana."}
            it = con.execute("SELECT * FROM interests WHERE id = ?", (iid,)).fetchone()
            fetcher = _browser()
            try:
                es = None if _paused(con, "chollometro") else _search_client(cfg)
                st = intereses.run_one(con, it, fetcher, es, cfg)
            except Blocked as e:
                _health(con, "amazon_es", False, error=str(e), pause=True)
                return {"ok": True, "id": iid, "message": "Guardado, pero amazon.es ha pedido captcha: se pausa hasta mañana."}
            finally:
                fetcher.close()
        return {"ok": True, "id": iid, "message": f"«{it['query']}»: {st['amazon']} en amazon.es y {st['chollometro']} en Chollometro"}
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()

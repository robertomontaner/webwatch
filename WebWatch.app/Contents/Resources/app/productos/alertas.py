"""Alertas: búsquedas guardadas («Dyson», «freidora de aire») que el radar repite solo cada pocas horas.

Cada vuelta busca en las tres webs (con la misma traducción que el buscador) y añade como candidatos los chollos de
Amazon recientes y sin caducar que aún no tenía, con el método «🔔 Alerta». Respeta «Nunca» y lo que ya vigilas.
"""
import json
from datetime import datetime, timedelta

from nucleo.base import now

from . import buscar
from .db import session

FMT = "%Y-%m-%d %H:%M:%S"


def listing():
    with session() as con:
        return [dict(r, overrides=json.loads(r["overrides"] or "{}"))
                for r in con.execute("SELECT * FROM alerts ORDER BY id DESC")]


def act(b):
    """Desde el panel: add (query, overrides, every_hours), delete, toggle (id)."""
    a = b.get("action")
    with session() as con:
        if a == "add":
            q = " ".join(str(b.get("query") or "").split())
            if len(q) < 2:
                raise ValueError("Escribe qué quieres buscar")
            if con.execute("SELECT 1 FROM alerts WHERE lower(query) = lower(?)", (q,)).fetchone():
                raise ValueError("Ya tienes una alerta con esa búsqueda")
            ov = {k: str(v)[:120] for k, v in (b.get("overrides") or {}).items() if v}
            every = min(max(float(b.get("every_hours") or 6), 1), 48)
            aid = con.execute("INSERT INTO alerts (query, overrides, every_hours, created_at) VALUES (?, ?, ?, ?)",
                              (q, json.dumps(ov, ensure_ascii=False), every, now())).lastrowid
            return {"ok": True, "id": aid}
        aid = int(b.get("id") or 0)
        if a == "delete":
            con.execute("DELETE FROM alerts WHERE id = ?", (aid,))
        elif a == "toggle":
            con.execute("UPDATE alerts SET enabled = 1 - enabled WHERE id = ?", (aid,))
        else:
            raise ValueError("acción desconocida")
    return {"ok": True}


def due(con):
    t = datetime.now()
    out = []
    for r in con.execute("SELECT * FROM alerts WHERE enabled = 1 ORDER BY COALESCE(last_run_at, ''), id"):
        last = r["last_run_at"]
        if not last or datetime.strptime(last, FMT) + timedelta(hours=float(r["every_hours"])) <= t:
            out.append(r)
    return out


def run_due(con, polite, cfg, table=None, paused=lambda s: False, log=print):
    """Repite las alertas a las que les toca. Devuelve (resumen, webs que bloquearon)."""
    from nucleo.fetch import Blocked
    ac = cfg.get("alerts") or {}
    limit = (datetime.now() - timedelta(days=float(ac.get("max_age_days", 3)))).strftime(FMT)
    max_new = int(ac.get("max_new_per_alert", 5))
    sites = dict((cfg.get("pepper") or {}).get("sites") or {})
    summary, blocked = {}, {}
    for r in due(con):
        live = {k: v for k, v in sites.items() if not paused(k) and k not in blocked}
        c2 = dict(cfg, pepper=dict(cfg.get("pepper") or {}, sites=live))
        res = buscar.search(polite, c2, r["query"], json.loads(r["overrides"] or "{}"), table, log)
        new, errs = 0, []
        for site, v in res.items():
            if v.get("error"):
                errs.append(f"{site}: {v['error']}")
                if v["error"].startswith("bloqueado"):
                    blocked[site] = v["error"]
                continue
            for x in v["results"]:
                if new >= max_new:
                    break
                if not x["amazon"] or x["expired"] or (x["published_at"] or "") < limit:
                    continue
                known = con.execute("SELECT product_id FROM sightings WHERE source = ? AND external_id = ? "
                                    "AND resolved = 1", (site, x["thread_id"])).fetchone()
                if known:
                    continue  # ya lo tenía (del radar o de otra alerta)
                try:
                    pid, _ = buscar.add(con, polite, c2, site, x, table, via=f"alerta:{r['id']}")
                except Blocked as e:
                    blocked[site] = str(e)
                    break
                new += int(bool(pid))
        con.execute("UPDATE alerts SET last_run_at = ?, last_found = ?, total_found = total_found + ?, last_error = ? "
                    "WHERE id = ?", (now(), new, new, "; ".join(errs)[:300] or None, r["id"]))
        summary[r["query"]] = new
    return summary, blocked

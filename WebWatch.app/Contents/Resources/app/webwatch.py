#!/usr/bin/env python3
"""
WebWatch - vigilante de páginas web (sin IA: solo las reglas que tú defines).

Uso normal: abre la app WebWatch. Comandos:
  webwatch.py ui                 abre el panel en el navegador
  webwatch.py run [--id ID]      revisa ahora (todas o una)
  webwatch.py tick               revisa solo las webs a las que les toca (lo lanza macOS cada 10 min)
  webwatch.py install|uninstall  activa/quita la revisión automática (launchd)
  webwatch.py login-item on|off  abrir en la barra de menús al iniciar sesión
  webwatch.py browser URL        abre el navegador del bot (para captchas, cookies, idioma)
  webwatch.py migrate [--revert] pasa los vigilantes de precio a Productos (o lo deshace)
  webwatch.py radar [--job X]    busca chollos ya (Pepper) sin esperar a su hora

Estructura: nucleo/ (descarga, configuración, avisos), paginas.py (módulo A: cambios de contenido) y
productos/ (módulo B: catálogo, precios e histórico en productos.db).
"""
import argparse
import csv
import difflib
import fcntl
import hashlib
import importlib.util
import json
import os
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
try:
    import lxml  # noqa: F401  (5-10x más rápido leyendo HTML)
    PARSER = "lxml"
except ImportError:
    PARSER = "html.parser"

from nucleo.base import *  # noqa: F401,F403  (núcleo compartido: rutas, utilidades, progreso)
from nucleo.base import _PROGRESS, _chrome_major, _copy, _merge  # noqa: F401
from nucleo.config import *  # noqa: F401,F403
from nucleo.config import _KC, _jitter  # noqa: F401
from nucleo.fetch import *  # noqa: F401,F403
from nucleo.fetch import (_chrome_bin, _is_product, _kill_leftover_chrome, _kill_tree,  # noqa: F401
                          _launch_chrome_cdp, _ld_nodes, _spawn_disclaimed)
from nucleo.notify import *  # noqa: F401,F403
import paginas  # noqa: E402  módulo A: cambios de contenido
from productos import candidatos, catalogo, migracion, tareas  # noqa: E402  módulo B: productos
from productos.db import db_path as catalogo_db_path  # noqa: E402


# ================================================================ módulos: Páginas y Productos
def is_product(w):
    return w.get("type") in ("product", "price")


def module_of(w):
    """Sección del panel: los precios van a Productos aunque sigan en config.json (migración deshecha)."""
    return "productos" if is_product(w) else "paginas"


def in_db(w):
    """¿Está guardado en productos.db (y no en config.json)?"""
    return w.get("module") == "productos"


def productos_listos():
    """Crea/actualiza la base de datos de Productos y migra los vigilantes de precio que queden."""
    migracion.ensure()


def all_watches(cfg=None):
    """Páginas (config.json) + listings de Productos (productos.db), en ese orden."""
    cfg = cfg or load_config()
    try:
        prods = catalogo.as_watches()
    except Exception as e:  # noqa: BLE001  (una base de datos rota no debe tumbar las Páginas)
        print("Productos: no puedo leer la base de datos:", e, flush=True)
        prods = []
    return [dict(w, module="config") for w in cfg["watches"]] + prods


def find_watch(wid, cfg=None):
    return next((w for w in all_watches(cfg) if w["id"] == wid), None)


# ================================================================ revisión
def check(watch, prev, fetcher):
    """Devuelve dict: value, state, alert(título, detalle)|None, note, price, currency, available, title, via.
    Los precios los lee el módulo Productos; los cambios y palabras, el módulo Páginas."""
    if watch.get("type") in ("product", "price"):
        from productos.vigilancia import check_price
        return check_price(watch, prev, fetcher)
    return paginas.check_page(watch, prev, fetcher)


# ================================================================ ejecución
def run_checks(ids=None):
    lock = open(RUN_LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise Busy("Ya hay una revisión en curso; espera unos segundos")
    fetcher = None
    try:
        productos_listos()
        cfg = load_config()
        defaults = cfg["defaults"]
        state = load_json(STATE_PATH, {})
        history = load_json(HISTORY_PATH, [])
        watches = [w for w in all_watches(cfg)
                   if (ids is None and w.get("enabled", True)) or (ids is not None and w["id"] in ids)]
        fetcher = Fetcher(defaults)
        results, renamed = [], False
        progress(running=True, started=now(), finished=None, n=len(watches), i=0, name="", url="",
                 step="Preparando…", done=[])
        fetcher.prefetch(watches)
        for i, w in enumerate(watches):
            progress(i=i + 1, name=w["name"], url=w["url"], step="Empezando…")
            st = state.setdefault(w["id"], {})
            res = {"t": now(), "id": w["id"], "name": w["name"], "url": w["url"],
                   "type": w.get("type", "change"), "module": module_of(w), "detail": "", "price": None}
            try:
                r = check(w, st.get("data", {}), fetcher)
                st["data"], st["errors"] = r["state"], 0
                if r.get("price") is not None and in_db(w):
                    catalogo.record_price(w["id"], res["t"], r["price"], r["currency"], r["available"])
                elif r.get("price") is not None:
                    st["prices"] = (st.get("prices") or [])[-499:] + [[res["t"], r["price"]]]
                st.pop("blocked", None)
                if w.get("auto_name") and r.get("title"):
                    w["name"] = res["name"] = r["title"][:70]
                    w.pop("auto_name", None)
                    if in_db(w):
                        catalogo.rename(w["id"], w["name"])
                    else:
                        renamed = True
                res.update(status="ALERTA" if r["alert"] else "OK", value=r["value"], note=r["note"],
                           price=r["price"], currency=r["currency"], available=r["available"],
                           title=r["title"], via=r["via"])
                if r["alert"]:
                    title, detail = r["alert"]
                    res["detail"], res["alert_title"] = detail, title
                    shot = None
                    if w.get("screenshot") and has_playwright():
                        try:
                            shot = fetcher.screenshot(w["url"], w["id"])
                            res["shot"] = shot.name
                        except Exception as e:  # noqa: BLE001
                            print("No pude hacer la captura:", e, flush=True)
                    if cfg.get("notify_desktop", True):
                        notify_desktop(f"WebWatch · {title}", f"{w['name']}: {detail}", w["url"])
                    notify_telegram(cfg, f"🔔 {w['name']}\n{title}\n{detail}\n{w['url']}", photo=shot)
            except Exception as e:  # noqa: BLE001
                st["errors"] = st.get("errors", 0) + 1
                blocked = isinstance(e, Blocked)
                res.update(status="ERROR", value="", note=friendly_error(e, w["url"])[:240], blocked=blocked)
                if blocked and not st.get("blocked"):
                    # Primer captcha: avisa ya (no tras 3 fallos) y deja de insistir hasta que se resuelva.
                    msg = (f"{w['name']}: la tienda pide captcha. Abre WebWatch y pulsa «Resolver»; "
                           f"mientras tanto lo reintento cada {BLOCK_RETRY_HOURS} h.")
                    if cfg.get("notify_desktop", True):
                        notify_desktop("WebWatch · Hace falta resolver un captcha", msg, w["url"])
                    notify_telegram(cfg, f"🧩 {msg}\n{w['url']}")
                if blocked:
                    st["blocked"] = res["t"]
                elif st["errors"] == defaults.get("alert_after_errors", 3):
                    msg = f"{w['name']} falla {st['errors']} veces seguidas: {res['note']}"
                    if cfg.get("notify_desktop", True):
                        notify_desktop("WebWatch · No puedo revisar una web", msg, w["url"])
                    notify_telegram(cfg, f"⚠️ {msg}\n{w['url']}")
            try:
                log_csv(cfg, res)
            except Exception as e:  # noqa: BLE001
                print(f"No pude escribir el CSV: {e}")
            st["last"] = {k: res.get(k) for k in ("t", "status", "value", "note")}
            if res["status"] != "ERROR":
                if res["status"] == "ALERTA":
                    st["last_alert"] = res["t"]
                if res.get("note") == "CAMBIO" or res["status"] == "ALERTA":
                    st["last_change"] = res["t"]
            results.append(res)
            history.append(res)
            save_json(STATE_PATH, state)
            save_json(HISTORY_PATH, history[-3000:])
            print(f"[{res['t']}] {w['name']}: {res['status']} ({res['note']})", flush=True)
            _PROGRESS.setdefault("done", []).append({"name": w["name"], "status": res["status"],
                                                     "note": res.get("detail") or res.get("note") or ""})
            if i < len(watches) - 1 and watches[i + 1]["id"] not in fetcher.pre:
                progress(step="Pausa breve antes de la siguiente web…")
                time.sleep(defaults.get("pause_seconds", 3))
        if renamed:
            fresh = load_config()
            names = {w["id"]: w["name"] for w in watches}
            for w in fresh["watches"]:
                if w["id"] in names and w.get("auto_name"):
                    w["name"] = names[w["id"]]
                    w.pop("auto_name", None)
            save_config(fresh)
        return results
    finally:
        if fetcher:
            fetcher.close()
        if _PROGRESS.get("running"):
            progress(running=False, finished=now(), step="")
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def due_ids(cfg=None, state=None):
    cfg = cfg or load_config()
    state = state if state is not None else load_json(STATE_PATH, {})
    return [w["id"] for w in all_watches(cfg) if w.get("enabled", True) and is_due(w, state.get(w["id"], {}), cfg)]


# ================================================================ comandos de Telegram
TG_STATE = DATA / "telegram.json"
TG_HELP = ("Comandos de WebWatch:\n/estado · cómo está cada web\n/revisar · revisa todas ahora\n"
           "/revisar 2 · revisa solo la web nº 2\n/objetivo 2 49,99 · avísame si la nº 2 baja de 49,99 €\n"
           "/pausa · pausa o reanuda la revisión automática")


def _tg_status():
    cfg, state = load_config(), load_json(STATE_PATH, {})
    lines = ["👁 WebWatch" + (" · ⏸ en pausa" if cfg.get("paused") else "")]
    for i, w in enumerate(all_watches(cfg), 1):
        st = state.get(w["id"], {})
        last = st.get("last") or {}
        icon = "⏸" if not w.get("enabled", True) else ("🧩" if st.get("blocked") else
                {"OK": "✅", "ALERTA": "🔔", "ERROR": "⚠️"}.get(last.get("status"), "·"))
        val = last.get("value") if w.get("type") == "product" else last.get("note")
        nxt = fmt_ts(ts(last["t"]) + retry_interval(w, st, cfg))[11:16] if last.get("t") else "pronto"
        lines.append(f"{i}. {icon} {w['name'][:40]} — {str(val or '')[:60]} (próx. {nxt})")
    return "\n".join(lines)


def _tg_handle(cfg, text):
    parts = text.strip().split()
    cmd = parts[0].split("@")[0].lower() if parts else ""
    watches = all_watches(cfg)

    def pick_watch(n):
        try:
            if int(n) < 1:
                raise IndexError
            return watches[int(n) - 1]
        except (ValueError, IndexError):
            raise ValueError(f"No hay ninguna web nº {n}. Mira /estado")

    if cmd in ("/start", "/ayuda", "/help"):
        return TG_HELP
    if cmd == "/estado":
        return _tg_status()
    if cmd == "/revisar":
        ids = [pick_watch(parts[1])["id"]] if len(parts) > 1 else None
        try:
            res = run_checks(ids)
        except Busy:
            return "⏳ Ya estoy revisando, en un momento te digo."
        out = [f"{ {'OK': '✅', 'ALERTA': '🔔', 'ERROR': '⚠️'}.get(r['status'], '·') } {r['name'][:40]} — "
               f"{(r.get('detail') or r.get('value') or r.get('note') or '')[:80]}" for r in res]
        return "Revisión hecha:\n" + ("\n".join(out) or "nada que revisar")
    if cmd == "/objetivo":
        if len(parts) < 3:
            return "Uso: /objetivo 2 49,99"
        w = pick_watch(parts[1])
        if w.get("type") != "product":
            return f"«{w['name']}» no vigila un precio"
        price = parse_price(parts[2])
        if price is None:
            return f"«{parts[2]}» no es un precio"
        if in_db(w):
            catalogo.set_target(w["id"], price)
        else:
            fresh = load_config()
            for x in fresh["watches"]:
                if x["id"] == w["id"]:
                    x["below"] = price
            save_config(fresh)
        return f"🎯 Te aviso si «{w['name'][:40]}» baja de {money(price)}"
    if cmd == "/pausa":
        fresh = load_config()
        fresh["paused"] = not fresh.get("paused")
        save_config(fresh)
        return "⏸ Revisión automática en pausa" if fresh["paused"] else "▶️ Revisión automática reanudada"
    return "No entiendo ese comando.\n\n" + TG_HELP


def telegram_loop(stop=None):
    """Escucha los comandos del bot (long polling). Solo responde al chat configurado."""
    registered = None
    while not (stop and stop.is_set()):
        cfg = load_config()
        tg, tok = cfg.get("telegram", {}), tg_token(cfg)
        if not (tg.get("enabled") and tok and tg.get("chat_id")):
            time.sleep(30)
            continue
        base = f"https://api.telegram.org/bot{tok}"
        if registered != tok:
            try:
                requests.post(f"{base}/setMyCommands", timeout=20, json={"commands": [
                    {"command": "estado", "description": "Cómo está cada web"},
                    {"command": "revisar", "description": "Revisar ahora (o /revisar 2)"},
                    {"command": "objetivo", "description": "Precio objetivo: /objetivo 2 49,99"},
                    {"command": "pausa", "description": "Pausar o reanudar"},
                    {"command": "ayuda", "description": "Ver los comandos"}]})
                registered = tok
            except requests.RequestException:
                pass
        off = load_json(TG_STATE, {}).get("offset", 0)
        try:
            r = requests.get(f"{base}/getUpdates", params={"offset": off, "timeout": 50,
                                                           "allowed_updates": '["message"]'}, timeout=65).json()
        except (requests.RequestException, ValueError):
            time.sleep(20)
            continue
        if not r.get("ok"):
            time.sleep(60)
            continue
        for u in r.get("result", []):
            save_json(TG_STATE, {"offset": u["update_id"] + 1})
            m = u.get("message") or {}
            if str(m.get("chat", {}).get("id")) != str(tg["chat_id"]) or not m.get("text", "").startswith("/"):
                continue
            try:
                reply = _tg_handle(cfg, m["text"])
            except Exception as e:  # noqa: BLE001
                reply = f"⚠️ {e}"
            try:
                telegram_send(load_config(), reply, silent=True)
            except Exception as e:  # noqa: BLE001
                print("Telegram (respuesta):", e, flush=True)


# ================================================================ arranque automático (launchd)
def agent_path(label):
    return LA_DIR / f"{label}.plist"


def venv_python():
    p = DATA / "venv" / "bin" / "python"
    return str(p) if p.exists() else sys.executable


def app_path():
    if APP_PATH_FILE.exists():
        p = APP_PATH_FILE.read_text().strip()
        if p and Path(p).exists():
            return p
    for c in ("/Applications/WebWatch.app", str(Path.home() / "Applications/WebWatch.app")):
        if Path(c).exists():
            return c
    return None


def _launchctl_load(path):
    uid = str(os.getuid())
    subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(path)], capture_output=True)
    time.sleep(0.3)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(path)], capture_output=True)
    if r.returncode != 0:
        subprocess.run(["launchctl", "load", "-w", str(path)], capture_output=True)


def _launchctl_unload(path):
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], capture_output=True)
    subprocess.run(["launchctl", "unload", str(path)], capture_output=True)


def schedule_install():
    if not IS_MAC:
        raise RuntimeError("La revisión automática solo está disponible en macOS por ahora")
    p = agent_path(LABEL)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [venv_python(), str(BASE / "webwatch.py"), "tick"],
        "WorkingDirectory": str(DATA),
        "StartInterval": TICK_SECONDS,  # launchd la recupera al despertar si se perdió
        "RunAtLoad": True,              # y al iniciar sesión (si el Mac estaba apagado)
        "ProcessType": "Background",
        "StandardOutPath": str(LOG_PATH),
        "StandardErrorPath": str(LOG_PATH),
        "EnvironmentVariables": {"WEBWATCH_DATA": str(DATA),
                                 "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
    }))
    _launchctl_load(p)


def schedule_uninstall():
    p = agent_path(LABEL)
    _launchctl_unload(p)
    p.unlink(missing_ok=True)


def login_item(mode):
    """mode: "off" | "menubar" (solo icono 👁) | "window" (abre la ventana al encender el Mac).
    Acepta True/False por compatibilidad (True = menubar)."""
    mode = {True: "menubar", False: "off", "on": "menubar"}.get(mode, mode)
    p = agent_path(LABEL_MENUBAR)
    if mode == "off":
        p.unlink(missing_ok=True)
        return
    ap = app_path()
    if not IS_MAC or not ap:
        raise RuntimeError("Solo disponible con la app instalada en macOS")
    p.parent.mkdir(parents=True, exist_ok=True)
    args = ["/usr/bin/open", "-g", "-a", ap, "--args", "--background"] if mode == "menubar" else ["/usr/bin/open", "-a", ap]
    p.write_bytes(plistlib.dumps({"Label": LABEL_MENUBAR, "RunAtLoad": True, "ProgramArguments": args}))


def login_mode():
    p = agent_path(LABEL_MENUBAR)
    if not p.exists():
        return "off"
    try:
        args = plistlib.loads(p.read_bytes()).get("ProgramArguments", [])
    except Exception:  # noqa: BLE001
        return "menubar"
    return "menubar" if "--background" in args else "window"


def schedule_status():
    return {"supported": IS_MAC, "installed": agent_path(LABEL).exists(),
            "login_item": agent_path(LABEL_MENUBAR).exists(), "login_mode": login_mode(),
            "app": app_path() is not None}


# ================================================================ actualizaciones
# La app mira la última release de GitHub (la publica .github/workflows/release.yml al subir VERSION).
UPDATE_REPO = "robertomontaner/webwatch"
UPDATE_API = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
UPDATE_PATH = DATA / "update.json"
UPDATE_DIR = DATA / "updates"
UPDATE_EVERY_H = 6
_UPD = {"state": "idle", "msg": "", "pct": 0}  # estado de la instalación en curso (solo en memoria)
_UPD_LOCK = threading.Lock()
ON_QUIT = None  # macapp.py lo cambia para cerrar la app con orden antes de sustituirla


def _ver(v):
    nums = re.findall(r"\d+", str(v or ""))[:3]
    return tuple(int(n) for n in nums + ["0"] * (3 - len(nums))) if nums else (0, 0, 0)


def _release_notes(body):
    """Del texto de la release, solo la sección «Novedades» (sin las instrucciones de instalación)."""
    m = re.search(r"^##\s*Novedades\s*$(.*?)(?=^##\s|\Z)", body, re.S | re.M)
    text = m.group(1) if m else re.sub(r"^##\s*Instalar.*?(?=^##\s|\Z)", "", body, flags=re.S | re.M)
    text = re.sub(r"\*\*Full Changelog\*\*.*", "", text)
    return re.sub(r"\*\*|`", "", text).strip()[:3000]


def check_update(force=False):
    """Consulta GitHub como mucho cada 6 h (o al pulsar «Buscar»). Devuelve el estado para el panel."""
    st = load_json(UPDATE_PATH, {})
    if force or time.time() - st.get("checked", 0) > UPDATE_EVERY_H * 3600:
        try:
            r = requests.get(UPDATE_API, timeout=15, headers={"Accept": "application/vnd.github+json",
                                                              "User-Agent": f"WebWatch/{VERSION}"})
            if r.status_code == 404:
                raise RuntimeError("Aún no hay versiones publicadas")
            r.raise_for_status()
            rel = r.json()
            dmg = next((a for a in rel.get("assets", []) if a.get("name", "").endswith(".dmg")), None)
            st.update(checked=time.time(), error="", latest=str(rel.get("tag_name", "")).lstrip("v"),
                      notes=_release_notes(rel.get("body") or ""), page=rel.get("html_url", ""),
                      dmg_url=(dmg or {}).get("browser_download_url", ""), dmg_size=(dmg or {}).get("size", 0))
        except Exception as e:  # noqa: BLE001
            st.update(checked=time.time(), error=friendly_error(e, "") if isinstance(e, requests.RequestException) else str(e))
        save_json(UPDATE_PATH, st)
    return update_status(st)


def update_status(st=None):
    st = st if st is not None else load_json(UPDATE_PATH, {})
    latest = st.get("latest", "")
    return {"current": VERSION, "latest": latest, "checked": st.get("checked", 0), "error": st.get("error", ""),
            "available": bool(latest and st.get("dmg_url") and _ver(latest) > _ver(VERSION)),
            "notes": st.get("notes", ""), "page": st.get("page", ""), "app": app_path() or "",
            "auto": load_config().get("updates", {}).get("auto_check", True), **_UPD}


def maybe_notify_update():
    """Revisión periódica desde la app: avisa una sola vez por versión nueva."""
    if not load_config().get("updates", {}).get("auto_check", True):
        return None
    s = check_update()
    st = load_json(UPDATE_PATH, {})
    if s["available"] and st.get("notified") != s["latest"]:
        notify_desktop("WebWatch", f"Hay una versión nueva ({s['latest']}). Ábreme para actualizar con un clic.")
        st["notified"] = s["latest"]
        save_json(UPDATE_PATH, st)
    return s


def update_loop(stop=None):
    time.sleep(60)  # que arranque todo primero
    while not (stop and stop.is_set()):
        try:
            maybe_notify_update()
        except Exception as e:  # noqa: BLE001
            print("Actualizaciones:", e, flush=True)
        time.sleep(1800)  # comprueba cada 30 min si toca (la consulta real a GitHub es cada 6 h)


def _upd(state, msg, pct=None):
    _UPD.update(state=state, msg=msg)
    if pct is not None:
        _UPD["pct"] = pct


def install_update():
    """Descarga el .dmg, comprueba que es WebWatch y la versión anunciada, y deja un script que sustituye
    la app en cuanto se cierre y la vuelve a abrir. Si algo falla, la app actual sigue tal cual."""
    if not _UPD_LOCK.acquire(blocking=False):
        raise RuntimeError("Ya estoy actualizando")
    try:
        s = check_update(force=True)
        if not s["available"]:
            raise RuntimeError(s["error"] or f"Ya tienes la última versión ({VERSION})")
        dest = app_path()
        if not dest:
            raise RuntimeError("No encuentro WebWatch.app instalada")
        if not os.access(Path(dest).parent, os.W_OK):
            raise RuntimeError(f"No tengo permiso para escribir en {Path(dest).parent}")
        st = load_json(UPDATE_PATH, {})
        latest = s["latest"]
        UPDATE_DIR.mkdir(parents=True, exist_ok=True)
        for old in UPDATE_DIR.iterdir():  # restos de intentos anteriores
            shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
        dmg = UPDATE_DIR / f"WebWatch-{latest}.dmg"

        _upd("downloading", f"Descargando WebWatch {latest}…", 0)
        with requests.get(st["dmg_url"], stream=True, timeout=30, headers={"User-Agent": f"WebWatch/{VERSION}"}) as r:
            r.raise_for_status()
            total, got = int(r.headers.get("Content-Length") or st.get("dmg_size") or 0), 0
            with open(dmg, "wb") as f:
                for chunk in r.iter_content(256 * 1024):
                    f.write(chunk)
                    got += len(chunk)
                    if total:
                        _UPD["pct"] = min(99, int(got * 100 / total))
        if st.get("dmg_size") and dmg.stat().st_size != st["dmg_size"]:
            raise RuntimeError("La descarga llegó incompleta. Prueba otra vez")

        _upd("verifying", "Comprobando la versión nueva…", 100)
        mnt = UPDATE_DIR / "mnt"
        mnt.mkdir()
        r = subprocess.run(["hdiutil", "attach", "-nobrowse", "-noautoopen", "-readonly", "-mountpoint", str(mnt), str(dmg)],
                           capture_output=True, text=True, timeout=120)
        if r.returncode:
            raise RuntimeError(f"No pude abrir el .dmg: {r.stderr.strip()[:120]}")
        new = UPDATE_DIR / "WebWatch.app"
        try:
            src = mnt / "WebWatch.app"
            if not src.is_dir():
                raise RuntimeError("El .dmg no contiene WebWatch.app")
            subprocess.run(["ditto", str(src), str(new)], check=True, timeout=300)
        finally:
            subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(mnt)], capture_output=True, timeout=60)
            try:
                mnt.rmdir()
            except OSError:
                pass
        with open(new / "Contents/Info.plist", "rb") as f:
            info = plistlib.load(f)
        got_ver = (new / "Contents/Resources/app/VERSION").read_text().strip()
        if info.get("CFBundleIdentifier") != "com.webwatch.app" or got_ver != latest:
            raise RuntimeError("El paquete descargado no es la versión esperada; no lo instalo")
        if subprocess.run(["codesign", "--verify", "--deep", "--strict", str(new)], capture_output=True).returncode:
            raise RuntimeError("La firma del paquete descargado no es válida; no lo instalo")
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(new)], capture_output=True)

        _upd("restarting", f"Instalando WebWatch {latest}: la app se cierra y se abre sola…", 100)
        swap = UPDATE_DIR / "swap.sh"
        swap.write_text(SWAP_SH)
        log = open(UPDATE_DIR / "swap.log", "w")
        subprocess.Popen(["/bin/bash", str(swap), str(os.getpid()), str(new), dest, str(dmg)],
                         stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        threading.Timer(1.5, lambda: (ON_QUIT or (lambda: os._exit(0)))()).start()
        return {"ok": True, "version": latest}
    except Exception as e:
        _upd("error", str(e)[:200])
        raise
    finally:
        _UPD_LOCK.release()


SWAP_SH = r'''#!/bin/bash
# Sustituye WebWatch.app por la versión nueva cuando la app se haya cerrado y la vuelve a abrir.
PID="$1"; NEW="$2"; DEST="$3"; DMG="$4"
OLD="$(dirname "$NEW")/WebWatch-anterior.app"
for i in $(seq 1 60); do kill -0 "$PID" 2>/dev/null || break; sleep 0.5; done
kill -0 "$PID" 2>/dev/null && kill "$PID" 2>/dev/null && sleep 1
rm -rf "$OLD"
if mv "$DEST" "$OLD" && mv "$NEW" "$DEST"; then
  echo "Actualizada: $DEST"
  rm -rf "$OLD" "$DMG"
  open "$DEST"
else
  echo "No pude sustituir $DEST"
  [ -d "$DEST" ] || mv "$OLD" "$DEST"
  open "$DEST"
  open "$DMG"   # plan B: el usuario arrastra la app a Aplicaciones
fi
'''


# ================================================================ panel (servidor local)
MASK = "••••"


def public_cfg(cfg):
    c = {k: _copy(v) for k, v in cfg.items() if k not in ("watches", "migrated")}
    tok = tg_token(cfg)
    c["telegram"]["token"] = (MASK + tok[-4:]) if tok else ""
    c["csv_full_path"] = str(csv_path(cfg))
    return c


def state_etag():
    """Cambia solo si cambia algún archivo de datos (o pasa un minuto, por los «hace X min»)."""
    parts = [VERSION, str(int(time.time() // 60))]
    db = catalogo_db_path()
    for f in (CONFIG_PATH, STATE_PATH, HISTORY_PATH, UI_PATH, db, db.with_name(db.name + "-wal"),
              agent_path(LABEL), agent_path(LABEL_MENUBAR)):
        try:
            parts.append(str(f.stat().st_mtime_ns))
        except OSError:
            parts.append("-")
    return '"' + hashlib.sha1("|".join(parts).encode()).hexdigest()[:16] + '"'


def choose_file_mac(prompt):
    r = subprocess.run(["osascript", "-e", f'POSIX path of (choose file with prompt "{prompt}" of type {{"json", "public.json"}})'],
                       capture_output=True, text=True, timeout=600)
    return r.stdout.strip() or None


def export_watches():
    drop = ("auto_name", "module", "product_id", "listing_id", "shop", "status")
    keep = [{k: v for k, v in w.items() if k not in drop} for w in all_watches()]
    out = Path.home() / "Downloads" / f"webwatch-webs-{datetime.now():%Y%m%d}.json"
    out.parent.mkdir(exist_ok=True)
    save_json(out, {"webwatch": VERSION, "exported": now(), "watches": keep})
    subprocess.Popen(["open", "-R", str(out)])
    return out


def import_watches(path):
    data = load_json(Path(path), None)
    items = data.get("watches") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("Ese archivo no es una exportación de WebWatch")
    cfg = load_config()
    have = {w["url"] for w in all_watches(cfg)}
    ids = {w["id"] for w in all_watches(cfg)}
    added = 0
    for raw in items:
        try:
            w = clean_watch(dict(raw, id=None if raw.get("id") in ids else raw.get("id")))
        except (ValueError, TypeError, AttributeError):
            continue
        if w["url"] in have:
            continue
        if is_product(w):
            catalogo.save_watch(w)
        else:
            cfg["watches"].append(w)
        have.add(w["url"])
        ids.add(w["id"])
        added += 1
    save_config(cfg)
    return added, len(items)


def build_view():
    cfg = load_config()
    state = load_json(STATE_PATH, {})
    hist = load_json(HISTORY_PATH, [])
    seen = load_json(UI_PATH, {}).get("seen", "")
    by = {}
    for h in hist:
        by.setdefault(h["id"], []).append(h)
    watches = []
    allw = all_watches(cfg)
    try:
        db_prices = catalogo.prices_of([w["id"] for w in allw if in_db(w)])
    except Exception as e:  # noqa: BLE001
        print("Productos: no puedo leer los precios:", e, flush=True)
        db_prices = {}
    for w in allw:
        st, hs = state.get(w["id"], {}), by.get(w["id"], [])
        data = st.get("data", {})
        if in_db(w):
            prices = db_prices.get(w["id"]) or []
        else:
            prices = (st.get("prices") or [[h["t"], h["price"]] for h in hs if h.get("price") is not None])[-120:]
        last = st.get("last")
        nxt = fmt_ts(ts(last["t"]) + retry_interval(w, st, cfg)) if last else None
        watches.append(dict(w, section=module_of(w), store=store_of(w["url"]), last=last, errors=st.get("errors", 0), prices=prices,
                            min=data.get("min"), max=data.get("max"), currency=data.get("currency"),
                            available=data.get("available"), title=data.get("title"),
                            last_alert=st.get("last_alert"), last_change=st.get("last_change"), next=nxt,
                            blocked=bool(st.get("blocked")),
                            checks=len(hs)))
    alerts = [h for h in hist if h.get("status") == "ALERTA"]
    today = now()[:10]
    ids = {w["id"] for w in watches}
    lasts = [s["last"]["t"] for k, s in state.items() if s.get("last") and k in ids]
    nexts = [w["next"] for w in watches if w.get("enabled", True) and w["next"]]
    try:
        rcfg = tareas.ajustes.load()
        sites = (rcfg.get("pepper") or {}).get("sites") or {}
        fast = float((rcfg.get("methods") or {}).get("fast_degrees_per_hour", 60))
        meth = rcfg.get("methods") or {}
        on = set(sites)
        radar = {"candidates": candidatos.listing(fast=fast, meth=meth, sources=on),
                 "foreign": bool(on & candidatos.FOREIGN), "health": candidatos.health(), "running": RADAR_RUN["on"],
                 "min_temp": {k: (v or {}).get("min_temperature") for k, v in sites.items()}, "fast": fast,
                 "categories": list((rcfg.get("categories") or {}).keys()),
                 "sites": {k: (v or {}).get("base") for k, v in sites.items()},
                 "discover": tareas.discover_view(),
                 "monitor": tareas.monitor_view(),
                 "discarded": candidatos.listing(("descartado", "archivado", "no_vigilar"), limit=100, fast=fast, meth=meth,
                                                sources=on)}
    except Exception as e:  # noqa: BLE001
        radar = {"error": str(e), "candidates": [], "discarded": [], "health": {"sources": [], "jobs": []},
                 "discover": {"bajadas": [], "tendencias": [], "chollometro": [], "done": []},
                 "monitor": {"interests": []}}
    return {"config": public_cfg(cfg), "watches": watches, "history": hist[-500:][::-1], "radar": radar,
            "unseen": sum(1 for h in alerts if h["t"] > seen),
            "alerts_today": sum(1 for h in alerts if h["t"].startswith(today)),
            "last_run": max(lasts) if lasts else None, "next_run": min(nexts) if nexts else None,
            "schedule": schedule_status(), "playwright": has_playwright(), "progress": read_progress(), "platform": platform.system(),
            "now": now(), "version": VERSION, "data_dir": str(DATA), "tick_minutes": TICK_SECONDS // 60}


def clean_watch(d):
    url = (d.get("url") or "").strip()
    pu = urlparse(url)
    if pu.scheme not in ("http", "https") or not pu.netloc:
        raise ValueError("La dirección debe empezar por http:// o https://")
    kind = d.get("type", "change")
    kind = "product" if kind == "price" else kind
    if kind not in ("change", "product", "keyword"):
        raise ValueError("Tipo no válido")
    if kind == "product":
        url = canonical_url(url)
    name = (d.get("name") or "").strip()
    auto_name = not name
    name = name or pu.netloc.replace("www.", "")

    def lst(v):
        return [x.strip() for x in (v if isinstance(v, list) else str(v or "").split(",")) if x.strip()]

    def num(v):
        if v in (None, ""):
            return None
        try:
            return float(str(v).replace(",", "."))
        except ValueError:
            raise ValueError(f"«{v}» no es un número")

    interval = num(d.get("interval"))
    if interval is not None and interval < 0.25:
        raise ValueError("La frecuencia mínima es 15 minutos")
    if interval is not None and store_of(url) and interval < STORE_MIN_HOURS:
        raise ValueError(f"En {STORE_NAMES[store_of(url)]} la frecuencia mínima es {STORE_MIN_HOURS} h "
                         "(más a menudo la tienda acaba pidiendo captcha)")
    w = {"id": d.get("id") or uuid.uuid4().hex[:8], "name": name[:80], "url": url, "type": kind,
         "selector": (d.get("selector") or "").strip(),
         "render": d.get("render") if d.get("render") in ("auto", "http", "browser") else "auto",
         "interval": interval, "enabled": bool(d.get("enabled", True)), "screenshot": bool(d.get("screenshot"))}
    if auto_name:
        w["auto_name"] = True
    if kind == "change":
        ign = d.get("ignore", [])
        w["ignore"] = [x for x in (ign if isinstance(ign, list) else str(ign).splitlines()) if x.strip()]
    if kind == "product":
        w.update(below=num(d.get("below")), drop_percent=num(d.get("drop_percent")),
                 any_change=bool(d.get("any_change")), notify_min=bool(d.get("notify_min")),
                 notify_stock=bool(d.get("notify_stock", True)))
    if kind == "keyword":
        w["appears"], w["disappears"] = lst(d.get("appears")), lst(d.get("disappears"))
        if not w["appears"] and not w["disappears"]:
            raise ValueError("Indica al menos una palabra que deba aparecer o desaparecer")
    return w


def open_path(path):
    subprocess.Popen(["open" if IS_MAC else "xdg-open", str(path)])


PICK_JS = r"""
(() => {
  if (window.__wwPick) return; window.__wwPick = true;
  const box = document.createElement('div'), bar = document.createElement('div');
  box.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;border:2px solid #0a84ff;background:rgba(10,132,255,.12);border-radius:4px;transition:all .05s';
  bar.style.cssText = 'pointer-events:none;position:fixed;bottom:16px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#0a84ff;color:#fff;font:600 14px -apple-system,system-ui;padding:10px 16px;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.25)';
  bar.textContent = '👁 WebWatch · Haz clic en el PRECIO (o en la zona que quieres vigilar)';
  const add = () => { document.documentElement.append(box, bar); };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', add) : add();
  const esc = s => CSS.escape(s);
  const sel = el => {
    const parts = [];
    for (let e = el; e && e.nodeType === 1 && e !== document.documentElement; e = e.parentElement) {
      if (e.id && !/\d{3,}/.test(e.id)) { parts.unshift('#' + esc(e.id)); break; }
      let p = e.tagName.toLowerCase();
      const cls = [...e.classList].filter(c => !/\d{3,}|active|hover|selected/.test(c)).slice(0, 2);
      if (cls.length) p += '.' + cls.map(esc).join('.');
      const sib = e.parentElement ? [...e.parentElement.children].filter(x => x.tagName === e.tagName) : [];
      if (sib.length > 1 && !cls.length) p += `:nth-of-type(${sib.indexOf(e) + 1})`;
      parts.unshift(p);
      const s = parts.join(' > ');
      try { if (document.querySelectorAll(s).length === 1) return s; } catch (_) {}
    }
    return parts.join(' > ');
  };
  let cur = null;
  document.addEventListener('mouseover', e => { if (e.target === bar) return; cur = e.target; const r = cur.getBoundingClientRect();
    Object.assign(box.style, {left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px'}); }, true);
  document.addEventListener('click', async e => {
    if (!window.__wwPick || e.target === bar) return;
    e.preventDefault(); e.stopPropagation();
    const el = e.target, text = (el.innerText || el.textContent || '').trim().slice(0, 200);
    const res = await window.wwPick({selector: sel(el), text});
    bar.textContent = res; bar.style.background = res.startsWith('✓') ? '#28a745' : '#e5484d';
  }, true);
})();
"""


def _pick_result(url, kind):
    def cb(_source, data):
        sel_, text = (data or {}).get("selector", ""), (data or {}).get("text", "")
        price = parse_price(text) if kind == "product" else None
        if kind == "product" and price is None:
            return f"«{text[:40]}» no parece un precio: prueba a hacer clic justo encima del número"
        save_json(PICK_PATH, {"url": url, "selector": sel_, "text": text, "price": price, "t": now()})
        shown = money(price) if price is not None else f"«{text[:40]}»"
        return f"✓ Elegido: {shown}. Vuelve a WebWatch y pulsa Guardar (ya puedes cerrar esta ventana)"
    return cb


def start_bot_browser(url, pick=None):
    if not has_playwright():
        raise RuntimeError("Falta Playwright. Borra ~/Library/Application Support/WebWatch/.installed y vuelve a abrir WebWatch")
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError("Dirección no válida")
    log = open(LOG_PATH, "a")
    extra = ["--pick", pick] if pick in ("product", "change", "keyword") else []
    if extra:
        PICK_PATH.unlink(missing_ok=True)
    subprocess.Popen([venv_python(), str(BASE / "webwatch.py"), "browser", url] + extra, stdout=log, stderr=log,
                     start_new_session=True, cwd=str(DATA))

    def front():  # desde la app activa (la ventana de WebWatch) macOS sí deja pasar el foco a Chrome
        for _ in range(60):
            time.sleep(0.5)
            if bring_bot_chrome_front():
                time.sleep(2.5)  # al cargar la página Chrome puede quedarse detrás otra vez
                bring_bot_chrome_front()
                return
    threading.Thread(target=front, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server_version = "WebWatch"
    protocol_version = "HTTP/1.1"
    last_hit = time.time()

    def log_message(self, *a):
        pass

    def _host_ok(self):
        return self.headers.get("Host", "") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def _send(self, code, body, ctype="application/json", etag=None, headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache" if etag else "no-store")
        if etag:
            self.send_header("ETag", etag)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Handler.last_hit = time.time()
        if not self._host_ok():
            return self._send(403, {"error": "host"})
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, (BASE / "web" / "index.html").read_bytes(), "text/html")
        if path == "/api/ping":
            return self._send(200, {"ok": True, "app": "webwatch"})
        if path == "/api/state":
            tag = state_etag()
            if self.headers.get("If-None-Match") == tag:
                self.send_response(304)
                self.send_header("ETag", tag)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            return self._send(200, build_view(), etag=tag)
        if path.startswith("/api/icon/"):  # logo de cada web del radar (se guarda la primera vez)
            data = radar_icon(path.rsplit("/", 1)[-1])
            if not data:
                return self._send(404, {"error": "sin icono"})
            # el SVG viene de fuera: sin scripts aunque se abra directamente
            return self._send(200, data, "image/svg+xml" if data.lstrip()[:1] == b"<" else "image/png",
                              headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                                       "X-Content-Type-Options": "nosniff"})
        if path == "/api/pick":
            return self._send(200, load_json(PICK_PATH, {}))
        if path == "/api/progress":
            return self._send(200, dict(read_progress(), now=now()))
        if path == "/api/update":
            if "force=1" in self.path:
                return self._send(200, check_update(force=True))
            return self._send(200, update_status())
        self._send(404, {"error": "no encontrado"})

    def do_POST(self):
        Handler.last_hit = time.time()
        if not self._host_ok() or self.headers.get("X-WW") != "1":
            return self._send(403, {"error": "prohibido"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            self._send(200, self.route(self.path, body))
        except Busy:
            self._send(409, {"error": "Ya estoy revisando: mira el progreso arriba", "busy": True})
        except Blocked as e:
            self._send(400, {"error": str(e), "blocked": True})
        except (ValueError, RuntimeError) as e:
            self._send(400, {"error": str(e)})
        except requests.RequestException as e:
            if self.path == "/api/test":
                return self._send(400, {"error": friendly_error(e, "")})
            msg, tok = str(e), tg_token(load_config())
            if tok:
                msg = msg.replace(tok, "***")
            self._send(502, {"error": f"No se pudo conectar: {msg[:160]}"})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def route(self, path, b):
        cfg = load_config()
        if path == "/api/watch":
            w = clean_watch(b)
            old = find_watch(w["id"], cfg)
            if old and (old.get("url"), old.get("selector"), old.get("type")) != (w["url"], w["selector"], w["type"]):
                st = load_json(STATE_PATH, {})
                st.pop(w["id"], None)  # cambia lo que se vigila: nueva referencia
                save_json(STATE_PATH, st)
            if is_product(w):  # precios → Productos (si antes era una página, sale de config.json)
                cfg["watches"] = [x for x in cfg["watches"] if x["id"] != w["id"]]
                catalogo.save_watch(w)
            else:  # cambios y palabras → Páginas (si antes era un producto, sale del catálogo)
                if old and in_db(old):
                    catalogo.delete(w["id"])
                ws = cfg["watches"]
                idx = next((i for i, x in enumerate(ws) if x["id"] == w["id"]), None)
                if idx is None:
                    ws.append(w)
                else:
                    ws[idx] = w
            save_config(cfg)
            return {"ok": True, "id": w["id"]}
        if path == "/api/watch/delete":
            catalogo.delete(b.get("id"))
            cfg["watches"] = [w for w in cfg["watches"] if w["id"] != b.get("id")]
            save_config(cfg)
            return {"ok": True}
        if path == "/api/watch/toggle":
            if not catalogo.toggle(b.get("id")):
                for w in cfg["watches"]:
                    if w["id"] == b.get("id"):
                        w["enabled"] = not w.get("enabled", True)
                save_config(cfg)
            return {"ok": True}
        if path == "/api/watch/reset":
            st = load_json(STATE_PATH, {})
            st.pop(b.get("id"), None)
            save_json(STATE_PATH, st)
            return {"ok": True}
        if path == "/api/radar/run":  # «Buscar ahora»: todas las fuentes, en segundo plano
            if RADAR_RUN["on"]:
                return {"ok": True, "running": True}
            RADAR_RUN["on"] = True

            def work():
                try:
                    names = [n for n, *_ in tareas._jobs(tareas.ajustes.load())]
                    radar_run(force=names)
                finally:
                    RADAR_RUN["on"] = False
            threading.Thread(target=work, daemon=True).start()
            return {"ok": True, "running": True}
        if path == "/api/monitor/search":  # 🎯 buscar = añadir interés y buscarlo ya
            return tareas.monitor_search(b.get("q"))
        if path == "/api/monitor/act":  # 🎯 borrar / pausar / editar un interés, «No es esto» en un resultado
            return tareas.monitor_act(b)
        if path == "/api/product/act":
            return candidatos.act(int(b.get("id")), b.get("action"))
        if path == "/api/discover/act":  # ✨ Descubrir: vigilar / no me interesa / recuperar
            return tareas.discover_act(str(b.get("asin") or ""), b.get("action"))
        if path == "/api/discover/recheck":  # ✨ Descubrir: ¿está ya en Chollometro?
            return tareas.discover_recheck(str(b.get("asin") or ""))
        if path == "/api/run":
            return {"results": run_checks([b["id"]] if b.get("id") else None)}
        if path == "/api/test":
            w = clean_watch(b)
            f = Fetcher(cfg["defaults"])
            try:
                r = check(w, {}, f)
            finally:
                f.close()
            out = {k: r.get(k) for k in ("value", "note", "title", "price", "currency", "available", "via")}
            out.update(store=store_of(w["url"]), url=w["url"])
            return out
        if path == "/api/settings":
            tg = b.get("telegram", {})
            tok = tg.get("token", "")
            if (tok and not tok.startswith(MASK)) or tok == "":
                if IS_MAC and keychain_set(tok.strip()):
                    cfg["telegram"].update(token="", keychain=bool(tok.strip()))
                else:
                    cfg["telegram"]["token"] = tok.strip()
            cfg["telegram"]["chat_id"] = str(tg.get("chat_id", "")).strip()
            cfg["telegram"]["enabled"] = bool(tg.get("enabled"))
            cfg["notify_desktop"] = bool(b.get("notify_desktop", True))
            if b.get("interval_hours"):
                cfg["interval_hours"] = max(0.25, float(b["interval_hours"]))
            if "csv" in b:
                cfg["csv"]["enabled"] = bool(b["csv"].get("enabled", True))
                if b["csv"].get("path"):
                    cfg["csv"]["path"] = b["csv"]["path"].strip()
                if b["csv"].get("delimiter") in (";", ","):
                    cfg["csv"]["delimiter"] = b["csv"]["delimiter"]
            if "quiet" in b:
                q = b["quiet"]
                hhmm = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
                if not (hhmm.match(q.get("from", "")) and hhmm.match(q.get("to", ""))):
                    raise ValueError("Las horas de silencio deben ir en formato HH:MM")
                cfg["quiet"] = {"enabled": bool(q.get("enabled")), "from": q["from"], "to": q["to"]}
            if "updates" in b:
                cfg["updates"] = {"auto_check": bool(b["updates"].get("auto_check", True))}
            save_config(cfg)
            return {"ok": True}
        if path == "/api/auto":
            cfg["paused"] = not bool(b.get("on"))
            save_config(cfg)
            if b.get("on") and IS_MAC and not agent_path(LABEL).exists():
                schedule_install()
            return {"ok": True}
        if path == "/api/login-item":
            login_item(b["mode"] if b.get("mode") in ("off", "menubar", "window") else bool(b.get("on")))
            return {"ok": True}
        if path == "/api/seen":
            save_json(UI_PATH, dict(load_json(UI_PATH, {}), seen=now()))
            return {"ok": True}
        if path == "/api/browser":
            start_bot_browser(b.get("url") or "https://www.amazon.es", pick=b.get("pick"))
            return {"ok": True}
        if path == "/api/export":
            return {"path": str(export_watches())}
        if path == "/api/import":
            f = choose_file_mac("Elige una exportación de WebWatch (.json)")
            if not f:
                return {"added": 0, "cancelled": True}
            added, total = import_watches(f)
            return {"added": added, "total": total}
        if path == "/api/pick/clear":
            PICK_PATH.unlink(missing_ok=True)
            return {"ok": True}
        if path == "/api/telegram/detect":
            tok = tg_token(cfg)
            if not tok:
                raise ValueError("Pega primero el token del bot")
            r = requests.get(f"https://api.telegram.org/bot{tok}/getUpdates", timeout=20).json()
            if not r.get("ok"):
                raise ValueError(f"Telegram: {r.get('description', 'token no válido')}")
            chats = {}
            for u in r.get("result", []):
                m = u.get("message") or u.get("channel_post")
                if m:
                    chats[m["chat"]["id"]] = m["chat"].get("first_name") or m["chat"].get("title", "")
            if not chats:
                raise ValueError("No veo mensajes: abre tu bot en Telegram, pulsa Iniciar, escríbele «hola» y repite.")
            cid, name = list(chats.items())[-1]
            cfg["telegram"].update(chat_id=str(cid), enabled=True)
            save_config(cfg)
            return {"chat_id": str(cid), "name": name}
        if path == "/api/telegram/test":
            telegram_send(cfg, "✅ WebWatch conectado: aquí recibirás tus alertas.")
            return {"ok": True}
        if path == "/api/notify/test":
            notify_desktop("WebWatch", "Así se verán tus avisos 👀 (pulsa para abrir la web)", "https://example.com", force=True)
            return {"ok": True}
        if path == "/api/update/install":
            if _UPD["state"] in ("downloading", "verifying", "restarting"):
                return {"ok": True}
            _upd("downloading", "Preparando la actualización…", 0)

            def work():
                try:
                    install_update()
                except Exception as e:  # noqa: BLE001  (queda en _UPD para el panel)
                    print("Actualización fallida:", e, flush=True)
            threading.Thread(target=work, daemon=True).start()
            return {"ok": True}
        if path == "/api/copy":  # portapapeles del Mac (la ventana de la app no siempre deja usar el del navegador)
            text = str(b.get("text") or "")[:20000]
            if not text:
                raise ValueError("Nada que copiar")
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=5)
            return {"ok": True}
        if path == "/api/open":
            what = b.get("what")
            if what == "csv":
                open_path(csv_path(cfg) if csv_path(cfg).exists() else DATA)
            elif what == "folder":
                open_path(DATA)
            elif what == "log":
                LOG_PATH.touch()
                open_path(LOG_PATH)
            elif what == "shot" and b.get("name") and (SHOTS_DIR / Path(b["name"]).name).exists():
                open_path(SHOTS_DIR / Path(b["name"]).name)
            elif what == "url" and urlparse(b.get("url", "")).scheme in ("http", "https"):
                open_path(b["url"])
            elif what == "preview" and urlparse(b.get("url", "")).scheme in ("http", "https"):
                if PREVIEW is None:  # panel abierto en el navegador: se abre allí
                    open_path(b["url"])
                    return {"ok": True, "preview": False}
                PREVIEW(b["url"])
                return {"ok": True, "preview": True}
            else:
                raise ValueError("No se puede abrir")
            return {"ok": True}
        raise ValueError("ruta desconocida")


def ping():
    try:
        return requests.get(f"http://127.0.0.1:{PORT}/api/ping", timeout=1,
                            proxies={"http": None, "https": None}).ok
    except requests.RequestException:
        return False


def serve_forever(idle=True):
    productos_listos()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    if idle:  # en modo navegador se apaga solo tras 20 min sin uso
        def idle_watch():
            while True:
                time.sleep(30)
                if time.time() - Handler.last_hit > 1200:
                    srv.shutdown()
                    return
        threading.Thread(target=idle_watch, daemon=True).start()
    srv.serve_forever()


# ================================================================ comandos
def cmd_ui(_):
    load_config()
    if not ping():
        log = open(LOG_PATH, "a")
        subprocess.Popen([sys.executable, str(BASE / "webwatch.py"), "serve"], stdout=log, stderr=log,
                         start_new_session=True, cwd=str(DATA))
        for _i in range(40):
            if ping():
                break
            time.sleep(0.25)
        else:
            sys.exit(f"No se pudo arrancar el panel. Mira {LOG_PATH}")
    webbrowser.open(f"http://127.0.0.1:{PORT}/")


PREVIEW = None  # la app de Mac pone aquí su ventana de vista previa
RADAR_RUN = {"on": False}
ICONS_DIR = DATA / "icons"


def radar_icon(site):
    """Logo (favicon.svg) de una web del radar, descargado una vez y guardado en icons/."""
    if not re.fullmatch(r"[a-z0-9_-]{2,30}", site or ""):
        return None
    path = ICONS_DIR / f"{site}.img"
    if path.exists():
        return path.read_bytes()
    try:
        base = ((tareas.ajustes.load().get("pepper") or {}).get("sites") or {}).get(site, {}).get("base")
        if not base:
            return None
        for rel in ("/favicon.svg?v=2", "/favicon.svg", "/apple-touch-icon.png"):
            r = requests.get(base.rstrip("/") + rel, headers=HTTP_HEADERS, timeout=10)
            ctype = r.headers.get("Content-Type", "")
            if r.ok and ("svg" in ctype or "png" in ctype) and len(r.content) < 300_000:
                ICONS_DIR.mkdir(parents=True, exist_ok=True)
                path.write_bytes(r.content)
                return r.content
    except (requests.RequestException, OSError, ValueError):
        pass
    return None


def radar_due():
    try:
        return tareas.has_due()
    except Exception as e:  # noqa: BLE001  (un radar.yaml roto no debe parar las revisiones)
        print(f"[{now()}] Radar: {e}", flush=True)
        return False


def radar_run(force=None):
    try:
        productos_listos()
        return tareas.run_due(force=force)
    except Exception as e:  # noqa: BLE001
        print(f"[{now()}] Radar: {type(e).__name__}: {e}", flush=True)
        return {"error": str(e)}


def cmd_tick(_):
    cfg = load_config()
    if cfg.get("paused"):
        return
    ids = due_ids(cfg)
    radar = radar_due()
    if not ids and not radar:
        return
    if not online():
        print(f"[{now()}] Sin conexión; lo intento en la próxima vuelta", flush=True)
        return
    if ids:
        try:
            run_checks(ids)
        except Busy:
            pass
    if radar:  # descubrimiento de productos (Pepper…): después de las revisiones, nunca a la vez
        radar_run()


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def bring_bot_chrome_front():
    """Trae al frente la ventana del navegador del bot (Chrome no lo hace solo al lanzarlo Playwright)."""
    try:
        out = subprocess.run(["pgrep", "-f", f"--user-data-dir={PROFILE_DIR}"], capture_output=True, text=True).stdout
        cmdline = lambda p: subprocess.run(["ps", "-o", "command=", "-p", p], capture_output=True, text=True).stdout  # noqa: E731
        main_pid = next((int(p) for p in out.split() if "--type=" not in cmdline(p)), None)
        if not main_pid:
            return False
        from AppKit import NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(main_pid)
        if app is None:
            return False
        app.unhide()
        return bool(app.activateWithOptions_(1 << 1))  # NSApplicationActivateIgnoringOtherApps
    except Exception as e:  # noqa: BLE001
        print("No pude traer al frente el navegador del bot:", e, flush=True)
        return False


def cmd_browser(args):
    from playwright.sync_api import sync_playwright
    # ¿Ya hay uno abierto? Se trae al frente en vez de lanzar otro que se quedaría esperando.
    try:
        old = int(BOT_PID.read_text().strip())
    except (OSError, ValueError):
        old = 0
    if old and old != os.getpid() and _pid_alive(old):
        bring_bot_chrome_front()
        return
    BOT_PID.write_text(str(os.getpid()))
    lock = open(BROWSER_LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        notify_desktop("WebWatch", "Hay una revisión en curso: abro el navegador del bot en cuanto termine.")
        fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        _bot_browser_session(sync_playwright, args.url, getattr(args, "pick", None))
    finally:
        BOT_PID.unlink(missing_ok=True)
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    recheck_blocked(args.url)


def _bot_browser_session(sync_playwright, url, pick=None):
    with sync_playwright() as pw:
        ctx = launch_ctx(pw, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if pick:
            page.expose_binding("wwPick", _pick_result(url, pick))
            page.add_init_script(PICK_JS)
        bring_bot_chrome_front()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:  # noqa: BLE001  (la ventana sigue abierta para que el usuario actúe)
            print("Navegador del bot: la página tarda en cargar:", str(e).splitlines()[0], flush=True)
        bring_bot_chrome_front()
        while True:
            try:
                if not ctx.pages:
                    break
                ctx.pages[0].wait_for_timeout(700)
            except Exception:  # noqa: BLE001
                break
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass


def recheck_blocked(url):
    """Tras resolver el captcha, el permiso dura poco: revisa ya las webs bloqueadas de esa tienda."""
    store, host = store_of(url), urlparse(url).netloc
    state = load_json(STATE_PATH, {})
    ids = [w["id"] for w in all_watches()
           if state.get(w["id"], {}).get("blocked")
           and ((store and store_of(w["url"]) == store) or urlparse(w["url"]).netloc == host)]
    if not ids:
        return
    print(f"[{now()}] Navegador del bot cerrado: reviso {len(ids)} web(s) que tenían captcha", flush=True)
    try:
        run_checks(ids)
    except Busy:
        pass


def main():
    ap = argparse.ArgumentParser(description="WebWatch")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("ui").set_defaults(f=cmd_ui)
    sub.add_parser("serve").set_defaults(f=lambda a: serve_forever(True))
    r = sub.add_parser("run")
    r.add_argument("--id")
    r.set_defaults(f=lambda a: run_checks([a.id] if a.id else None))
    sub.add_parser("tick").set_defaults(f=cmd_tick)
    sub.add_parser("install").set_defaults(f=lambda a: (schedule_install(), print("Revisión automática activada")))
    sub.add_parser("uninstall").set_defaults(f=lambda a: (schedule_uninstall(), print("Revisión automática quitada")))
    li = sub.add_parser("login-item")
    li.add_argument("state", choices=["on", "off", "menubar", "window"])
    li.set_defaults(f=lambda a: login_item(a.state))
    b = sub.add_parser("browser")
    b.add_argument("url")
    b.add_argument("--pick", choices=["product", "change", "keyword"])
    b.set_defaults(f=cmd_browser)
    rd = sub.add_parser("radar", help="ejecuta ya las tareas del radar (todas o --job pepper:mydealz…)")
    rd.add_argument("--job", action="append")
    rd.set_defaults(f=lambda a: print(radar_run(force=a.job or [n for n, *_ in tareas._jobs(tareas.ajustes.load())])))
    mg = sub.add_parser("migrate", help="pasa los vigilantes de precio a Productos (o --revert para deshacerlo)")
    mg.add_argument("--revert", action="store_true")
    mg.set_defaults(f=lambda a: print(migracion.revert() if a.revert else migracion.migrate()))
    args = ap.parse_args()
    (args.f if args.cmd else cmd_ui)(args)


if __name__ == "__main__":
    main()

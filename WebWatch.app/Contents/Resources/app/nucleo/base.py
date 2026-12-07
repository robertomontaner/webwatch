"""Núcleo: rutas, constantes y utilidades comunes (precios, tiendas, progreso)."""
import csv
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
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
try:
    import lxml  # noqa: F401  (5-10x más rápido leyendo HTML)
    PARSER = "lxml"
except ImportError:
    PARSER = "html.parser"


BASE = Path(__file__).resolve().parent.parent  # carpeta app/
VERSION = (BASE / "VERSION").read_text().strip() if (BASE / "VERSION").exists() else "2.1"
DATA = Path(os.environ.get("WEBWATCH_DATA") or (BASE.parent if BASE.name == "app" else BASE))
CONFIG_PATH = DATA / "config.json"
STATE_PATH = DATA / "state.json"
HISTORY_PATH = DATA / "history.json"
UI_PATH = DATA / "ui.json"
LOG_PATH = DATA / "webwatch.log"
PROFILE_DIR = DATA / "browser-profile"
RUN_LOCK = DATA / ".run.lock"
PROGRESS_PATH = DATA / "progress.json"
NOTIFY_QUEUE = DATA / "notify-queue.jsonl"
APP_LOCK = DATA / ".app.lock"
SHOTS_DIR = DATA / "capturas"
PICK_PATH = DATA / "pick.json"
BROWSER_LOCK = DATA / ".browser.lock"
BOT_PID = DATA / ".bot-browser.pid"
APP_PATH_FILE = DATA / "app_path.txt"
LABEL = "com.webwatch.bot"
LABEL_MENUBAR = "com.webwatch.menubar"
LA_DIR = Path.home() / "Library" / "LaunchAgents"
PORT = 8750
TICK_SECONDS = 600
IS_MAC = platform.system() == "Darwin"
BLOCK_RETRY_HOURS = 6  # con captcha no insiste: cada intento empeora la «reputación» ante la tienda


def _chrome_major():
    """Versión real de Chrome instalado: el user agent debe coincidir con la que anuncia el propio navegador
    (sec-ch-ua). Si no coincide, las tiendas lo ven como bot y piden captcha aunque ya lo resolvieras."""
    for app in ("/Applications/Google Chrome.app", str(Path.home() / "Applications/Google Chrome.app")):
        try:
            with open(f"{app}/Contents/Info.plist", "rb") as f:
                return str(plistlib.load(f)["CFBundleShortVersionString"]).split(".")[0]
        except Exception:  # noqa: BLE001
            continue
    return "142"


CHROME_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
             f"(KHTML, like Gecko) Chrome/{_chrome_major()}.0.0.0 Safari/537.36")
HTTP_HEADERS = {
    "User-Agent": CHROME_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    "Upgrade-Insecure-Requests": "1",
    "Cache-Control": "no-cache",
}
ALI_COOKIE = "site=esp&c_tp=EUR&region=ES&b_locale=es_ES"
STORE_NAMES = {"amazon": "Amazon", "aliexpress": "AliExpress"}


# ================================================================ utilidades
def _copy(v):
    return json.loads(json.dumps(v))


def _merge(dst, src):
    for k, v in src.items():
        if k not in dst:
            dst[k] = _copy(v)
        elif isinstance(v, dict) and isinstance(dst[k], dict):
            _merge(dst[k], v)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def save_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ts(t):
    return datetime.strptime(t, "%Y-%m-%d %H:%M:%S").timestamp()


def fmt_ts(x):
    return datetime.fromtimestamp(x).strftime("%Y-%m-%d %H:%M:%S")


def norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def data_path(p, default):
    p = Path(os.path.expanduser(p or default))
    return p if p.is_absolute() else DATA / p


def has_playwright():
    return importlib.util.find_spec("playwright") is not None


def online():
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53), ("apple.com", 443)):
        try:
            socket.create_connection((host, port), timeout=3).close()
            return True
        except OSError:
            continue
    return False


def money(p, cur=None):
    if p is None:
        return "—"
    s = f"{p:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    sym = {"EUR": "€", "USD": "$", "GBP": "£"}.get(cur or "EUR", cur or "")
    return f"{s} {sym}".strip()


def parse_price(text):
    """'1.299,95 €' -> 1299.95 ; '$1,299.95' -> 1299.95 ; '49,90' -> 49.9"""
    m = re.search(r"\d[\d.,\s  ]*", text or "")
    if not m:
        return None
    s = re.sub(r"[\s  ]", "", m.group(0)).rstrip(".,")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(",", "") + "." + tail if len(tail) <= 2 else s.replace(",", "")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.rpartition(".")[2]) == 3):
        s = s.replace(".", "")
    try:
        v = float(s)
        return v if v > 0 else None
    except ValueError:
        return None


def guess_currency(text):
    t = text or ""
    for sym, code in (("€", "EUR"), ("EUR", "EUR"), ("£", "GBP"), ("US $", "USD"), ("US$", "USD"), ("$", "USD")):
        if sym in t:
            return code
    return None


# ================================================================ tiendas
def store_of(url):
    h = urlparse(url or "").netloc.lower()
    if re.search(r"(^|\.)amazon\.", h) or h.endswith("amzn.eu") or h.endswith("amzn.to") or h.endswith("a.co"):
        return "amazon"
    if "aliexpress." in h:
        return "aliexpress"
    return None


def canonical_url(url):
    st = store_of(url)
    host = urlparse(url).netloc
    if st == "amazon":
        m = re.search(r"/(?:dp|gp/product|gp/aw/d|exec/obidos/ASIN)/([A-Z0-9]{10})", url)
        if m and "amazon." in host:
            return f"https://{host}/dp/{m.group(1)}"
    if st == "aliexpress":
        m = re.search(r"/item/(\d+)\.html", url)
        if m:
            return f"https://{host}/item/{m.group(1)}.html"
    return url


# ================================================================ progreso (lo que está haciendo ahora)
_PROGRESS = {}


def progress(**kw):
    """Guarda el paso actual de la revisión para que el panel y el menú lo enseñen en vivo."""
    _PROGRESS.update(kw, t=now(), pid=os.getpid())
    try:
        tmp = PROGRESS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_PROGRESS, ensure_ascii=False))
        tmp.replace(PROGRESS_PATH)
    except OSError:
        pass


def step(text):
    if _PROGRESS.get("running"):
        progress(step=text)


def read_progress():
    p = load_json(PROGRESS_PATH, {})
    if p.get("running"):
        try:
            os.kill(int(p.get("pid", 0)), 0)
        except (OSError, ValueError):
            p["running"] = False  # el proceso murió a medias
    return p

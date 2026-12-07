"""Núcleo: configuración general, Llavero y frecuencias (cuándo le toca a cada vigilante)."""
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
from .base import *  # noqa: F401,F403
from .base import _copy, _merge  # noqa: F401


DEFAULT_CONFIG = {
    "interval_hours": 4,
    "paused": False,
    "defaults": {"timeout": 30, "pause_seconds": 3, "alert_after_errors": 3},
    "notify_desktop": True,
    "telegram": {"enabled": False, "token": "", "chat_id": ""},
    "quiet": {"enabled": False, "from": "23:00", "to": "08:00"},
    "updates": {"auto_check": True},
    "csv": {"enabled": True, "path": "observaciones.csv", "delimiter": ";"},
    "watches": [
        {"id": "obra0001", "name": "Obra piso Greenquart", "url": "https://greenquart.com/estado-obra.php",
         "type": "change", "selector": "", "ignore": [], "render": "auto", "interval": None, "enabled": True}
    ],
}


def load_config():
    DATA.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        save_json(CONFIG_PATH, DEFAULT_CONFIG)
    cfg = load_json(CONFIG_PATH, None) or _copy(DEFAULT_CONFIG)
    _merge(cfg, DEFAULT_CONFIG)
    dirty = cfg.pop("excel", None) is not None
    tok = cfg["telegram"].get("token", "")
    if IS_MAC and tok and keychain_set(tok):  # el token ya no se guarda en texto plano
        cfg["telegram"]["token"] = ""
        cfg["telegram"]["keychain"] = True
        dirty = True
    if dirty:
        save_json(CONFIG_PATH, cfg)
    for w in cfg["watches"]:
        if w.get("type") == "price":  # versión 1
            w["type"] = "product"
        w.setdefault("render", "auto")
        if w["render"] == "http" and store_of(w.get("url", "")):
            w["render"] = "auto"
    return cfg


KC_SERVICE, KC_ACCOUNT = "WebWatch", "telegram-bot-token"


def keychain_set(secret):
    if not IS_MAC:
        return False
    _KC["t"] = 0
    if not secret:
        subprocess.run(["security", "delete-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT],
                       capture_output=True)
        return True
    r = subprocess.run(["security", "add-generic-password", "-U", "-s", KC_SERVICE, "-a", KC_ACCOUNT,
                        "-l", "WebWatch · bot de Telegram", "-w", secret], capture_output=True)
    return r.returncode == 0


_KC = {"t": 0, "v": ""}


def keychain_get():
    if not IS_MAC:
        return ""
    if time.time() - _KC["t"] < 60:
        return _KC["v"]
    r = subprocess.run(["security", "find-generic-password", "-s", KC_SERVICE, "-a", KC_ACCOUNT, "-w"],
                       capture_output=True, text=True)
    _KC.update(t=time.time(), v=r.stdout.strip() if r.returncode == 0 else "")
    return _KC["v"]


def tg_token(cfg):
    tg = cfg.get("telegram", {})
    return tg.get("token") or (keychain_get() if tg.get("keychain") else "")


def save_config(cfg):
    save_json(CONFIG_PATH, cfg)


def csv_path(cfg):
    return data_path(cfg["csv"].get("path"), "observaciones.csv")


STORE_MIN_HOURS = 2  # Amazon/AliExpress: más a menudo dispara captchas a diario


def in_quiet(cfg, at=None):
    q = cfg.get("quiet") or {}
    if not q.get("enabled"):
        return False
    cur = (at or datetime.now()).strftime("%H:%M")
    a, b = q.get("from", "23:00"), q.get("to", "08:00")
    return (a <= cur < b) if a <= b else (cur >= a or cur < b)


def interval_of(w, cfg):
    h = float(w.get("interval") or cfg.get("interval_hours") or 4)
    if store_of(w.get("url", "")):
        h = max(h, STORE_MIN_HOURS)
    return h * 3600


def _jitter(w, st):
    """Variación estable (misma para is_due y para «próxima revisión») a partir de la web y su última
    revisión. Tiendas: +0-25 % (nunca por debajo del mínimo), resto ±10 %. Así no revisa siempre a la
    misma hora exacta, que es un patrón muy de bot."""
    seed = f"{w.get('id')}|{(st.get('last') or {}).get('t', '')}".encode()
    r = int(hashlib.sha256(seed).hexdigest()[:8], 16) / 0xFFFFFFFF
    return 1 + 0.25 * r if store_of(w.get("url", "")) else 0.9 + 0.2 * r


def retry_interval(w, st, cfg):
    iv = interval_of(w, cfg)
    if st.get("blocked"):
        iv = max(iv, BLOCK_RETRY_HOURS * 3600)  # captcha: no insistir hasta que lo resuelvas
    elif st.get("errors"):
        iv = min(iv, 1800)  # otro fallo: reintenta en 30 min
    return iv * _jitter(w, st)


def is_due(w, st, cfg):
    last = (st.get("last") or {}).get("t")
    if not last:
        return True
    return time.time() - ts(last) >= retry_interval(w, st, cfg) - 60

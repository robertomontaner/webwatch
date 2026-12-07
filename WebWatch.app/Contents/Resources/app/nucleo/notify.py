"""Núcleo: avisos (notificación del Mac, Telegram) y CSV de observaciones."""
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
from .config import *  # noqa: F401,F403


# ================================================================ avisos y registros
def app_running():
    """¿Está abierta la app (ventana o barra de menús)? Tiene el candado .app.lock."""
    try:
        with open(APP_LOCK, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
            return False
    except OSError:
        return True


def notify_desktop(title, message, url=None, force=False):
    if not force and in_quiet(load_config()):
        print(f"[silencio] {title}: {message}", flush=True)
        return
    if IS_MAC and app_running():  # la app las enseña como notificaciones nativas (clic = abre la web)
        try:
            with open(NOTIFY_QUEUE, "a") as f:
                f.write(json.dumps({"title": title, "message": message[:300], "url": url}, ensure_ascii=False) + "\n")
            return
        except OSError:
            pass
    notify_legacy(title, message, url)


def notify_legacy(title, message, url=None):
    try:
        if IS_MAC:
            tn = shutil.which("terminal-notifier") or next(
                (p for p in ("/opt/homebrew/bin/terminal-notifier", "/usr/local/bin/terminal-notifier")
                 if os.path.exists(p)), None)
            if tn:  # notificación clicable que abre la web
                subprocess.run([tn, "-title", title, "-message", message[:220], "-sound", "Glass",
                                "-group", "webwatch"] + (["-open", url] if url else []), check=False, timeout=10)
                return
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            subprocess.run(["osascript", "-e", f'display notification "{esc(message[:220])}" '
                                               f'with title "{esc(title)}" sound name "Glass"'],
                           check=False, timeout=10)
        else:
            subprocess.run(["notify-send", title, message[:220]], check=False, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        print(f"[notificación] {title}: {message}")


def telegram_send(cfg, text, photo=None, silent=False):
    tg, tok = cfg.get("telegram", {}), tg_token(cfg)
    if not tok or not tg.get("chat_id"):
        raise RuntimeError("Falta el token o el chat ID de Telegram")
    data = {"chat_id": tg["chat_id"], "text": text[:4000], "disable_web_page_preview": "true"}
    if silent or in_quiet(cfg):
        data["disable_notification"] = "true"  # horas de silencio: llega sin sonar
    if photo and Path(photo).exists():
        with open(photo, "rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{tok}/sendPhoto", timeout=40,
                              data={"chat_id": tg["chat_id"], "caption": text[:1000],
                                    "disable_notification": data.get("disable_notification", "false")},
                              files={"photo": f})
    else:
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=20)
    if not r.ok:
        try:
            desc = r.json().get("description", r.text)
        except ValueError:
            desc = r.text
        raise RuntimeError(f"Telegram: {desc[:150]}")


def notify_telegram(cfg, text, photo=None):
    if cfg.get("telegram", {}).get("enabled"):
        try:
            telegram_send(cfg, text, photo=photo)
        except Exception as e:  # noqa: BLE001
            print("Telegram error:", e)


CSV_HEAD = ["fecha", "web", "tipo", "estado", "valor", "precio", "moneda", "disponible", "titulo",
            "nota", "detalle", "via", "url"]


def log_csv(cfg, res):
    c = cfg["csv"]
    if not c.get("enabled", True):
        return
    path = csv_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    delim = c.get("delimiter") or ";"
    price = res.get("price")
    price = "" if price is None else (f"{price:.2f}".replace(".", ",") if delim == ";" else f"{price:.2f}")
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        w = csv.writer(f, delimiter=delim)
        if new:
            w.writerow(CSV_HEAD)
        w.writerow([res["t"], res["name"], res["type"], res["status"], res.get("value", ""), price,
                    res.get("currency") or "", {True: "si", False: "no"}.get(res.get("available"), ""),
                    res.get("title") or "", res.get("note", ""), (res.get("detail") or "").replace("\n", " | "),
                    res.get("via", ""), res["url"]])

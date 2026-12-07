"""Traductor de macOS, sin conexión (framework Translation, macOS 26 o posterior).

Lo hace un ayudante pequeño en Swift (nucleo/traducir.swift). El .dmg lo trae ya compilado en bin/traducir; si no
está (instalación desde el repo) y hay compilador de Swift, se compila una vez en la carpeta de datos. Usa los
idiomas descargados en Ajustes del Sistema → General → Idioma y región → Idiomas de traducción.
Si no se puede, devuelve None y quien lo llama usa su plan B.
"""
import json
import shutil
import subprocess
import time

from nucleo.base import BASE, DATA

SRC = BASE / "nucleo" / "traducir.swift"
BUNDLED = BASE / "bin" / "traducir"
LOCAL = DATA / "bin" / "traducir"
FAIL = DATA / "bin" / ".traducir-fallo"
HELP = "Ajustes del Sistema → General → Idioma y región → Idiomas de traducción"
_cache = {}


def binary():
    for b in (BUNDLED, LOCAL):
        if b.exists():
            return b
    if FAIL.exists() and time.time() - FAIL.stat().st_mtime < 7 * 86400:
        return None  # ya falló hace poco: no reintentar en cada búsqueda
    swiftc = shutil.which("swiftc")
    if not swiftc or not SRC.exists():
        return None
    LOCAL.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run([swiftc, "-parse-as-library", "-O", str(SRC), "-o", str(LOCAL)],
                           capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        FAIL.write_text(str(e))
        return None
    if r.returncode != 0 or not LOCAL.exists():
        FAIL.write_text(r.stderr[-2000:])
        return None
    return LOCAL


def translate(text, src, dst, timeout=20):
    """Devuelve (texto, estado). estado: ok | sin_descargar | no_disponible."""
    text = (text or "").strip()
    if not text:
        return None, "no_disponible"
    key = (text, src, dst)
    if key in _cache:
        return _cache[key]
    b = binary()
    if b is None:
        return None, "no_disponible"
    try:
        r = subprocess.run([str(b), src, dst, text], capture_output=True, text=True, timeout=timeout)
        d = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return None, "no_disponible"
    if d.get("ok") and d.get("text"):
        res = (d["text"].strip(), "ok")
    else:
        res = (None, "sin_descargar" if d.get("status") == "supported" else "no_disponible")
    _cache[key] = res
    return res

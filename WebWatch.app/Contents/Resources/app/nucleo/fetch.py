"""Núcleo: descarga de páginas (HTTP y navegador del bot), captchas y lectura de productos."""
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
from .base import _PROGRESS  # noqa: F401


class Blocked(Exception):
    pass


class Busy(Exception):
    pass


BLOCK_SIGNS = {
    "amazon": ["validateCaptcha", "captchacharacters", "api-services-support@amazon.com",
               "Introduce los caracteres que ves", "Enter the characters you see below"],
    "aliexpress": ["_____tmd_____", "baxia-punish", "nc_1_n1z", "x5secdata", "Slide to verify"],
}


def detect_block(html, store):
    for s in BLOCK_SIGNS.get(store or "", []):
        if s in html:
            raise Blocked(f"{STORE_NAMES[store]} pide verificar que eres humano (captcha). "
                          "Ábrela una vez en el navegador del bot y resuélvelo.")


AMZ_PRICE = [
    "#corePrice_feature_div .a-price .a-offscreen", "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen",
    "#apex_desktop .a-price .a-offscreen", "#tp_price_block_total_price_ww .a-offscreen",
    "#priceblock_dealprice", "#priceblock_ourprice", "#priceblock_saleprice", "#price_inside_buybox",
    "#newBuyBoxPrice", "#kindle-price", ".a-price .a-offscreen",
]
ALI_PRICE = [
    "[class*='price-default--current']", "[class*='price--currentPriceText']", ".product-price-current",
    "[class*='product-price-current']", "[class*='uniform-banner-box-price']", "[class*='price--current']",
]
ALI_RX_TEXT = [r'"formatedActivityPrice"\s*:\s*"([^"]+)"', r'"formatedPrice"\s*:\s*"([^"]+)"']
ALI_RX_NUM = [r'"minActivityAmount"\s*:\s*\{[^{}]*?"value"\s*:\s*([\d.]+)',
              r'"minAmount"\s*:\s*\{[^{}]*?"value"\s*:\s*([\d.]+)']
WAIT_SEL = {
    "amazon": "#productTitle, form[action*='validateCaptcha'], #captchacharacters",
    "aliexpress": ", ".join(ALI_PRICE + ["[data-pl='product-title']", "iframe[src*='punish']"]),
}


def _ld_nodes(data):
    if isinstance(data, list):
        for x in data:
            yield from _ld_nodes(x)
    elif isinstance(data, dict):
        yield data
        for k in ("@graph", "mainEntity", "hasVariant"):
            if k in data:
                yield from _ld_nodes(data[k])


def _is_product(node):
    t = node.get("@type")
    t = t if isinstance(t, list) else [t]
    return any(str(x).lower() in ("product", "productgroup", "book", "individualproduct", "vehicle") for x in t)


def first_price(soup, selectors):
    for sel in selectors:
        for el in soup.select(sel)[:3]:
            txt = el.get("content") or el.get("value") or el.get_text(" ")
            p = parse_price(txt)
            if p:
                return p, txt
    return None, None


def extract_product(html, url="", store=None, selector=""):
    soup = BeautifulSoup(html, PARSER)
    info = {"title": None, "price": None, "currency": None, "available": None}

    if store == "amazon":
        t = soup.select_one("#productTitle")
        if t:
            info["title"] = norm(t.get_text())
        p, txt = first_price(soup, AMZ_PRICE)
        if p is None:
            w, f = soup.select_one(".a-price .a-price-whole"), soup.select_one(".a-price .a-price-fraction")
            if w:
                txt = norm(w.get_text()).rstrip(".,") + "," + (norm(f.get_text()) if f else "00")
                p = parse_price(txt)
        if p:
            sym = soup.select_one(".a-price-symbol")
            info["price"] = p
            info["currency"] = guess_currency(txt) or guess_currency(sym.get_text() if sym else "")
        av = soup.select_one("#availability")
        if soup.select_one("#outOfStock"):
            info["available"] = False
        elif av:
            a = av.get_text(" ").lower()
            if any(k in a for k in ("no disponible", "unavailable", "agotado", "sin stock", "out of stock")):
                info["available"] = False
            elif any(k in a for k in ("en stock", "in stock", "disponible", "quedan", "only", "envío")):
                info["available"] = True
        if info["available"] is None and soup.select_one("#add-to-cart-button"):
            info["available"] = True

    if store == "aliexpress":
        t = soup.select_one("[data-pl='product-title']") or soup.select_one("h1")
        if t:
            info["title"] = norm(t.get_text())
        p, txt = first_price(soup, ALI_PRICE)
        if p is None:
            for rx in ALI_RX_TEXT:
                m = re.search(rx, html)
                if m and parse_price(m.group(1)):
                    p, txt = parse_price(m.group(1)), m.group(1)
                    break
        if p is None:
            for rx in ALI_RX_NUM:
                m = re.search(rx, html)
                if m:
                    p, txt = float(m.group(1)), ""
                    break
        if p:
            info["price"], info["currency"] = p, guess_currency(txt) or "EUR"
        m = re.search(r'"totalAvailQuantity"\s*:\s*(\d+)', html)
        if m:
            info["available"] = int(m.group(1)) > 0

    # Datos estructurados (sirven para la mayoría de tiendas)
    for s in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(s.string or s.get_text() or "")
        except ValueError:
            continue
        for node in _ld_nodes(data):
            if not _is_product(node):
                continue
            info["title"] = info["title"] or node.get("name")
            offers = node.get("offers")
            if isinstance(offers, list):
                offers = offers[0] if offers else None
            if not isinstance(offers, dict):
                continue
            raw = offers.get("price", offers.get("lowPrice"))
            if raw is None and isinstance(offers.get("priceSpecification"), dict):
                raw = offers["priceSpecification"].get("price")
            try:
                p = float(raw) if raw not in (None, "") else None
            except (TypeError, ValueError):
                p = parse_price(str(raw))
            if p and info["price"] is None:
                info["price"], info["currency"] = p, offers.get("priceCurrency") or info["currency"]
            av = str(offers.get("availability", ""))
            if av and info["available"] is None:
                info["available"] = not any(x in av for x in ("OutOfStock", "SoldOut", "Discontinued"))

    if info["price"] is None:
        p, txt = first_price(soup, ['meta[property="product:price:amount"]', 'meta[property="og:price:amount"]',
                                    '[itemprop="price"]'])
        if p:
            cur = soup.select_one('meta[property="product:price:currency"], meta[property="og:price:currency"], '
                                  '[itemprop="priceCurrency"]')
            info["price"] = p
            info["currency"] = (cur.get("content") if cur else None) or guess_currency(txt)

    if selector:
        els = soup.select(selector)
        if not els:
            raise RuntimeError(f"El selector «{selector}» no encuentra nada en la página")
        txt = norm(els[0].get("content") or els[0].get_text(" "))
        p = parse_price(txt)
        if p is None:
            raise RuntimeError(f"El selector encuentra «{txt[:60]}», pero no parece un precio")
        info["price"], info["currency"] = p, guess_currency(txt) or info["currency"]

    if not info["title"]:
        og = soup.select_one('meta[property="og:title"]')
        info["title"] = (og.get("content") if og else None) or (soup.title.get_text() if soup.title else None)
    info["title"] = norm(info["title"])[:160] or None
    return info


def friendly_error(e, url):
    host = urlparse(url).netloc.replace("www.", "") or "la web"
    if isinstance(e, requests.Timeout):
        return f"{host} tardó demasiado en responder"
    if isinstance(e, requests.ConnectionError):
        return f"No se pudo conectar con {host} (¿sin internet o la web está caída?)"
    if isinstance(e, requests.HTTPError) and e.response is not None:
        code = e.response.status_code
        return {404: "La página ya no existe (error 404)", 403: f"{host} no deja entrar al bot (error 403)",
                401: "La página pide usuario y contraseña", 429: f"{host} pide ir más despacio (error 429)"}.get(
            code, f"{host} respondió con error {code}")
    msg = str(e)
    if type(e).__name__ == "TimeoutError" or "Timeout" in msg.split("\n")[0]:
        return f"{host} tardó demasiado en cargar en el navegador del bot"
    return msg.split("\nCall log:")[0]


# ================================================================ descarga
def _chrome_bin():
    for app in ("/Applications/Google Chrome.app", str(Path.home() / "Applications/Google Chrome.app")):
        b = f"{app}/Contents/MacOS/Google Chrome"
        if os.access(b, os.X_OK):
            return b
    return None


def _spawn_disclaimed(argv):
    """Lanza un proceso que macOS trata como «responsable de sí mismo» (como si lo abrieras desde el Dock).
    Sin esto, cuando Chrome toca su propio .app al arrancar (limpieza tras actualizarse), macOS culpa a quien
    lo lanzó y sale «Se ha impedido que python3.12 / WebWatch pueda modificar apps de tu Mac»."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    attr, fa, pid = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int(0)
    libc.posix_spawnattr_init(ctypes.byref(attr))
    libc.posix_spawn_file_actions_init(ctypes.byref(fa))
    try:
        libc.responsibility_spawnattrs_setdisclaim(ctypes.byref(attr), 1)
        for fd in (0, 1, 2):
            libc.posix_spawn_file_actions_addopen(ctypes.byref(fa), fd, b"/dev/null", os.O_RDWR, 0)
        cargv = (ctypes.c_char_p * (len(argv) + 1))(*[a.encode() for a in argv], None)
        env = [f"{k}={v}".encode() for k, v in os.environ.items()]
        cenv = (ctypes.c_char_p * (len(env) + 1))(*env, None)
        rc = libc.posix_spawn(ctypes.byref(pid), argv[0].encode(), ctypes.byref(fa), ctypes.byref(attr), cargv, cenv)
        if rc:
            raise OSError(rc, os.strerror(rc))
        return pid.value
    finally:
        libc.posix_spawn_file_actions_destroy(ctypes.byref(fa))
        libc.posix_spawnattr_destroy(ctypes.byref(attr))


def _launch_chrome_cdp(pw, headless):
    """Chrome real lanzado por nosotros (descolgado) y Playwright conectado por CDP."""
    binp = _chrome_bin()
    if not binp or platform.system() != "Darwin":
        return None
    _kill_leftover_chrome()
    port_file = PROFILE_DIR / "DevToolsActivePort"
    port_file.unlink(missing_ok=True)
    args = [binp, f"--user-data-dir={PROFILE_DIR}", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
            "--no-first-run", "--no-default-browser-check", "--use-mock-keychain", "--password-store=basic",
            "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding", "--disable-blink-features=AutomationControlled", "--lang=es-ES", "--accept-lang=es-ES,es;q=0.9,en;q=0.8"]
    if headless:
        args += ["--headless=new", f"--user-agent={CHROME_UA}", "--window-size=1366,900", "--hide-scrollbars",
                 "--mute-audio"]
    args.append("about:blank")
    pid = _spawn_disclaimed(args)
    import atexit
    atexit.register(_kill_tree, pid)  # si Python sale a medias, que no quede Chrome suelto
    port = None
    for _ in range(150):  # hasta 15 s
        try:
            port = int(port_file.read_text().split()[0])
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    try:
        if not port:
            raise RuntimeError("Chrome no abrió el puerto de control")
        browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=20000)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
    except Exception:
        _kill_tree(pid)
        raise

    def close():
        try:
            browser.close()
        except Exception:  # noqa: BLE001
            pass
        _kill_tree(pid)
    ctx.close = close  # el resto del código cierra con ctx.close() como antes
    return ctx


def _kill_leftover_chrome():
    """Chrome del bot que quedó abierto de una ejecución que murió (no tiene a Playwright como padre)."""
    key = f"--user-data-dir={PROFILE_DIR} "
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    except Exception:  # noqa: BLE001
        return
    pids = [int(l.split(None, 1)[0]) for l in out.splitlines()
            if key in l + " " and "--type=" not in l and "Google Chrome" in l]
    for p in pids:
        try:
            os.kill(p, 15)
        except OSError:
            pass
    for _ in range(50):
        alive = []
        for p in pids:
            try:
                os.kill(p, 0)
                alive.append(p)
            except OSError:
                pass
        if not alive:
            return
        time.sleep(0.1)
    for p in alive:
        try:
            os.kill(p, 9)
        except OSError:
            pass


def _kill_tree(pid):
    try:
        os.kill(pid, 15)
        for _ in range(30):
            time.sleep(0.1)
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
        os.kill(pid, 9)
        os.waitpid(pid, 0)
    except (OSError, ChildProcessError):
        pass


def launch_ctx(pw, headless):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        ctx = _launch_chrome_cdp(pw, headless)
        if ctx:
            ctx.add_cookies([{"name": "aep_usuc_f", "value": ALI_COOKIE, "domain": ".aliexpress.com", "path": "/"}])
            return ctx
    except Exception as e:  # noqa: BLE001
        print("Chrome descolgado no arrancó, uso el modo clásico:", str(e)[:160], flush=True)
    kw = {"headless": headless, "locale": "es-ES"}
    if headless:
        kw.update(user_agent=CHROME_UA, viewport={"width": 1366, "height": 900})
    else:
        kw["no_viewport"] = True
    last = None
    for channel in ("chrome", None):
        try:
            if channel:
                ctx = pw.chromium.launch_persistent_context(str(PROFILE_DIR), channel=channel, **kw)
            else:
                ctx = pw.chromium.launch_persistent_context(str(PROFILE_DIR), **kw)
            ctx.add_cookies([{"name": "aep_usuc_f", "value": ALI_COOKIE, "domain": ".aliexpress.com", "path": "/"}])
            return ctx
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"No pude abrir el navegador del bot ({str(last)[:120]}). "
                       "Instala Google Chrome o ejecuta: playwright install chromium")


class Fetcher:
    """Descarga páginas. Reutiliza un único navegador para toda la revisión."""

    def __init__(self, defaults):
        self.timeout = defaults.get("timeout", 30)
        self.s = requests.Session()
        self._pw = self._ctx = self._lock = None
        self.pre = {}  # id -> html | Exception (descargas hechas en paralelo)

    @staticmethod
    def wants_browser(watch):
        mode, store = watch.get("render") or "auto", store_of(watch["url"])
        return mode == "browser" or (mode == "auto" and store == "aliexpress" and has_playwright())

    def prefetch(self, watches, workers=4):
        """Descarga a la vez las webs que se leen por HTTP; las del navegador van luego en fila."""
        todo = [w for w in watches if not self.wants_browser(w)]
        if len(todo) < 2:
            return
        from concurrent.futures import ThreadPoolExecutor
        step(f"Descargando {len(todo)} webs a la vez…")

        def one(w):
            f = Fetcher({"timeout": self.timeout})
            try:
                return w["id"], f.http(w["url"], store_of(w["url"]))
            except Exception as e:  # noqa: BLE001
                return w["id"], e

        with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as ex:
            self.pre.update(dict(ex.map(one, todo)))

    def http(self, url, store):
        step("Descargando la página…")
        cookies = {"aep_usuc_f": ALI_COOKIE} if store == "aliexpress" else None
        r = self.s.get(url, headers=HTTP_HEADERS, timeout=self.timeout, cookies=cookies)
        if store and r.status_code in (403, 429, 503):
            raise Blocked(f"{STORE_NAMES[store]} ha bloqueado la petición directa (código {r.status_code})")
        r.raise_for_status()
        if r.encoding is None or r.encoding.lower() == "iso-8859-1":
            r.encoding = r.apparent_encoding
        return r.text

    def _context(self):
        if self._ctx:
            return self._ctx
        if not has_playwright():
            raise RuntimeError("Esta web necesita el navegador del bot y Playwright no está instalado")
        self._lock = open(BROWSER_LOCK, "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._lock.close()
            self._lock = None
            raise RuntimeError("La ventana del navegador del bot está abierta: ciérrala para que pueda revisar")
        step("Abriendo el navegador del bot (tarda unos segundos)…")
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._ctx = launch_ctx(self._pw, headless=True)
        return self._ctx

    def browser(self, url, store):
        page = self._context().new_page()
        step("Cargando la página en el navegador del bot…")
        try:
            try:
                # Con tienda conocida basta con que empiece a llegar la página: luego se espera
                # al precio o al captcha (WAIT_SEL), que es lo que importa.
                page.goto(url, wait_until="commit" if WAIT_SEL.get(store) else "domcontentloaded", timeout=45000)
            except Exception as e:  # noqa: BLE001
                # Muchas tiendas no terminan nunca de «cargar» (anuncios, rastreadores). Si ya hay
                # página, se sigue; si no, error.
                if type(e).__name__ != "TimeoutError" or not page.url.startswith("http"):
                    raise
            step(f"Esperando a que {STORE_NAMES[store]} muestre el precio…" if WAIT_SEL.get(store)
                 else "Esperando a que termine de cargar…")
            try:
                if WAIT_SEL.get(store):
                    page.wait_for_selector(WAIT_SEL[store], timeout=30000)
                else:
                    page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
            page.wait_for_timeout(800)
            return page.content()
        finally:
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass

    def get(self, watch):
        url, store = watch["url"], store_of(watch["url"])
        mode = watch.get("render") or "auto"
        use_browser = self.wants_browser(watch)
        if not use_browser:
            try:
                pre = self.pre.pop(watch["id"], None)
                if isinstance(pre, Exception):
                    raise pre
                html = pre if pre is not None else self.http(url, store)
                detect_block(html, store)
                return html, "http"
            except Blocked:
                if not (mode == "auto" and has_playwright()):
                    raise
        html = self.browser(url, store)
        detect_block(html, store)
        return html, "navegador"

    def screenshot(self, url, name):
        """Captura de la página (solo cuando hay alerta y la web lo tiene activado)."""
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        path = SHOTS_DIR / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.png"
        page = self._context().new_page()
        try:
            step("Haciendo captura de la página…")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ != "TimeoutError":
                    raise
            page.wait_for_timeout(2500)
            page.screenshot(path=str(path), full_page=False)
        finally:
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
        for old in sorted(SHOTS_DIR.glob(f"{name}-*.png"))[:-20]:  # guarda las 20 últimas por web
            old.unlink(missing_ok=True)
        return path

    def close(self):
        for fn in (lambda: self._ctx and self._ctx.close(), lambda: self._pw and self._pw.stop()):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        if self._lock:
            fcntl.flock(self._lock, fcntl.LOCK_UN)
            self._lock.close()
        self._pw = self._ctx = self._lock = None


# ================================================================ lectura educada (fuentes del radar)
# Retos anti-bot de verdad (no basta con que la página nombre «recaptcha» en sus scripts)
CHALLENGE_SIGNS = ("challenge-platform", "cf-chl-", "<title>Just a moment", "validateCaptcha",
                   "/errors/validateCaptcha", "Enter the characters you see below")


class Polite:
    """Peticiones a fuentes (RSS, páginas de chollos) con pausa al azar entre peticiones al mismo dominio,
    reintentos con espera creciente ante errores de red o 5xx, y Blocked ante 403/429/503 repetidos o captcha.
    Nunca intenta saltarse un bloqueo: quien llama pausa la fuente."""

    def __init__(self, pause=(2, 5), timeout=25, retries=2):
        self.s = requests.Session()
        self.s.headers.update(HTTP_HEADERS)
        self.pause, self.timeout, self.retries = pause, timeout, retries
        self._last = {}  # dominio -> time.time() de la última petición

    def _wait(self, host):
        import random
        gap = random.uniform(*self.pause)
        left = self._last.get(host, 0) + gap - time.time()
        if left > 0:
            time.sleep(left)
        self._last[host] = time.time()

    def get(self, url, allow_redirects=True, **kw):
        host = urlparse(url).netloc
        delay = 5
        for attempt in range(self.retries + 1):
            self._wait(host)
            try:
                r = self.s.get(url, timeout=self.timeout, allow_redirects=allow_redirects, **kw)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == self.retries:
                    raise
                time.sleep(delay)
                delay *= 3
                continue
            if r.status_code in (403, 429, 503):
                if attempt == self.retries:
                    raise Blocked(f"{host} responde {r.status_code} (bloqueo o demasiadas peticiones)")
                time.sleep(delay)
                delay *= 3
                continue
            if r.status_code >= 500 and attempt < self.retries:
                time.sleep(delay)
                delay *= 3
                continue
            if any(m in r.text[:30000] for m in CHALLENGE_SIGNS):
                raise Blocked(f"{host} pide comprobar que no eres un robot")
            return r
        raise RuntimeError("sin respuesta")  # no se llega aquí

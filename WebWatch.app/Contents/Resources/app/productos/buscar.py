"""Buscador: busca un producto en todas las fuentes a la vez (Chollometro, mydealz, hotukdeals).

No es el radar (que descubre solo lo que está caliente), sino una búsqueda a demanda: «aspirador portátil» →
qué chollos hay o hubo de eso en España, Alemania y Reino Unido. Para las webs de fuera la búsqueda se traduce con
el traductor de macOS sin conexión (nucleo.traduccion); si no está disponible, con un diccionario corto de palabras
de producto (editable en radar.yaml → search.dictionary). El texto traducido se puede corregir a mano en el panel.
"""
from urllib.parse import quote_plus, urlparse

from nucleo import traduccion
from nucleo.base import now

from . import chollometro, fx, pepper
from .ajustes import category_for

# Palabras de producto habituales en tus categorías. Clave en español (sin tildes, minúsculas) → (alemán, inglés).
DICTIONARY = {
    "aspirador": ("staubsauger", "vacuum"), "aspiradora": ("staubsauger", "vacuum"),
    "portatil": ("akku", "cordless"), "inalambrico": ("kabellos", "cordless"), "inalambrica": ("kabellos", "cordless"),
    "escoba": ("akku", "stick"), "de mano": ("hand", "handheld"), "robot": ("saugroboter", "robot"),
    "fregona": ("wischmopp", "mop"), "mopa": ("wischmopp", "mop"), "friegasuelos": ("wischsauger", "wet dry vacuum"),
    "vaporeta": ("dampfreiniger", "steam cleaner"), "limpiacristales": ("fenstersauger", "window vac"),
    "freidora de aire": ("heissluftfritteuse", "air fryer"), "freidora": ("fritteuse", "fryer"),
    "cafetera": ("kaffeemaschine", "coffee machine"), "batidora": ("mixer", "blender"),
    "cargador": ("ladegerat", "charger"), "bateria externa": ("powerbank", "power bank"),
    "powerbank": ("powerbank", "power bank"), "cable": ("kabel", "cable"),
    "auriculares": ("kopfhorer", "headphones"), "cascos": ("kopfhorer", "headphones"),
    "altavoz": ("lautsprecher", "speaker"), "reloj": ("smartwatch", "smartwatch"),
    "teclado": ("tastatur", "keyboard"), "raton": ("maus", "mouse"), "monitor": ("monitor", "monitor"),
    "disco duro": ("festplatte", "hard drive"), "tarjeta": ("speicherkarte", "memory card"),
    "camara": ("kamera", "camera"), "bombilla": ("gluhbirne", "bulb"), "enchufe": ("steckdose", "smart plug"),
    "coche": ("auto", "car"), "compresor": ("kompressor", "tyre inflator"), "arrancador": ("starthilfe", "jump starter"),
    "camara de coche": ("dashcam", "dash cam"), "soporte movil": ("handyhalterung", "phone holder"),
    "taladro": ("akkuschrauber", "drill"), "herramientas": ("werkzeug", "tools"),
}
SITE_LANG = {"mydealz": 0, "hotukdeals": 1}
LANG_CODE = {0: "de", 1: "en"}
CURRENCY = {"GB": "GBP"}


def translate(query, lang, extra=None):
    """Traduce las palabras que estén en el diccionario; las demás (marcas, modelos) se quedan igual."""
    words = chollometro._fold(query).split()
    table = {**DICTIONARY, **{chollometro._fold(k): v for k, v in (extra or {}).items()}}
    out, i = [], 0
    while i < len(words):
        for n in (3, 2, 1):  # primero las expresiones largas («freidora de aire»)
            key = " ".join(words[i:i + n])
            if len(words[i:i + n]) == n and key in table:
                tr = table[key][lang]
                if tr and tr not in out:
                    out.append(tr)
                i += n
                break
        else:
            if words[i] not in ("de", "para", "con", "el", "la", "un", "una") and words[i] not in out:
                out.append(words[i])
            i += 1
    return " ".join(out)


def relevant(results, q):
    """Si la web no encuentra la palabra, a veces devuelve otros chollos: se quitan los que no contienen ninguna
    palabra de la búsqueda (de 4 letras o más; «fritteuse» vale para «Heißluftfritteuse»)."""
    toks = [t for t in chollometro._fold(q).replace(",", " ").split() if len(t) >= 4]
    if not toks:
        return results, 0
    keep = [x for x in results if any(t in chollometro._fold(x.get("title")) for t in toks)]
    return keep, len(results) - len(keep)


def queries(query, cfg, native=True):
    """Texto de búsqueda para cada web y cómo se tradujo: {site: (texto, «macos» | «diccionario» | «original»)}.
    Si el traductor de macOS existe pero falta el idioma, la segunda parte es «diccionario:sin_descargar»."""
    sites = (cfg.get("pepper") or {}).get("sites") or {}
    extra = (cfg.get("search") or {}).get("dictionary") or {}
    out = {}
    for site in sites:
        if site not in SITE_LANG:
            out[site] = (query.strip(), "original")
            continue
        lang = SITE_LANG[site]
        txt, st = traduccion.translate(query, "es", LANG_CODE[lang]) if native else (None, "no_disponible")
        if txt:
            out[site] = (txt, "macos")
        else:
            out[site] = (translate(query, lang, extra), "diccionario" + (":sin_descargar" if st == "sin_descargar" else ""))
    return out


def search(polite, cfg, query, overrides=None, table=None, log=print, auto=None):
    """Busca en cada web. Devuelve {site: {"query", "results" | "error"}}. overrides = textos corregidos a mano;
    auto = resultado de queries() si ya se calculó."""
    from nucleo.fetch import Blocked
    sites = (cfg.get("pepper") or {}).get("sites") or {}
    auto = auto if auto is not None else queries(query, cfg)
    qs = {**{k: v[0] for k, v in auto.items()}, **{k: v for k, v in (overrides or {}).items() if v and k in sites}}
    out = {}
    for site, q in qs.items():
        sc = sites[site]
        if not q:
            continue
        try:
            r = polite.get(f"{sc['base'].rstrip('/')}/search?q={quote_plus(q)}")
            r.raise_for_status()
        except Blocked as e:
            out[site] = {"query": q, "error": f"bloqueado: {e}"}
            continue
        except Exception as e:  # noqa: BLE001  (una web caída no tumba las demás)
            out[site] = {"query": q, "error": f"{type(e).__name__}: {e}"}
            continue
        cur = CURRENCY.get(sc.get("country"), "EUR")
        res = chollometro.parse_cards(r.text, sc["base"], sc.get("deal_path", "/deals/"), sc.get("image_host"))
        res, dropped = relevant(res, q)
        for x in res:
            x["source"], x["currency"] = site, cur
            x["price_eur"] = fx.to_eur(x["price"], cur, table) if x["price"] else None
            x["amazon"] = pepper.merchant_ok(x["merchant"], ["amazon"]) or "amazon" in (x["link_host"] or "")
            x["category"] = category_for(sc.get("category_map"), cfg.get("categories"), x["group"], x["title"])
        out[site] = {"query": q, "results": res, "dropped": dropped}
        log(f"[{now()}] Buscador · {site} «{q}»: {len(res)}")
    return out


def add(con, polite, cfg, site, item, table=None):
    """Añade un resultado de la búsqueda como candidato: busca su enlace a la tienda y, si es Amazon, el ASIN.
    Devuelve (product_id, mensaje). Lo añades tú, así que vuelve aunque lo hubieras descartado."""
    sites = (cfg.get("pepper") or {}).get("sites") or {}
    sc = sites.get(site)
    if not sc or not str(item.get("thread_id") or "").isdigit():
        raise ValueError("resultado no válido")
    host = urlparse(item.get("url") or "").netloc
    if host and host != urlparse(sc["base"]).netloc:
        raise ValueError("el enlace no es de esa web")
    d = {"external_id": str(item["thread_id"]), "title": item.get("title") or "", "url": item.get("url") or "",
         "merchant": item.get("merchant"), "category_raw": item.get("group"), "temperature": item.get("temperature"),
         "price": item.get("price"), "currency": CURRENCY.get(sc.get("country"), "EUR"),
         "posted_at": item.get("published_at"), "image_url": item.get("image_url"), "price_raw": None}
    d["speed"] = pepper.speed(d["temperature"], d["posted_at"]) if not item.get("expired") else None
    sid, _ = pepper.upsert_sighting(con, site, d, sc, cfg.get("categories"), table)
    con.execute("UPDATE sightings SET via = 'buscador' WHERE id = ?", (sid,))
    s = con.execute("SELECT resolved, product_id FROM sightings WHERE id = ?", (sid,)).fetchone()
    pid = s["product_id"] if s["resolved"] else pepper.resolve(con, polite, site, sc, sid)
    if not pid:
        return None, "No es de Amazon: de momento solo se vigilan productos de Amazon"
    con.execute("UPDATE products SET status = 'candidato', updated_at = ? WHERE id = ? AND status <> 'vigilando'",
                (now(), pid))
    return pid, "Añadido a candidatos"

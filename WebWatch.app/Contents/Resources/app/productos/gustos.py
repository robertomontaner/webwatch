"""Perfil de gustos: qué te interesa, sacado de lo que buscas, tus alertas, lo que vigilas y lo que descartas.

Se usa para ordenar lo descubierto en amazon.es («❤️ Te puede gustar»). Todo es local: no sale del Mac.
"""
import re
import unicodedata
from collections import Counter

from nucleo.base import now

STOP = set("""
de del la las el los un una unos unas y o con sin para por en a al que se su sus tu mi lo como mas muy pack set
nuevo nueva modelo color negro blanco gris azul rojo verde talla unidades unidad uds pcs incluye compatible
the and for with of to in on by new pro max mini plus kit amazon basics fast charging edition version generacion ultima gen
der die das und mit fur von zu im ein eine
""".split())


def _fold(text):
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def words(text):
    return [w for w in re.findall(r"[a-z0-9]+", _fold(text)) if len(w) >= 3 and w not in STOP and not w.isdigit()]


def log_search(con, query):
    q = (query or "").strip()
    if len(q) >= 2:
        con.execute("INSERT INTO search_log (query, at) VALUES (?, ?)", (q[:200], now()))


def profile(con):
    """{"terms": {palabra: peso}, "phrases": [[palabras de una búsqueda]], "top": [palabras más fuertes]}"""
    w = Counter()
    phrases = []

    def add(text, weight, phrase=False):
        ws = list(dict.fromkeys(words(text)))
        for x in ws:
            w[x] += weight
        if phrase and len(ws) >= 2 and ws not in phrases:
            phrases.append(ws)

    for r in con.execute("SELECT query, at >= datetime('now', 'localtime', '-30 days') AS recent FROM search_log "
                         "WHERE at >= datetime('now', 'localtime', '-180 days')"):
        add(r["query"], 3 if r["recent"] else 1.5, True)
    for r in con.execute("SELECT query FROM alerts WHERE enabled = 1"):
        add(r["query"], 3, True)
    for r in con.execute("SELECT title FROM products WHERE status = 'vigilando'"):
        add(" ".join(words(r["title"])[:4]), 1)  # marca y tipo, no el título entero
    for r in con.execute("SELECT title FROM amz_items WHERE status = 'vigilando'"):
        add(" ".join(words(r["title"])[:4]), 1.5)
    for r in con.execute("SELECT title FROM products WHERE status = 'no_vigilar' UNION ALL "
                         "SELECT title FROM amz_items WHERE status = 'descartado'"):
        add(" ".join(words(r["title"])[:3]), -1)
    terms = {k: round(v, 2) for k, v in w.items() if v}
    top = [k for k, v in sorted(terms.items(), key=lambda kv: -kv[1]) if v > 0][:12]
    return {"terms": terms, "phrases": phrases, "top": top}


def match(title, prof):
    """(puntos, palabras que coinciden). Una búsqueda tuya entera dentro del título suma más."""
    ws = list(dict.fromkeys(words(title)))  # en orden de aparición: a igual peso, gana la que va antes
    pts, hit = 0.0, []
    for x in ws:
        v = prof["terms"].get(x)
        if v:
            pts += v
            if v > 0:
                hit.append(x)
    for ph in prof["phrases"]:
        if all(x in ws for x in ph):
            pts += 3
    hit.sort(key=lambda x: -prof["terms"].get(x, 0))
    return round(pts, 2), hit[:4]

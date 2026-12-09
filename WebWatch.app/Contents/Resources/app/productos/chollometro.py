"""Comprobación en Chollometro: busca cada candidato por título y guarda los chollos parecidos (es_matches).

La búsqueda por ASIN no devuelve nada, pero la de texto trae el historial completo (precio, grados, fecha,
tienda y si caducó). El parecido se mide con las palabras que identifican el producto: la marca (primera
palabra) y las que llevan números (modelo, capacidad…). Sin la marca no cuenta.
"""
import html as htmlmod
import json
import re
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import quote_plus

from nucleo.base import now

STOP = set("""
de la el los las y o con para por en del al un una sin mas más tambien también the and with for of in to a an
und mit für fur von der die das ein eine im zu oder bei auf aus nur
prime oferta chollo deal pack set edition edición edicion version versión neu new nuevo nueva
""".split())
CARD_RX = re.compile(r"data-vue3='(\{\"name\":\"ThreadMainListItemNormalizer\".*?)'", re.S)


def _fold(text):
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def tokens(title):
    clean = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title or "")  # [Prime], (Spar-Abo)…
    return [w for w in re.findall(r"[a-z0-9]+(?:[.,][0-9]+)?", _fold(clean)) if len(w) >= 2 and w not in STOP]


def key_tokens(title):
    """Marca + palabras con números: lo que distingue el producto en cualquier idioma."""
    ws = tokens(title)
    if not ws:
        return []
    keys = [ws[0]] + [w for w in ws[1:] if any(c.isdigit() for c in w)]
    out = []
    for w in keys:
        if w not in out:
            out.append(w)
    return out


def query_for(title, max_words=5):
    """Texto de búsqueda: las tres primeras palabras útiles (marca y tipo) y luego las de modelo."""
    ws, keys = tokens(title), key_tokens(title)
    q = []
    for w in ws[:3] + keys[1:]:
        if w not in q:
            q.append(w)
    return " ".join(q[:max_words])


def score(candidate_title, other_title):
    keys = key_tokens(candidate_title)
    if not keys:
        return 0.0
    other = set(tokens(other_title))
    if keys[0] not in other:
        return 0.0  # sin la marca no es el mismo producto
    if len(keys) == 1:  # sin modelo: se compara con las palabras normales del título
        ws = tokens(candidate_title)[:6]
        return round(sum(w in other for w in ws) / len(ws), 2)
    return round(sum(k in other for k in keys) / len(keys), 2)


def parse_cards(page_html, base="https://www.chollometro.com", deal_path="/ofertas/",
                image_host="static.chollometro.com"):
    """Tarjetas de chollo de una página de Pepper (búsqueda, listados): vale para las tres webs."""
    out = {}
    for m in CARD_RX.finditer(page_html):
        try:
            t = json.loads(htmlmod.unescape(m.group(1)))["props"]["thread"]
        except (ValueError, KeyError, TypeError):
            continue
        tid = str(t.get("threadId") or "")
        if not tid or tid in out:
            continue
        img = t.get("mainImage") or {}
        merchant = (t.get("merchant") or {}).get("merchantName") if isinstance(t.get("merchant"), dict) else None
        pub = t.get("publishedAt")
        out[tid] = {
            "thread_id": tid, "title": t.get("title"), "price": t.get("price") or None,
            "next_best_price": t.get("nextBestPrice") or None,
            "comment_count": t.get("commentCount"),
            "temperature": t.get("temperature"), "expired": bool(t.get("isExpired")),
            "published_at": datetime.fromtimestamp(pub).strftime("%Y-%m-%d %H:%M:%S") if pub else None,
            "merchant": merchant or t.get("linkHost"), "link_host": t.get("linkHost"),
            "group": (t.get("mainGroup") or {}).get("threadGroupName") if isinstance(t.get("mainGroup"), dict) else None,
            "url": f"{base.rstrip('/')}{deal_path}{t.get('titleSlug', '')}-{tid}" if t.get("titleSlug") else None,
            "image_url": (f"https://{image_host}/{img['path']}/{img['name']}/re/300x300/qt/60/{img['name']}.jpg"
                          if img.get("path") and img.get("name") and image_host else None),
        }
    return list(out.values())


def parse_results(page_html):
    return parse_cards(page_html)


def status_of(matches, active_days=30):
    if not matches:
        return "sin_chollo"
    limit = (datetime.now() - timedelta(days=active_days)).strftime("%Y-%m-%d %H:%M:%S")
    if any(not m["expired"] and (m["published_at"] or "") >= limit for m in matches):
        return "activo"
    return "pasado"


def search_raw(polite, base, q):
    """Todos los resultados de una búsqueda en Chollometro, sin filtrar."""
    r = polite.get(f"{base.rstrip('/')}/search?q={quote_plus(q)}")
    r.raise_for_status()
    return parse_results(r.text)


def search_title(polite, base, title, cfg):
    """Chollos de Chollometro que parecen el mismo producto (con su parecido). None si el título no da búsqueda."""
    q = query_for(title)
    if not q:
        return None
    r = polite.get(f"{base.rstrip('/')}/search?q={quote_plus(q)}")
    r.raise_for_status()
    min_s = float(cfg.get("min_score", 0.6))
    out = []
    for f in parse_results(r.text):
        sc = score(title, f["title"])
        if sc >= min_s:
            f["score"] = sc
            out.append(f)
    return out


def check_product(con, polite, base, product, cfg):
    """Busca el producto en Chollometro, guarda los parecidos y actualiza es_status. Devuelve el estado."""
    matches = search_title(polite, base, product["title"], cfg)
    if matches is None:
        return None
    t = now()
    for f in matches:
        sc = f["score"]
        con.execute("""INSERT INTO es_matches (product_id, thread_id, title, price, temperature, published_at, expired,
                         merchant, url, image_url, score, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(product_id, thread_id) DO UPDATE SET temperature = excluded.temperature,
                         expired = excluded.expired, price = excluded.price, score = excluded.score,
                         checked_at = excluded.checked_at""",
                    (product["id"], f["thread_id"], f["title"], f["price"], f["temperature"], f["published_at"],
                     int(f["expired"]), f["merchant"], f["url"], f["image_url"], sc, t))
    st = status_of(matches, int(cfg.get("active_days", 30)))
    con.execute("UPDATE products SET es_checked_at = ?, es_status = ?, "
                "image_url = COALESCE(image_url, ?) WHERE id = ?",
                (t, st, next((m["image_url"] for m in matches if m["image_url"]), None), product["id"]))
    return st


def check_due(con, polite, base, cfg):
    days = float(cfg.get("recheck_days", 2))
    rows = con.execute("SELECT id, title FROM products WHERE status = 'candidato' AND (es_checked_at IS NULL "
                       "OR es_checked_at <= datetime('now', 'localtime', ?)) ORDER BY COALESCE(es_checked_at, ''), id DESC "
                       "LIMIT ?", (f"-{days} days", int(cfg.get("max_per_run", 10)))).fetchall()
    stats = {"checked": 0, "activo": 0, "pasado": 0, "sin_chollo": 0}
    for p in rows:
        st = check_product(con, polite, base, p, cfg)
        stats["checked"] += 1
        if st:
            stats[st] += 1
    return stats

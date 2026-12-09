"""Buscadores de otras tiendas para 🎯 Monitorizar.

Solo las tiendas cuyo buscador se deja leer con una petición normal (radar.yaml → monitor.shops). Cada una tiene
su formato; `parser` dice cuál:
- itemlist: datos estructurados de la página (PcComponentes, MediaMarkt)
- miravia, lidl: datos incrustados en la página
- ikea: su buscador devuelve JSON
Una tienda que bloquea (403) o cambia de formato no rompe nada: esa búsqueda se queda sin sus resultados.
"""
import html as htmllib
import json
import re
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from nucleo.fetch import _ld_nodes


def shops(cfg):
    """{clave: {name, search, parser, watch}} de las tiendas activas."""
    return {k: v for k, v in ((cfg.get("monitor") or {}).get("shops") or {}).items()
            if v and v.get("search") and v.get("enabled", True)}


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _item(title, price, url, image=None, basis=None, rating=None, reviews=None):
    price = _num(price)
    if not title or not price or not url:
        return None
    basis = _num(basis)
    return {"title": " ".join(str(title).replace("​", "").split()), "price": price, "url": url.split("?")[0],
            "image_url": image, "basis_price": basis if basis and basis > price else None,
            "rating": round(_num(rating), 1) if _num(rating) else None, "reviews": int(_num(reviews) or 0) or None}


def parse_itemlist(text, base):
    out = []
    for s in BeautifulSoup(text, "html.parser").select('script[type="application/ld+json"]'):
        try:
            data = json.loads(s.string or "")
        except ValueError:
            continue
        nodes = []
        for d in _ld_nodes(data):
            nodes += (d.get("itemListElement") or []) if d.get("@type") == "ItemList" else [d]
        for n in nodes:
            if not isinstance(n, dict):
                continue
            p = n.get("item") if n.get("@type") == "ListItem" else n if n.get("@type") == "Product" else None
            if not isinstance(p, dict) or p.get("@type") != "Product":
                continue
            of = p.get("offers") or {}
            of = of[0] if isinstance(of, list) and of else of
            if not isinstance(of, dict) or (of.get("priceCurrency") or "EUR") != "EUR":
                continue
            img = p.get("image")
            ar = p.get("aggregateRating") or {}
            out.append(_item(p.get("name"), of.get("price") or of.get("lowPrice"), urljoin(base, p.get("url") or ""),
                             img[0] if isinstance(img, list) and img else img if isinstance(img, str) else None,
                             None, ar.get("ratingValue"), ar.get("ratingCount") or ar.get("reviewCount")))
    return [x for x in out if x]


def parse_miravia(text, base):
    i = text.find('"listItems":[')
    if i < 0:
        return []
    try:
        items, _ = json.JSONDecoder().raw_decode(text, i + len('"listItems":'))
    except ValueError:
        return []
    out = []
    for p in items:
        if p.get("isSponsored") or str(p.get("isAD")) == "1" or p.get("inStock") is False:
            continue
        out.append(_item(p.get("name"), p.get("price"), urljoin("https:", p.get("itemUrl") or ""), p.get("image"),
                         p.get("originalPrice"), p.get("ratingScore"), p.get("review")))
    return [x for x in out if x]


def parse_lidl(text, base):
    text = htmllib.unescape(text)
    out, seen = [], set()
    for seg in text.split('"canonicalPath":"')[1:]:
        path = seg.split('"', 1)[0]
        if not path.startswith("/p/") or path in seen:
            continue
        t = re.search(r'"fullTitle":"((?:[^"\\]|\\.)*)"', seg)
        pr = re.search(r'"price":\{[^{}]*?(?:\{\}[^{}]*?)*"price":([\d.]+)', seg)
        if not t or not pr:
            continue
        seen.add(path)
        img = re.search(r'"image":"(https:[^"]+)"', seg)
        old = re.search(r'"oldPrice":([\d.]+)', seg[:pr.end() + 400])
        out.append(_item(t.group(1).replace("®", "").replace('\\"', '"'), pr.group(1), urljoin(base, path),
                         img.group(1) if img else None, old.group(1) if old else None))
    return [x for x in out if x]


def parse_ikea(text, base):
    try:
        items = json.loads(text)["searchResultPage"]["products"]["main"]["items"]
    except (ValueError, KeyError, TypeError):
        return []
    out = []
    for it in items:
        p = it.get("product") or {}
        sp = p.get("salesPrice") or {}
        if sp.get("currencyCode") not in (None, "EUR"):
            continue
        name = " ".join(x for x in (p.get("name"), p.get("typeName"), p.get("itemMeasureReferenceText")) if x)
        out.append(_item(name, sp.get("numeral"), p.get("pipUrl"), p.get("mainImageUrl"),
                         (sp.get("previous") or {}).get("wholeNumber"), p.get("ratingValue"), p.get("ratingCount")))
    return [x for x in out if x]


PARSERS = {"itemlist": parse_itemlist, "miravia": parse_miravia, "lidl": parse_lidl, "ikea": parse_ikea}


def search(polite, shop, query):
    """Resultados de una tienda para una búsqueda: [{title, price, url, image_url, basis_price, rating, reviews}]."""
    url = shop["search"].replace("{q}", quote_plus(query))
    r = polite.get(url)
    r.raise_for_status()
    seen, out = set(), []
    for x in PARSERS[shop.get("parser", "itemlist")](r.text, url):
        if x["url"] not in seen:
            seen.add(x["url"])
            out.append(x)
    return out

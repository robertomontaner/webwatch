"""Fase 3i: el rastreador (🎯 Monitorizar) busca también en otras tiendas, comprueba cada resultado en Chollometro
y solo manda a Telegram lo muy interesante."""
import json
from datetime import datetime, timedelta

from test_fase3_pepper import db  # noqa: F401
from test_fase3f_descubrir import con  # noqa: F401  (fixture)

LD = ('<html><script type="application/ld+json">' + json.dumps({"@type": "ItemList", "itemListElement": [
    {"@type": "ListItem", "position": 1, "item": {
        "@type": "Product", "name": "Motorola TLKR T42 Pack 2 Walkie Talkie", "url": "/motorola-t42?utm=1",
        "image": "https://x/i.jpg", "offers": {"@type": "Offer", "price": 30.0, "priceCurrency": "EUR"},
        "aggregateRating": {"ratingValue": "4.5", "ratingCount": "120"}}},
    {"@type": "ListItem", "position": 2, "item": {
        "@type": "Product", "name": "Funda para walkie", "url": "/funda", "offers": {"price": 5, "priceCurrency": "EUR"}}},
    {"@type": "ListItem", "position": 3, "item": {
        "@type": "Product", "name": "Radio de dólares", "url": "/usd", "offers": {"price": 9, "priceCurrency": "USD"}}},
]}) + "</script></html>")
MIRAVIA = 'x={"listItems":[' + json.dumps({"name": "Walkie Talkie Baofeng", "price": "19.99", "originalPrice": "29.00",
                                         "itemUrl": "//www.miravia.es/p/i1.html", "image": "i", "inStock": True}) + "," + \
    json.dumps({"name": "Walkie Talkie anuncio", "price": "9", "itemUrl": "//www.miravia.es/p/i2.html",
                "isSponsored": True}) + '],"y":1}'
LIDL = ('<div data-x="{&quot;canonicalPath&quot;:&quot;/p/walkie/p100&quot;,&quot;canonicalUrl&quot;:&quot;/p/walkie/p100'
        '&quot;,&quot;fullTitle&quot;:&quot;SILVERCREST® Walkie talkie&quot;,&quot;image&quot;:&quot;https://l/i.jpg&quot;,'
        '&quot;price&quot;:{&quot;currencyCode&quot;:&quot;EUR&quot;,&quot;packaging&quot;:{},&quot;price&quot;:24.99}}">')
IKEA = json.dumps({"searchResultPage": {"products": {"main": {"items": [{"product": {
    "name": "KALLAX", "typeName": "Estantería", "pipUrl": "https://www.ikea.com/es/es/p/kallax-1/",
    "salesPrice": {"currencyCode": "EUR", "numeral": 39.99}}}]}}}})
SHOPS = {"pcc": {"name": "PcComponentes", "search": "https://pcc.test/s?q={q}", "parser": "itemlist", "watch": True},
         "mm": {"name": "MediaMarkt", "search": "https://mm.test/s?q={q}", "parser": "itemlist"},
         "rota": {"name": "Rota", "search": "https://rota.test/s?q={q}"},
         "off": {"name": "Off", "search": "https://off.test/s?q={q}", "enabled": False}}
CFG = {"monitor": {"shops": SHOPS, "shop_results": 8, "telegram_drop": 0.15}}


class R:
    def __init__(self, text, code=200):
        self.text, self.status_code, self.headers = text, code, {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class P:
    def __init__(self):
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(url)
        return R("", 403) if "rota" in url else R(LD)


def ago(h):
    return (datetime.now() - timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S")


def interest(con, q="walkie talkie", **kw):
    con.execute("INSERT INTO interests (query, origin, created_at) VALUES (?, 'manual', ?)", (q, ago(100)))
    iid = con.execute("SELECT id FROM interests WHERE query = ?", (q,)).fetchone()["id"]
    for k, v in kw.items():
        con.execute(f"UPDATE interests SET {k} = ? WHERE id = ?", (v, iid))
    return con.execute("SELECT * FROM interests WHERE id = ?", (iid,)).fetchone()


def test_lectores_de_cada_tienda():
    from productos import tiendas
    a = tiendas.parse_itemlist(LD, "https://pcc.test/s")
    assert [(x["title"], x["price"], x["url"]) for x in a] == [
        ("Motorola TLKR T42 Pack 2 Walkie Talkie", 30.0, "https://pcc.test/motorola-t42"),
        ("Funda para walkie", 5.0, "https://pcc.test/funda")]
    assert a[0]["rating"] == 4.5 and a[0]["reviews"] == 120
    m = tiendas.parse_miravia(MIRAVIA, "")
    assert len(m) == 1 and m[0]["url"] == "https://www.miravia.es/p/i1.html" and m[0]["basis_price"] == 29.0
    li = tiendas.parse_lidl(LIDL, "https://www.lidl.es/q/search")
    assert li == [dict(li[0], title="SILVERCREST Walkie talkie", price=24.99, url="https://www.lidl.es/p/walkie/p100")]
    ik = tiendas.parse_ikea(IKEA, "")
    assert ik[0]["title"] == "KALLAX Estantería" and ik[0]["price"] == 39.99
    assert tiendas.parse_ikea("no es json", "") == [] and tiendas.parse_miravia("<html>", "") == []
    assert set(tiendas.shops(CFG)) == {"pcc", "mm", "rota"}


def test_busca_en_tiendas_solo_lo_que_es_eso(con):
    from productos import intereses
    it = interest(con)
    p = P()
    n = intereses._run_shops(con, it, p, CFG, None, None, ago(0), log=lambda *a, **k: None)
    assert n == 2 and len(p.calls) == 3 and all("walkie+talkie" in u for u in p.calls)   # la rota no rompe nada
    hits = con.execute("SELECT * FROM interest_hits ORDER BY merchant").fetchall()
    assert [(h["kind"], h["merchant"], h["price"]) for h in hits] == [("tienda", "MediaMarkt", 30.0),
                                                                     ("tienda", "PcComponentes", 30.0)]
    assert hits[0]["asin"] == hits[0]["ref"] == "https://mm.test/motorola-t42"            # «funda» no es un walkie talkie
    assert con.execute("SELECT price FROM amz_items WHERE asin = ?", (hits[0]["ref"],)).fetchone()["price"] == 30.0
    assert intereses._run_shops(con, it, P(), CFG, 40, None, ago(0), log=lambda *a, **k: None) == 0   # fuera de precio


def hit(con, iid, ref, price, kind="amazon", merchant="Amazon", first=50, min_seen=None, run=None, es=None):
    run = run or ago(0)
    con.execute("""INSERT INTO interest_hits (interest_id, kind, ref, title, url, price, first_seen, last_seen, min_seen,
                   min_before, asin, merchant) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (iid, kind, ref, f"Producto {ref}", f"https://t/{ref}", price, ago(first), run, min(price, min_seen or price),
                 min_seen, ref if kind != "chollometro" else None, merchant))
    if kind != "chollometro":
        con.execute("INSERT INTO amz_items (asin, title, price, first_seen, last_seen, es_status, es_checked_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", (ref, f"Producto {ref}", price, run, run, es, run if es else None))


def test_telegram_solo_lo_muy_interesante(con):
    from productos import intereses
    run = ago(0)
    it = interest(con, max_price=50, runs=3, last_run_at=run)
    i = it["id"]
    hit(con, i, "BAJAPOCO", 95, min_seen=100, run=run)                 # -5 %: solo en el panel
    hit(con, i, "BAJAMUCHO", 80, min_seen=100, run=run, es="sin_chollo")
    hit(con, i, "PUBLICADO", 70, min_seen=100, run=run, es="activo")   # baja mucho pero ya está publicado
    hit(con, i, "OBJETIVO", 45, min_seen=60, run=run, es="activo")     # por debajo de tu máximo: siempre
    hit(con, i, "https://t.test/p", 60, kind="tienda", merchant="PcComponentes", min_seen=90, run=run)
    hit(con, i, "999", 10, kind="chollometro", merchant="Fnac", first=0, run=run)   # chollo nuevo: solo en el panel
    out = intereses.to_notify(con, CFG["monitor"])
    assert [h["ref"] for h, _ in out] == ["OBJETIVO", "https://t.test/p", "BAJAMUCHO"]
    msg = intereses.message(*out[1])
    assert "PcComponentes" in msg and "sin comprobar" in msg and "Baja un 33 %" in msg
    assert "Libre" in intereses.message(*out[2])
    sent = []
    assert intereses.notify_new(con, sent.append, 5, CFG["monitor"]) == 3 and len(sent) == 3
    assert intereses.to_notify(con, CFG["monitor"]) == []              # una vez
    # lo que va a avisar se comprueba antes en Chollometro; lo ya comprobado, no
    con.execute("UPDATE interest_hits SET notified_price = NULL")
    assert [h["ref"] for h in intereses.to_check(con, CFG["monitor"], 2)] == ["https://t.test/p", "BAJAPOCO"]


def test_novedades_solo_tras_la_primera_lectura_de_cada_sitio(con):
    from productos import intereses
    run = ago(0)
    i = interest(con, runs=5, last_run_at=run)["id"]
    hit(con, i, "VIEJO", 20, first=80, run=run)
    hit(con, i, "NUEVO", 22, first=3, run=run)
    hit(con, i, "https://pcc.test/a", 25, kind="tienda", merchant="PcComponentes", first=1, run=run)  # 1.ª vez en la tienda
    v = intereses.listing(con)[0]
    assert {h["ref"]: h["new"] for h in v["hits"]} == {"VIEJO": False, "NUEVO": True, "https://pcc.test/a": False}
    assert v["new_n"] == 1 and v["best"] == 20


def test_otra_tienda_no_confunde_marcas(con, monkeypatch):
    from productos import amazon_es, chollometro
    live = {"thread_id": 1, "title": "Amazon Basics paquete de 8 pilas AA recargables 2000 mAh", "price": 12.0,
            "expired": False, "published_at": ago(24), "merchant": "Amazon", "link_host": None,
            "url": "https://www.chollometro.com/ofertas/x-1", "temperature": 500}
    monkeypatch.setattr(chollometro, "search_raw", lambda polite, base, q: [dict(live)])
    monkeypatch.setattr(chollometro, "score", lambda a, b: 0.95)
    url = "https://www.mediamarkt.es/es/product/_pilas-hama.html"
    title = "Hama pilas AA recargables 2000 mAh pack 8"
    for asin in (url, "B0PILASHAMA"):
        con.execute("INSERT INTO amz_items (asin, title, price, first_seen, last_seen) VALUES (?, ?, 12, ?, ?)",
                    (asin, title, ago(0), ago(0)))
    assert amazon_es.check_es(con, P(), "https://www.chollometro.com", {}, url, title, 12) == "pasado"
    assert amazon_es.check_es(con, P(), "https://www.chollometro.com", {}, "B0PILASHAMA", title, 12) == "activo"

"""Fase 3h: 🔁 Vuelve el chollo (chollos pasados de Chollometro, precio de hoy en amazon.es y lo publicable)."""
from datetime import datetime, timedelta

from test_fase3_pepper import db  # noqa: F401
from test_fase3f_descubrir import con  # noqa: F401  (fixture)

CFG = {"comeback": {"min_temperature": 300, "max_age_days": 400, "tolerance": 0.03, "pages_per_run": 1,
                    "max_pages": 2, "resolves_per_run": 5, "batch_size": 2, "batches_per_run": 2, "queries": []}}
CC = CFG["comeback"]


def days(n):
    return (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d %H:%M:%S")


def deal(tid, price=20.0, temp=800, expired=True, age=60, merchant="Amazon", title=None):
    return {"thread_id": tid, "title": title or f"Cargador Anker {tid}", "price": price, "temperature": temp,
            "expired": expired, "published_at": days(age), "merchant": merchant, "link_host": None,
            "url": f"https://www.chollometro.com/ofertas/x-{tid}", "image_url": None, "next_best_price": None}


def item(asin, price):
    return {"asin": asin, "title": f"Producto {asin}", "price": price, "image_url": None, "rating": 4.5, "reviews": 900}


def seed(con, tid, asin, **kw):
    from productos import vuelve
    vuelve.store(con, [deal(tid, **kw)], "amazon", CC)
    con.execute("UPDATE past_deals SET asin = ?, resolved = 1 WHERE thread_id = ?", (asin, str(tid)))


def test_solo_se_guardan_chollos_calientes_de_amazon(con):
    from productos import vuelve
    n = vuelve.store(con, [deal(1), deal(2, temp=120), deal(3, merchant="PcComponentes"), deal(4, age=900),
                           deal(5, price=None)], "amazon", CC)
    assert n == 1 and [r["thread_id"] for r in con.execute("SELECT thread_id FROM past_deals")] == ["1"]


def test_publicable_si_caduco_y_vuelve_el_precio(con):
    from productos import vuelve
    seed(con, 1, "B000000001")                 # caducado a 20 € y hoy a 19,90 €: publicable
    seed(con, 2, "B000000002")                 # hoy más caro: no
    seed(con, 3, "B000000003", expired=False)  # el chollo sigue vivo: no
    seed(con, 4, "B000000004", age=200)        # tuvo uno viejo caducado… y otro vivo de hace poco: no
    seed(con, 5, "B000000004", expired=False, age=3, price=19)
    seed(con, 6, "B000000006")                 # amazon.es no lo devuelve (agotado): no
    vuelve.store_prices(con, ["B000000001", "B000000002", "B000000003", "B000000004", "B000000006"],
                        [item("B000000001", 19.9), item("B000000002", 24.0), item("B000000003", 15.0),
                         item("B000000004", 18.0)])
    out = vuelve.listing(con, CFG)
    assert [x["asin"] for x in out] == ["B000000001"]
    x = out[0]
    assert x["deal_price"] == 20.0 and x["price"] == 19.9 and x["url"] == "https://www.amazon.es/dp/B000000001"
    assert con.execute("SELECT price FROM past_prices WHERE asin = 'B000000006'").fetchone()["price"] is None
    assert con.execute("SELECT source FROM amz_prices WHERE asin = 'B000000001'").fetchone()["source"] == "vuelve"
    con.execute("UPDATE amz_items SET status = 'descartado' WHERE asin = 'B000000001'")  # «No me interesa»
    assert vuelve.listing(con, CFG) == [] and "B000000001" not in vuelve.due_asins(con, CFG, 10)


def test_precios_por_lotes_los_nunca_mirados_primero(con):
    from productos import vuelve
    for i in (1, 2, 3):
        seed(con, i, f"B00000000{i}", temp=500 + i)
    vuelve.store_prices(con, ["B000000003"], [item("B000000003", 9.0)])
    assert vuelve.due_asins(con, CFG, 10) == ["B000000002", "B000000001"]  # el 3 se acaba de mirar
    assert vuelve.batch_url(["B000000001", "B000000002"]) == "https://www.amazon.es/s?k=B000000001%7CB000000002"

    class Browser:
        urls = []

        def browser(self, url, store):
            Browser.urls.append(url)
            return "<html></html>"
    st = vuelve.check_prices(con, Browser(), CFG)
    assert st == {"asked": 2, "priced": 0} and len(Browser.urls) == 1 and vuelve.due_asins(con, CFG, 10) == []


def test_cosecha_pagina_a_pagina_y_saca_el_asin(con, monkeypatch):
    from productos import chollometro, vuelve
    pages = {1: [deal(11), deal(12, merchant="Fnac")], 2: [deal(13, temp=350)]}
    monkeypatch.setattr(chollometro, "parse_results", lambda html: pages[int(html)])

    class R:
        def __init__(self, text="", loc=None):
            self.text, self.headers = text, {"Location": loc}

        def raise_for_status(self):
            pass

    class P:
        calls = []

        def get(self, url, **kw):
            P.calls.append(url)
            if "/visit/threadmain/" in url:
                tid = url.rsplit("/", 1)[1]
                return R(loc=f"https://path.chollometro.com/redirect?url=https%3A%2F%2Fwww.amazon.es%2Fdp%2FB0000000{tid}")
            return R(text=url.rsplit("page=", 1)[1])
    st = vuelve.harvest(con, P(), "https://www.chollometro.com", CFG)
    assert st == {"pages": 1, "deals": 1, "resolved": 1} and "search?q=amazon&sortBy=temp&page=1" in P.calls[0]
    assert con.execute("SELECT asin FROM past_deals WHERE thread_id = '11'").fetchone()["asin"] == "B000000011"
    st = vuelve.harvest(con, P(), "https://www.chollometro.com", CFG)  # página 2 = última: vuelve a empezar
    assert st["deals"] == 1 and con.execute("SELECT page FROM harvest WHERE query = 'amazon'").fetchone()["page"] == 0


def test_comprobacion_usa_lo_ya_leido_y_el_asin_exacto(con, monkeypatch):
    from productos import amazon_es, chollometro
    t = days(0)
    for a in ("B000000001", "B000000002", "B000000003"):
        amazon_es._upsert(con, item(a, 20.0), t, None)
    seed(con, 1, "B000000001", expired=False, age=2)  # ya leído de Chollometro y vivo: sin red
    assert amazon_es.check_es(con, None, "https://www.chollometro.com", {}, "B000000001", "Producto B000000001") == "activo"
    # título distinto pero precio parecido: se sigue el enlace y lleva al mismo ASIN
    found = [dict(deal(50, price=19.5, expired=False, age=1, title="Cargador rápido de Anker 65 W"), score=0)]
    monkeypatch.setattr(chollometro, "search_raw", lambda polite, base, q: [dict(f) for f in found])
    monkeypatch.setattr(chollometro, "query_for", lambda title, max_words=5: "anker cargador")

    class P:
        def get(self, url, **kw):
            class R:
                headers = {"Location": "https://www.amazon.es/dp/B000000002?tag=x"}
            return R()
    assert amazon_es.check_es(con, P(), "https://www.chollometro.com", {}, "B000000002", "Anker Cargador 65W") == "activo"
    assert con.execute("SELECT es_url FROM amz_items WHERE asin = 'B000000002'").fetchone()["es_url"].endswith("x-50")
    assert amazon_es.check_es(con, P(), "https://www.chollometro.com", {}, "B000000003", "Anker Cargador 65W") == "sin_chollo"


def test_aviso_solo_de_lo_libre_y_una_vez(con):
    from productos import vuelve
    seed(con, 1, "B000000001")
    vuelve.store_prices(con, ["B000000001"], [item("B000000001", 19.0)])
    sent = []
    assert vuelve.notify_new(con, vuelve.listing(con, CFG), CFG, sent.append) == 0  # sin comprobar en Chollometro
    con.execute("UPDATE amz_items SET es_status = 'pasado'")
    assert vuelve.notify_new(con, vuelve.listing(con, CFG), CFG, sent.append) == 1
    assert "🔁 Vuelve el chollo" in sent[0] and "19,00 €" in sent[0] and "fue chollo a 20,00 €" in sent[0]
    assert vuelve.notify_new(con, vuelve.listing(con, CFG), CFG, sent.append) == 0


def test_la_vista_trae_los_publicables(con, ww):
    from productos import vuelve
    seed(con, 1, "B000000001")
    vuelve.store_prices(con, ["B000000001"], [item("B000000001", 19.0)])
    d = ww.build_view()["radar"]["discover"]
    assert [x["asin"] for x in d["vuelve"]] == ["B000000001"] and d["vuelve_stats"]["products"] == 1


SHOPS = {"comeback": {**CC, "shop_checks_per_run": 5, "shops": {
    "pccomponentes": {"name": "PcComponentes", "host": "pccomponentes.com"},
    "elcorteingles": {"name": "El Corte Inglés", "host": "elcorteingles.es"},
    "fnac": {"name": "Fnac", "host": "fnac.es", "enabled": False}}}}
PCC = "https://www.pccomponentes.com/logitech-g305"


def test_otras_tiendas_solo_las_configuradas(con):
    from productos import vuelve
    n = vuelve.store(con, [deal(1, merchant="PcComponentes"), deal(2, merchant="El Corte Inglés"),
                           deal(3, merchant="Fnac"), deal(4, merchant="MediaMarkt"), deal(5)], "x", SHOPS["comeback"],
                     cfg=SHOPS)
    assert n == 3
    assert {r["thread_id"]: r["shop"] for r in con.execute("SELECT thread_id, shop FROM past_deals")} == {
        "1": "pccomponentes", "2": "elcorteingles", "5": "amazon"}
    assert vuelve.url_key(PCC + "?utm_source=x&ref=1", "pccomponentes.com") == PCC
    assert vuelve.url_key("https://www.otra.com/p", "pccomponentes.com") is None
    assert "PcComponentes" in vuelve.queries(con, SHOPS) and "Fnac" not in vuelve.queries(con, SHOPS)


def test_precio_de_otra_tienda_y_publicable(con):
    from productos import amazon_es, vuelve

    class R:
        def __init__(self, text, code=200):
            self.text, self.status_code = text, code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(self.status_code)

    class P:
        seen = []

        def get(self, url, **kw):
            self.seen.append(url)
            if "roto" in url:
                return R("", 403)
            return R('<html><head><title>Logitech G305</title><script type="application/ld+json">{"@type": "Product", '
                     '"name": "Logitech G305", "offers": {"@type": "Offer", "price": "29.99", "priceCurrency": "EUR"}}'
                     '</script></head><body></body></html>')

    vuelve.store(con, [deal(1, price=29.99, merchant="PcComponentes", title="Logitech G305"),
                       deal(2, price=10, merchant="PcComponentes"), deal(3)], "x", SHOPS["comeback"], cfg=SHOPS)
    con.execute("UPDATE past_deals SET asin = ?, resolved = 1 WHERE thread_id = '1'", (PCC,))
    con.execute("UPDATE past_deals SET asin = ?, resolved = 1 WHERE thread_id = '2'", (PCC + "-roto",))
    con.execute("UPDATE past_deals SET asin = 'B000000003', resolved = 1 WHERE thread_id = '3'")
    assert vuelve.due_asins(con, SHOPS, 10) == ["B000000003"]          # el lote de Amazon no lleva URLs
    st = vuelve.check_shop_prices(con, P(), SHOPS)
    assert st == {"shop_asked": 2, "shop_priced": 1} and "B000000003" not in "".join(P.seen)
    out = vuelve.listing(con, SHOPS)
    assert len(out) == 1 and out[0]["asin"] == PCC and out[0]["url"] == PCC
    assert out[0]["shop"] == "pccomponentes" and out[0]["merchant"] == "PcComponentes"
    assert "en PcComponentes" in vuelve.message({**out[0], "es_status": "sin_chollo"})
    assert amazon_es.listing(con, {}) == [] or all(not x["asin"].startswith("http") for x in amazon_es.listing(con, {}))
    f = {"merchant": "PcComponentes", "link_host": None}
    assert vuelve.same_shop(f, PCC) and not vuelve.same_shop({"merchant": "Amazon"}, PCC)
    assert vuelve.same_shop({"merchant": "Amazon"}, "B000000003")


def test_vigilar_un_producto_de_otra_tienda(con, ww):
    from productos import tareas, vuelve
    vuelve.store_prices(con, [PCC], [{"asin": PCC, "title": "Logitech G305", "price": 29.99, "image_url": None,
                                      "rating": None, "reviews": None}])
    con.commit()
    r = tareas.discover_act(PCC, "vigilar")
    assert r["status"] == "vigilando"
    row = con.execute("SELECT l.url, l.shop, p.title FROM listings l JOIN products p ON p.id = l.product_id "
                      "WHERE l.product_id = ?", (r["product_id"],)).fetchone()
    assert row["url"] == PCC and row["title"] == "Logitech G305"

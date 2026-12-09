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
    found = [dict(deal(50, price=19.5, expired=False, age=1, title="Otro nombre comercial"), score=0)]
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

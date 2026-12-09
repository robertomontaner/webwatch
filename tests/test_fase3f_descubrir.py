"""Fase 3f: ✨ Descubrir en amazon.es (ofertas, más vendidos, historial propio y avisos de errores de precio)."""
import json
from datetime import datetime, timedelta

import pytest

from conftest import FIX
from test_fase3_pepper import RADAR, FakePolite, db  # noqa: F401

AMAZON = {
    "enabled": True, "ofertas_every_minutes": 60, "listas_every_hours": 3, "pause_seconds": [0, 0],
    "departments": {"tecnologia": [599371031]}, "lists": {"tecnologia": ["electronics"]},
    "list_kinds": ["mas_vendidos"], "es_check_per_run": 3,
    "signals": {"drop_trusted": 0.25, "error_discount_trusted": 0.5, "error_discount": 0.7, "error_vs_median": 0.5,
                "drop_vs_min": 0.05, "rise_positions": 5, "enter_top": 20, "min_rating": 4.0, "min_reviews": 50},
    "notify": {"enabled": True, "max_per_run": 5, "again_drop": 0.1},
}
OFERTAS = (FIX / "amazon_ofertas.html").read_text()
LISTA = (FIX / "amazon_mas_vendidos.html").read_text()
BUSQUEDA = (FIX / "amazon_busqueda_switch.html").read_text()


def ago(hours):
    return (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def con(ww, data):
    from productos.db import connect
    c = connect()
    c.isolation_level = None
    yield c
    c.close()


def test_lee_las_ofertas_del_json_de_la_pagina(ww):
    from productos.amazon_es import parse_deals
    items = parse_deals(OFERTAS)
    assert len(items) == 30
    spot = next(x for x in items if x["asin"] == "B0C2S2J7JP")
    assert spot["price"] == 44.99 and spot["basis_price"] == 119.99 and spot["basis_label"] == "Recomendado"
    assert spot["badge"] == "Oferta flash" and spot["rating"] == 4.6 and spot["reviews"] == 23940
    assert spot["image_url"].startswith("https://m.media-amazon.com/images/I/")


def test_lee_mas_vendidos(ww):
    from productos.amazon_es import parse_list
    items = parse_list(LISTA)
    assert len(items) == 12 and [x["rank"] for x in items[:3]] == [1, 2, 3]
    assert items[0]["asin"] == "B00NTCH52W" and items[0]["price"] == 7.53 and items[0]["reviews"] > 1000


def _deal(asin="B000000001", price=40.0, basis=100.0, label="Mediano", badge=None, reviews=500, title="Aspiradora sin cable X9"):
    return {"asin": asin, "title": title, "price": price, "basis_price": basis, "basis_label": label, "badge": badge,
            "rating": 4.5, "reviews": reviews, "image_url": None}


def _one(con, asin="B000000001"):
    from productos import amazon_es
    return next(x for x in amazon_es.listing(con, AMAZON) if x["asin"] == asin)


def test_senales_error_y_bajada_solo_con_referencia_fiable(con):
    from productos import amazon_es
    amazon_es.store_deals(con, [_deal(price=45, label="Mediano", badge="Oferta flash")], "tecnologia")
    it = _one(con)
    assert {"error", "flash"} <= set(it["signals"]) and it["discount"] == 0.55
    amazon_es.store_deals(con, [_deal(price=70, label="Mediano")], "tecnologia")
    assert _one(con)["signals"] == ["bajada"]  # −30 % sobre su precio mediano: bajada de verdad
    # sobre el «recomendado» del fabricante (inflado) un −55 % no es nada
    amazon_es.store_deals(con, [_deal(price=45, label="Recomendado")], "tecnologia")
    assert _one(con)["signals"] == []


def test_bajada_y_error_con_el_historial_propio(con):
    from productos import amazon_es
    amazon_es.store_deals(con, [_deal(price=100, basis=None)], "tecnologia")
    for h, p in ((72, 100), (48, 98), (24, 101)):
        con.execute("INSERT INTO amz_prices (asin, at, price, source) VALUES ('B000000001', ?, ?, 'ofertas')", (ago(h), p))
    amazon_es.store_deals(con, [_deal(price=90, basis=None)], "tecnologia")
    it = _one(con)
    assert "bajada" in it["signals"] and "error" not in it["signals"] and it["min_before"] == 98
    amazon_es.store_deals(con, [_deal(price=45, basis=None)], "tecnologia")
    assert "error" in _one(con)["signals"]  # la mitad de lo que suele costar


def test_sube_en_mas_vendidos_entre_lecturas(con):
    from productos import amazon_es
    a = {"asin": "B000000002", "title": "Cable USB-C", "price": 9.99, "rating": 4.6, "reviews": 900, "image_url": None}
    amazon_es.store_list(con, "mas_vendidos", "electronics", [dict(a, rank=25)], "tecnologia")
    assert "sube" not in _one(con, "B000000002")["signals"]  # primera lectura: no hay con qué comparar
    amazon_es.store_list(con, "mas_vendidos", "electronics", [dict(a, rank=12)], "tecnologia")
    it = _one(con, "B000000002")
    assert "sube" in it["signals"] and it["rank_move"] == 13
    b = dict(a, asin="B000000003")
    amazon_es.store_list(con, "mas_vendidos", "electronics", [dict(b, rank=4)], "tecnologia")
    assert _one(con, "B000000003")["rank_move"] == "entra"


def test_secciones_de_descubrir_sin_genericos(con):
    from productos import amazon_es
    amazon_es.store_deals(con, [_deal(price=45), _deal(asin="B000000004", price=45, reviews=3),
                                _deal(asin="B000000005", price=90)], "tecnologia")
    sec = amazon_es.sections(amazon_es.listing(con, AMAZON), AMAZON)
    assert [x["asin"] for x in sec["bajadas"]] == ["B000000001"]  # sin opiniones o sin bajada: fuera
    assert sec["tendencias"] == []


def test_avisos_solo_errores_comprobados_y_una_vez(con):
    from productos import amazon_es
    amazon_es.store_deals(con, [_deal(price=40), _deal(asin="B000000004", price=40, reviews=3),
                                _deal(asin="B000000006", price=70)], "tecnologia")
    items = amazon_es.listing(con, AMAZON)
    assert amazon_es.to_notify(items, AMAZON) == []  # sin buscar aún en Chollometro
    con.execute("UPDATE amz_items SET es_status = 'sin_chollo'")
    sent = []
    assert amazon_es.notify_new(con, amazon_es.listing(con, AMAZON), AMAZON, sent.append) == 1  # ni el de 3 opiniones ni la bajada normal
    assert "💥 Posible error de precio" in sent[0] and "https://www.amazon.es/dp/B000000001" in sent[0]
    assert amazon_es.notify_new(con, amazon_es.listing(con, AMAZON), AMAZON, sent.append) == 0  # una vez
    amazon_es.store_deals(con, [_deal(price=30)], "tecnologia")  # baja otro 25 %: se vuelve a avisar
    assert amazon_es.notify_new(con, amazon_es.listing(con, AMAZON), AMAZON, sent.append) == 1
    con.execute("UPDATE amz_items SET es_status = 'activo', notified_price = NULL")
    assert amazon_es.to_notify(amazon_es.listing(con, AMAZON), AMAZON) == []  # ya publicado: no


class FakeAmazon:
    pages = []
    captcha = False

    def __init__(self, defaults=None):
        pass

    def browser(self, url, store):
        FakeAmazon.pages.append(url)
        if FakeAmazon.captcha:
            return "<form action='/errors/validateCaptcha'>Introduce los caracteres que ves</form>"
        if "/s?k=" in url:
            return BUSQUEDA
        return OFERTAS if "/deals" in url else LISTA

    def close(self):
        pass


@pytest.fixture
def radar(ww, data, monkeypatch):
    from nucleo import base, fetch
    from productos import ajustes, fx, tareas
    (data / "config.json").write_text(json.dumps({"watches": [], "notify_desktop": False,
                                                  "telegram": {"enabled": False}, "csv": {"enabled": False}}))
    cfg = json.loads(json.dumps(RADAR))
    cfg["amazon"] = json.loads(json.dumps(AMAZON))
    cfg["es_check"] = {"min_score": 0.6}
    monkeypatch.setattr(ajustes, "load", lambda: cfg)
    monkeypatch.setattr(tareas, "Polite", FakePolite)
    monkeypatch.setattr(fetch, "Fetcher", FakeAmazon)
    monkeypatch.setattr(base, "has_playwright", lambda: True)
    monkeypatch.setattr(fx, "rates", lambda fallback=None: {"GBP": 1.2})
    monkeypatch.setattr(tareas, "_send_discover", lambda t: None)
    FakePolite.calls, FakePolite.blocked = [], None
    FakeAmazon.pages, FakeAmazon.captcha = [], False
    return tareas


def test_radar_lee_amazon_y_comprueba_en_chollometro(radar, data, ww):
    res = radar.run_due(force=["amazon:ofertas", "amazon:listas"])
    assert res["amazon:ofertas"] == {"ofertas:599371031": 30}
    assert res["amazon:listas"] == {"mas_vendidos:electronics": 12}
    assert len(FakeAmazon.pages) == 2 and "discounts-widget" in FakeAmazon.pages[0]
    checked = res["discover_check"]["checked"]  # solo las bajadas se buscan en Chollometro
    searches = sum("chollometro.com/search" in u for u in FakePolite.calls)
    assert 0 < checked <= 3 and checked <= searches <= checked * 3  # hasta 3 búsquedas por producto
    view = ww.build_view()["radar"]["discover"]
    assert set(view) >= {"bajadas", "tendencias", "chollometro", "done"}


def test_captcha_de_amazon_pausa_y_no_insiste(radar, data):
    FakeAmazon.captcha = True
    res = radar.run_due(force=["amazon:ofertas"])
    assert res["amazon:ofertas"].startswith("bloqueo")
    h = db(data).execute("SELECT paused_until FROM source_health WHERE source = 'amazon_es'").fetchone()
    assert h["paused_until"]
    FakeAmazon.pages = []
    assert radar.run_due(force=["amazon:ofertas", "amazon:listas"]) == {"amazon:ofertas": "en pausa",
                                                                        "amazon:listas": "en pausa"}
    assert FakeAmazon.pages == []


def test_vigilar_desde_descubrir_y_comprobar_a_mano(radar, data, ww):
    radar.run_due(force=["amazon:ofertas"])
    r = ww.Handler.route(None, "/api/discover/act", {"asin": "B0C2S2J7JP", "action": "vigilar"})
    assert r["status"] == "vigilando"
    c = db(data)
    p = c.execute("SELECT status, asin FROM products WHERE id = ?", (r["product_id"],)).fetchone()
    assert p["status"] == "vigilando" and p["asin"] == "B0C2S2J7JP"
    assert c.execute("SELECT url FROM listings WHERE product_id = ?", (r["product_id"],)).fetchone()["url"] \
        == "https://www.amazon.es/dp/B0C2S2J7JP"
    r = ww.Handler.route(None, "/api/discover/recheck", {"asin": "B09B94956P"})
    assert r["es_status"] == "sin_chollo" and r["message"].startswith("🥇")
    ww.Handler.route(None, "/api/discover/act", {"asin": "B09B94956P", "action": "descartar"})
    done = {x["asin"]: x["status"] for x in ww.build_view()["radar"]["discover"]["done"]}
    assert done == {"B0C2S2J7JP": "vigilando", "B09B94956P": "descartado"}


def test_marcar_ya_publicado_manda_sobre_la_busqueda(radar, data, ww):
    radar.run_due(force=["amazon:ofertas"])
    ww.Handler.route(None, "/api/discover/act", {"asin": "B09B94956P", "action": "publicado"})
    r = ww.Handler.route(None, "/api/discover/recheck", {"asin": "B09B94956P"})  # la búsqueda no lo encuentra…
    assert r["es_status"] == "activo"  # …pero lo marcaste tú
    it = db(data).execute("SELECT es_status, es_manual FROM amz_items WHERE asin = 'B09B94956P'").fetchone()
    assert it["es_status"] == "activo" and it["es_manual"] == 1
    ww.Handler.route(None, "/api/discover/act", {"asin": "B09B94956P", "action": "no_publicado"})
    it = db(data).execute("SELECT es_status, es_manual FROM amz_items WHERE asin = 'B09B94956P'").fetchone()
    assert it["es_status"] is None and it["es_manual"] == 0
    assert ww.Handler.route(None, "/api/discover/recheck", {"asin": "B09B94956P"})["es_status"] == "sin_chollo"


def test_busquedas_de_chollometro_sin_cifras_basura_ni_relleno(ww):
    from productos import chollometro as ch
    t = "Sony WH-CH530 Auriculares inalambricos Bluetooth - Negro | Ligeros, 10 min carga, 360 Reality Audio"
    assert ch.model_token(t) == "ch530" and ch.queries_for(t)[1] == "sony ch530"
    assert ch.model_token("PNY 64GB Elite C10 U1 microSDXC 8000mAh") is None  # medidas y siglas cortas no son modelo
    relleno = [{"title": "Back Then para Playstation 5 y PC GRATIS"}, {"title": "-10€ en la app IKEA"}]
    assert ch.relevant(t, relleno) == []  # lo que Chollometro devuelve cuando no encuentra nada
    assert ch.relevant(t, relleno + [{"title": "Auriculares Bluetooth Sony WH-CH530 en TODOS los colores"}])
    assert ch.same_model(t, "Sony WH-CH530 Auriculares inalambricos Bluetooth - Blanco")  # otro color: mismo chollo
    assert not ch.same_model(t, "Sony WH-CH535 Auriculares de diadema")
    assert ch.has_brand(t) and not ch.has_brand("Auriculares Bluetooth Inalambricos 5.3 con Sonido Hi-Fi")

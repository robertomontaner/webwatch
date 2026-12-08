"""Fase 3f: ✨ Descubrir en amazon.es (ofertas, más vendidos, historial propio, gustos y avisos)."""
import json
from datetime import datetime, timedelta

import pytest

from conftest import FIX
from test_fase3_pepper import RADAR, FakePolite, db  # noqa: F401

AMAZON = {
    "enabled": True, "ofertas_every_minutes": 60, "listas_every_hours": 3, "pause_seconds": [0, 0],
    "departments": {"tecnologia": [599371031]}, "lists": {"tecnologia": ["electronics"]},
    "list_kinds": ["mas_vendidos"], "es_check_per_run": 3,
    "signals": {"discount": 0.3, "error_discount_trusted": 0.5, "error_discount": 0.7, "error_vs_median": 0.5,
                "drop_vs_min": 0.05, "rise_positions": 5, "enter_top": 20, "min_interest": 3, "min_rating": 3.8,
                "min_reviews": 20},
    "notify": {"enabled": True, "max_per_run": 5, "again_drop": 0.1},
}
OFERTAS = (FIX / "amazon_ofertas.html").read_text()
LISTA = (FIX / "amazon_mas_vendidos.html").read_text()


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
    items, _ = amazon_es.listing(con, AMAZON)
    return next(x for x in items if x["asin"] == asin)


def test_senales_de_descuento_error_y_flash(con):
    from productos import amazon_es
    amazon_es.store_deals(con, [_deal(price=45, label="Mediano", badge="Oferta flash")], "tecnologia")
    it = _one(con)
    assert {"error", "descuento", "flash"} <= set(it["signals"]) and it["discount"] == 0.55
    # sobre el «recomendado» del fabricante hace falta más descuento para hablar de error
    amazon_es.store_deals(con, [_deal(price=45, label="Recomendado")], "tecnologia")
    it = _one(con)
    assert "error" not in it["signals"] and "descuento" in it["signals"] and "flash" not in it["signals"]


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


def test_te_puede_gustar_aprende_de_busquedas_y_descartes(con):
    from productos import amazon_es, gustos
    amazon_es.store_deals(con, [_deal(price=95, basis=100, title="Rowenta aspiradora sin cable X-Force"),
                                _deal(asin="B000000009", price=95, basis=100, title="Funda móvil")], "tecnologia")
    assert "gusta" not in _one(con)["signals"]
    gustos.log_search(con, "aspiradora sin cable")
    it = _one(con)
    assert "gusta" in it["signals"] and it["matched"][0] == "aspiradora"
    assert "gusta" not in _one(con, "B000000009")["signals"]
    assert gustos.profile(con)["top"][0] == "aspiradora"
    amazon_es.act(con, "B000000001", "descartar")
    assert gustos.profile(con)["terms"]["rowenta"] < 0  # «No me interesa» resta


def test_avisos_solo_comprobados_con_opiniones_y_una_vez(con):
    from productos import amazon_es
    amazon_es.store_deals(con, [_deal(price=40), _deal(asin="B000000004", price=40, reviews=3)], "tecnologia")
    items, _ = amazon_es.listing(con, AMAZON)
    assert amazon_es.to_notify(items, AMAZON) == []  # sin buscar aún en Chollometro
    con.execute("UPDATE amz_items SET es_status = 'sin_chollo'")
    items, _ = amazon_es.listing(con, AMAZON)
    sent = []
    assert amazon_es.notify_new(con, items, AMAZON, sent.append) == 1  # el de 3 opiniones, no
    assert "💥 Posible error de precio" in sent[0] and "https://www.amazon.es/dp/B000000001" in sent[0]
    assert "🥇 Libre en Chollometro" in sent[0]
    items, _ = amazon_es.listing(con, AMAZON)
    assert amazon_es.notify_new(con, items, AMAZON, sent.append) == 0  # una vez
    amazon_es.store_deals(con, [_deal(price=30)], "tecnologia")  # baja otro 25 %: se vuelve a avisar
    items, _ = amazon_es.listing(con, AMAZON)
    assert amazon_es.notify_new(con, items, AMAZON, sent.append) == 1
    con.execute("UPDATE amz_items SET es_status = 'activo', notified_price = NULL")
    items, _ = amazon_es.listing(con, AMAZON)
    assert amazon_es.to_notify(items, AMAZON) == []  # ya publicado: no


class FakeAmazon:
    pages = []
    captcha = False

    def __init__(self, defaults=None):
        pass

    def browser(self, url, store):
        FakeAmazon.pages.append(url)
        if FakeAmazon.captcha:
            return "<form action='/errors/validateCaptcha'>Introduce los caracteres que ves</form>"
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
    assert res["discover_check"]["checked"] == 3
    assert sum("chollometro.com/search" in u for u in FakePolite.calls) == 3
    view = ww.build_view()["radar"]["discover"]
    assert len(view["items"]) == 40 and view["items"][0]["nota"] >= view["items"][-1]["nota"]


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

"""Fase 3: lector de Pepper, enlace con ASIN, precios objetivo, tareas programadas y candidatos."""
import json
import sqlite3

import pytest

from conftest import FIX

RADAR = {
    "categories": {"tecnologia": {"keywords": ["micro sd", "cargador"]}, "hogar_limpieza": {"keywords": ["mundspülung"]},
                   "juegos": {"keywords": ["ps5"]}},
    "pepper": {"enabled": True, "merchants": ["amazon"], "max_resolves_per_run": 15, "pause_seconds": [0, 0],
               "refresh": {"every_hours": 6, "max_per_run": 20, "max_age_days": 3},
               "sites": {
                   "chollometro": {"base": "https://www.chollometro.com", "image_host": "static.chollometro.com", "feeds": ["/rss/hot"], "every_minutes": 30,
                                   "min_temperature": 150, "country": "ES", "category_map": {"Gaming": "juegos"}},
                   "mydealz": {"base": "https://www.mydealz.de", "feeds": ["/rss/hot"], "every_minutes": 20,
                               "min_temperature": 300, "country": "DE", "category_map": {}},
                   "hotukdeals": {"base": "https://www.hotukdeals.com", "feeds": ["/rss/hot"], "every_minutes": 30,
                                  "min_temperature": 300, "country": "GB", "category_map": {}}}},
    "targets": {"chollometro_min_temperature": 150, "foreign_fallback": True},
    "fx_fallback": {"GBP": 1.2},
}
REDIRECT = "https://path.{host}/pepper/redirect?url=https%3A%2F%2Fwww.{amz}%2Fdp%2F{asin}%3Fsmid%3DX&tag=ugc"
ASINS = {"2106861": ("amazon.es", "B0GJDT9TWS"), "2854126": ("amazon.de", "B0C3CZX7GS"),
         "5042584": ("amazon.co.uk", "B07WF7L8BK")}


class Resp:
    def __init__(self, status=200, text="", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}
        self.content = text.encode()

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakePolite:
    """Sirve las fixtures. Cuenta las peticiones; con blocked=host simula un bloqueo."""
    calls = []
    blocked = None

    def __init__(self, pause=None, **kw):
        pass

    def get(self, url, allow_redirects=True, **kw):
        from nucleo.fetch import Blocked
        FakePolite.calls.append(url)
        for site in ("chollometro", "mydealz", "hotukdeals"):
            if site in url and FakePolite.blocked == site:
                raise Blocked(f"{site} responde 429")
            if site in url and url.endswith("/rss/hot"):
                return Resp(text=(FIX / f"pepper_{site}_hot.xml").read_text())
        if "chollometro.com/search?q=" in url:  # búsqueda real de «Long Gone Days» (4 resultados)
            return Resp(text=(FIX / "chollometro_busqueda.html").read_text())
        if "/visit/threadmain/" in url:
            tid = url.rsplit("/", 1)[-1]
            if tid in ASINS:
                amz, asin = ASINS[tid]
                return Resp(302, headers={"Location": REDIRECT.format(host="x", amz=amz, asin=asin)})
            return Resp(302, headers={"Location": "https://path.x/pepper/redirect?url=https%3A%2F%2Fwww.otra.es%2Fp"})
        if "/ofertas/" in url or "/deals/" in url:
            return Resp(text=(FIX / "pepper_deal_page.html").read_text())
        return Resp(404)


@pytest.fixture
def radar(ww, data, monkeypatch):
    from productos import ajustes, fx, tareas
    (data / "config.json").write_text(json.dumps({"watches": [], "notify_desktop": False,
                                                  "telegram": {"enabled": False}, "csv": {"enabled": False}}))
    monkeypatch.setattr(ajustes, "load", lambda: json.loads(json.dumps(RADAR)))
    monkeypatch.setattr(tareas, "Polite", FakePolite)
    monkeypatch.setattr(fx, "rates", lambda fallback=None: {"GBP": 1.2})
    FakePolite.calls, FakePolite.blocked = [], None
    return tareas


def db(data):
    con = sqlite3.connect(data / "productos.db")
    con.row_factory = sqlite3.Row
    return con


# ---------------------------------------------------------------- parsers
def test_parse_feed_saca_grados_tienda_precio_y_categoria(ww):
    from productos.pepper import parse_feed
    items = parse_feed((FIX / "pepper_chollometro_hot.xml").read_text())
    assert len(items) == 5
    d = items[0]
    assert d["external_id"] == "2106861" and d["temperature"] == 184.0
    assert d["title"].startswith("Long Gone Days") and "°" not in d["title"]
    assert d["merchant"] == "Amazon" and d["price"] == 39.42 and d["currency"] == "EUR"
    assert d["category_raw"] == "Gaming" and d["posted_at"].startswith("2026-12-07")
    uk = parse_feed((FIX / "pepper_hotukdeals_hot.xml").read_text())
    assert any(x["currency"] == "GBP" and x["price"] for x in uk)


def test_redireccion_y_asin(ww):
    from productos.pepper import asin_from_url, shop_url_from_redirect
    loc = REDIRECT.format(host="mydealz.de", amz="amazon.de", asin="B0C3CZX7GS")
    shop = shop_url_from_redirect(loc)
    assert shop == "https://www.amazon.de/dp/B0C3CZX7GS?smid=X" and asin_from_url(shop) == "B0C3CZX7GS"
    assert asin_from_url("https://www.amazon.co.uk/Dummy-VINYL/dp/B00004WNFZ?x=1") == "B00004WNFZ"
    assert asin_from_url("https://www.pccomponentes.com/x") is None
    assert shop_url_from_redirect(None) is None


def test_temperatura_del_hilo_principal_no_la_de_la_barra(ww):
    from productos.pepper import temperature_from_page
    page = (FIX / "pepper_deal_page.html").read_text()
    assert temperature_from_page(page, "2106861") == 183.74
    assert temperature_from_page(page, "999") is None


def test_challenge_no_salta_por_nombrar_recaptcha(ww):
    from nucleo.fetch import CHALLENGE_SIGNS
    page = (FIX / "pepper_deal_page.html").read_text()
    assert not any(m in page for m in CHALLENGE_SIGNS)


# ---------------------------------------------------------------- tarea completa
def test_radar_crea_candidatos_con_objetivo(radar, data):
    res = radar.run_due()
    assert set(res) >= {"pepper:chollometro", "pepper:mydealz", "pepper:hotukdeals"}
    con = db(data)
    assert con.execute("SELECT COUNT(*) FROM sightings").fetchone()[0] == 15
    prods = {r["asin"]: dict(r) for r in con.execute("SELECT * FROM products")}
    # Chollometro (Gaming → juegos, Amazon): verificado en amazon.es, objetivo = su precio
    es = prods["B0GJDT9TWS"]
    assert es["status"] == "candidato" and es["asin_verified"] == 1 and es["category"] == "juegos"
    assert es["target_price"] == 39.42 and es["target_source"] == "chollometro"
    # mydealz (palabra clave «Mundspülung»): sin verificar en amazon.es, objetivo orientativo
    de = prods["B0C3CZX7GS"]
    assert de["asin_verified"] == 0 and de["target_source"] == "mydealz" and de["category"] == "hogar_limpieza"
    # hotukdeals en libras → euros
    uk = con.execute("SELECT price_seen, currency, price_eur FROM sightings WHERE source = 'hotukdeals' "
                     "AND title LIKE 'KOOTION%'").fetchone()
    assert uk["currency"] == "GBP" and uk["price_eur"] == round(uk["price_seen"] * 1.2, 2)
    # Solo se piden enlaces de los de Amazon con categoría; nunca a Amazon
    visits = [u for u in FakePolite.calls if "/visit/" in u]
    assert visits and not any("amazon." in u for u in FakePolite.calls)
    jobs = {r["name"]: r for r in con.execute("SELECT * FROM jobs")}
    assert jobs["pepper:mydealz"]["last_ok"] == 1 and jobs["pepper:mydealz"]["next_run_at"] > jobs["pepper:mydealz"]["last_run_at"]


def test_radar_es_idempotente_y_respeta_horarios(radar, data):
    radar.run_due()
    n = len(FakePolite.calls)
    assert radar.run_due() == {}  # a ninguna le toca todavía
    assert len(FakePolite.calls) == n and not radar.has_due()
    radar.run_due(force=["pepper:chollometro"])
    con = db(data)
    assert con.execute("SELECT COUNT(*) FROM sightings").fetchone()[0] == 15
    assert con.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 3
    assert not [u for u in FakePolite.calls[n:] if "/visit/" in u]  # ya estaban enlazados


def test_relectura_sube_temperatura_maxima(radar, data):
    radar.run_due()
    con = db(data)
    con.execute("UPDATE sightings SET refreshed_at = NULL")
    con.commit()
    radar.run_due(force=["pepper_refresh"])
    t = con.execute("SELECT temperature, temperature_max, refreshed_at FROM sightings WHERE external_id = '2106861'").fetchone()
    assert t["temperature"] == 183.74 and t["temperature_max"] == 184.0 and t["refreshed_at"]


def test_bloqueo_pausa_la_fuente_y_no_insiste(radar, data, monkeypatch):
    avisos = []
    monkeypatch.setattr(radar, "_notify_pause", lambda src, msg, until: avisos.append((src, until)))
    FakePolite.blocked = "mydealz"
    res = radar.run_due()
    assert "bloqueo" in res["pepper:mydealz"] and avisos[0][0] == "mydealz"
    con = db(data)
    h = con.execute("SELECT * FROM source_health WHERE source = 'mydealz'").fetchone()
    assert h["ok"] == 0 and h["paused_until"] > h["last_run_at"]
    FakePolite.blocked = None
    n = len(FakePolite.calls)
    res = radar.run_due(force=["pepper:mydealz"])
    assert res["pepper:mydealz"] == "en pausa" and len(FakePolite.calls) == n
    assert con.execute("SELECT ok FROM source_health WHERE source = 'chollometro'").fetchone()[0] == 1


def test_objetivo_manual_no_se_toca(radar, data, ww):
    radar.run_due()
    con = db(data)
    pid = con.execute("SELECT id FROM products WHERE asin = 'B0GJDT9TWS'").fetchone()[0]
    con.execute("UPDATE products SET target_price = 30, target_source = 'manual' WHERE id = ?", (pid,))
    con.commit()
    radar.run_due(force=["pepper:chollometro"])
    assert con.execute("SELECT target_price FROM products WHERE id = ?", (pid,)).fetchone()[0] == 30


# ---------------------------------------------------------------- candidatos y panel
def test_candidatos_listado_y_acciones(radar, data, ww):
    radar.run_due()
    cands = ww.candidatos.listing()
    assert len(cands) == 3
    de = next(c for c in cands if c["asin"] == "B0C3CZX7GS")
    assert de["sources"][0]["source"] == "mydealz"
    es = next(c for c in cands if c["asin"] == "B0GJDT9TWS")
    assert es["url_es"] == "https://www.amazon.es/dp/B0GJDT9TWS"

    ww.Handler.route(None, "/api/product/act", {"id": es["id"], "action": "vigilar"})
    w = ww.find_watch(f"p{es['id']}")
    assert w and w["url"] == "https://www.amazon.es/dp/B0GJDT9TWS" and w["below"] == 39.42 and w["enabled"]
    ww.Handler.route(None, "/api/product/act", {"id": de["id"], "action": "no_vigilar"})
    assert {c["asin"] for c in ww.candidatos.listing()} == {"B07WF7L8BK"}
    con = db(data)
    assert [r[0] for r in con.execute("SELECT action FROM feedback ORDER BY id")] == ["vigilar", "no_vigilar"]
    # un «no vigilar» no vuelve como candidato aunque reaparezca en Pepper
    radar.run_due(force=["pepper:mydealz"])
    assert con.execute("SELECT status FROM products WHERE id = ?", (de["id"],)).fetchone()[0] == "no_vigilar"
    view = ww.build_view()
    assert len(view["radar"]["candidates"]) == 1 and view["radar"]["min_temp"]["chollometro"] == 150


def test_tick_lanza_el_radar(radar, data, ww, monkeypatch):
    monkeypatch.setattr(ww, "online", lambda: True)
    ww.cmd_tick(None)
    assert db(data).execute("SELECT COUNT(*) FROM sightings").fetchone()[0] == 15
    assert not ww.radar_due()


def test_radar_yaml_del_usuario_se_mezcla(ww, data):
    from productos import ajustes
    cfg = ajustes.load()  # primera vez: copia la de fábrica
    assert (data / "radar.yaml").exists() and list(cfg["pepper"]["sites"]) == ["chollometro"]
    assert cfg["pepper"]["sites_off"] == ["mydealz", "hotukdeals"] and cfg["notify_telegram"] is True
    (data / "radar.yaml").write_text("pepper:\n  sites:\n    mydealz:\n      enabled: true\n      min_temperature: 500\n")
    cfg = ajustes.load()
    assert cfg["pepper"]["sites"]["mydealz"]["min_temperature"] == 500
    assert cfg["pepper"]["sites"]["mydealz"]["feeds"] == ["/rss/hot"]  # lo demás, de fábrica
    (data / "radar.yaml").write_text("pepper: [roto")
    with pytest.raises(ValueError):
        ajustes.load()


def test_webs_apagadas_no_se_leen_ni_salen(radar, data, ww, monkeypatch):
    from productos import ajustes
    radar.run_due(force=["pepper:mydealz", "pepper:chollometro", "pepper:hotukdeals"])
    cfg = json.loads(json.dumps(RADAR))
    for s in ("mydealz", "hotukdeals"):
        cfg["pepper"]["sites"][s]["enabled"] = False
    monkeypatch.setattr(ajustes, "load", lambda: ajustes._active(json.loads(json.dumps(cfg))))
    assert [n for n, *_ in radar._jobs(ajustes.load()) if n.startswith("pepper:")] == ["pepper:chollometro"]
    r = ww.build_view()["radar"]
    assert r["foreign"] is False and [c["asin"] for c in r["candidates"]] == ["B0GJDT9TWS"]


def test_telegram_del_radar_se_puede_apagar(radar, data, ww, monkeypatch):
    from productos import ajustes
    sent = []
    monkeypatch.setattr(ww, "notify_telegram", lambda cfg, text, **kw: sent.append(text))
    monkeypatch.setattr(ww, "notify_desktop", lambda *a, **kw: None)
    cfg = json.loads(json.dumps(RADAR))
    cfg["notify_telegram"] = False
    monkeypatch.setattr(ajustes, "load", lambda: cfg)
    radar._send_interest("🎯 x\ny")
    assert sent == []
    cfg["notify_telegram"] = True
    radar._send_interest("🎯 x\ny")
    radar._notify_pause("amazon_es", "captcha", "2026-12-10 08:00:00")  # las pausas, solo en el escritorio
    assert len(sent) == 1

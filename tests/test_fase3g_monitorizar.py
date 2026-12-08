"""Fase 3g: 🎯 Monitorizar (intereses buscados en amazon.es y Chollometro, relevancia y avisos de bajada)."""
from conftest import FIX
from test_fase3_pepper import FakePolite, db  # noqa: F401
from test_fase3f_descubrir import FakeAmazon, con, radar  # noqa: F401  (fixtures)

BUSQUEDA = (FIX / "amazon_busqueda_switch.html").read_text()


def test_busqueda_de_amazon_sin_patrocinados(ww):
    from productos.intereses import parse_search
    items = parse_search(BUSQUEDA)
    assert len(items) == 18 and items[0]["asin"] == "B0HCPTNRZJ" and items[0]["price"] == 499.0
    assert items[0]["reviews"] == 311 and next(x for x in items if x["asin"] == "B0F2J4SYJ2")["reviews"] == 2000


def test_switch_trae_consolas_no_juegos_ni_fundas(ww):
    from productos.intereses import parse_search, relevant
    it = {"exclude": None, "min_price": None, "max_price": None}
    rel, (lo, hi) = relevant(parse_search(BUSQUEDA), it)
    titles = [x["title"] for x in rel]
    assert lo == 199.6 and hi is None and len(rel) == 10
    assert not any(w in t.lower() for t in titles for w in ("funda", "controller", "mario kart", "donkey"))
    rel, _ = relevant(parse_search(BUSQUEDA), dict(it, exclude="lite, bundle", max_price=500))
    assert all("Lite" not in x["title"] and x["price"] <= 500 for x in rel)


def test_buscar_crea_interes_y_lo_busca_ya(radar, data, ww):
    r = ww.Handler.route(None, "/api/monitor/search", {"q": "consola nintendo switch 2"})
    assert r["ok"] and "10 en amazon.es" in r["message"]
    assert any("/s?k=consola+nintendo+switch+2" in u for u in FakeAmazon.pages)
    m = ww.build_view()["radar"]["monitor"]["interests"]
    assert len(m) == 1 and m[0]["origin"] == "busqueda" and len(m[0]["hits"]) == 10 and m[0]["best"] == 219.0
    # repetir la búsqueda no duplica
    ww.Handler.route(None, "/api/monitor/search", {"q": "Consola Nintendo Switch 2"})
    assert len(ww.build_view()["radar"]["monitor"]["interests"]) == 1


def test_no_es_esto_editar_y_borrar(radar, data, ww):
    ww.Handler.route(None, "/api/monitor/search", {"q": "consola nintendo switch 2"})
    i = ww.build_view()["radar"]["monitor"]["interests"][0]
    ww.Handler.route(None, "/api/monitor/act", {"action": "hide", "id": i["id"], "kind": "amazon", "ref": "B092JL5NS2"})
    ww.Handler.route(None, "/api/monitor/act", {"action": "edit", "id": i["id"], "exclude": "bundle", "max_price": "520"})
    hits = ww.build_view()["radar"]["monitor"]["interests"][0]["hits"]
    refs = {h["ref"] for h in hits}
    assert "B092JL5NS2" not in refs and "B0FK8TQP47" not in refs  # oculto a mano y por precio (619,90)
    ww.Handler.route(None, "/api/monitor/act", {"action": "edit", "id": i["id"], "exclude": "", "max_price": ""})
    refs = {h["ref"] for h in ww.build_view()["radar"]["monitor"]["interests"][0]["hits"]}
    assert "B0FK8TQP47" in refs and "B092JL5NS2" not in refs  # «No es esto» no vuelve
    ww.Handler.route(None, "/api/monitor/act", {"action": "delete", "id": i["id"]})
    assert ww.build_view()["radar"]["monitor"]["interests"] == []


def test_aviso_cuando_baja_y_solo_una_vez(radar, data, ww, monkeypatch):
    sent = []
    monkeypatch.setattr(radar, "_send_interest", sent.append)
    ww.Handler.route(None, "/api/monitor/search", {"q": "consola nintendo switch 2"})
    c = db(data)
    c.execute("UPDATE interests SET last_run_at = NULL")
    c.execute("UPDATE interest_hits SET min_seen = 600 WHERE ref = 'B0HCPTNRZJ'")  # antes estaba a 600 €
    c.commit()
    radar.run_due(force=["intereses"])
    assert len(sent) == 1 and "B0HCPTNRZJ" in sent[0] and "📉 Baja" in sent[0]
    c.execute("UPDATE interests SET last_run_at = NULL")
    c.commit()
    radar.run_due(force=["intereses"])
    assert len(sent) == 1


def test_intereses_salen_de_las_busquedas_y_alertas_antiguas(ww, data):
    import sqlite3
    from productos import db as pdb
    con = sqlite3.connect(data / "productos.db")
    con.executescript(";".join(f"BEGIN;{m}PRAGMA user_version = {n};COMMIT" for n, m in enumerate(pdb.MIGRATIONS[:7], 1)))
    con.execute("INSERT INTO alerts (query, created_at) VALUES ('robot aspirador', datetime('now'))")
    con.execute("INSERT INTO search_log (query, at) VALUES ('freidora de aire', datetime('now', 'localtime'))")
    con.execute("INSERT INTO search_log (query, at) VALUES ('Freidora de aire ', datetime('now', 'localtime'))")
    con.commit()
    con.close()
    with pdb.session() as c:
        qs = sorted(r["query"] for r in c.execute("SELECT query FROM interests"))
    assert qs == ["freidora de aire", "robot aspirador"]

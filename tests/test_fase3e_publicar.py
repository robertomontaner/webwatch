"""Fase 3e: modo «para publicar» (carriles, comprobación inmediata, aviso y «¿Sigue libre?»)."""
from datetime import datetime, timedelta

from test_fase3_pepper import db, radar  # noqa: F401  (fixture)


def test_carriles(ww):
    from productos.publicar import lane_of
    assert lane_of({"mydealz"}, True, "sin_chollo") == "publicar"
    assert lane_of({"mydealz"}, True, "pasado") == "publicar"
    assert lane_of({"mydealz"}, False, None) == "comprobando"
    assert lane_of({"mydealz"}, True, "activo") == "esperar"
    assert lane_of({"chollometro"}, True, "sin_chollo") == "esperar"  # ya salió en Chollometro


def test_comprobacion_inmediata_y_carriles_en_la_lista(radar, data, ww):  # noqa: F811
    res = radar.run_due(force=["pepper:mydealz", "pepper:chollometro", "pepper:hotukdeals"])
    assert res["publish_check"]["checked"] == 2  # los dos de fuera, en la misma vuelta
    lanes = {c["asin"]: c["lane"] for c in ww.candidatos.listing()}
    assert lanes == {"B0C3CZX7GS": "publicar", "B07WF7L8BK": "publicar", "B0GJDT9TWS": "esperar"}


def _cand(**kw):
    c = {"id": 1, "lane": "publicar", "notified_at": None, "age_h": 1.0, "priority": 100, "methods": [],
         "title": "INIU Powerbank 10000mAh", "es_status": "sin_chollo", "price_eur": 19.99, "asin": "B0DQD457KX",
         "shops": ["amazon.de"], "sources": [{"source": "mydealz", "temp": 350, "speed": 320, "url": "https://x/1"}]}
    c.update(kw)
    return c


def test_a_quien_se_avisa(ww):
    from productos.publicar import message, to_notify
    cfg = {"pepper": {"sites": {"mydealz": {"min_temperature": 300}}}, "publish": {"min_speed": 300}}
    assert len(to_notify([_cand()], cfg)) == 1
    assert to_notify([_cand(notified_at="ya")], cfg) == []          # una vez
    assert to_notify([_cand(age_h=10)], cfg) == []                   # ya no eres el primero
    assert to_notify([_cand(lane="esperar")], cfg) == []             # ya está en Chollometro
    frio = _cand(sources=[{"source": "mydealz", "temp": 120, "speed": 40, "url": None}])
    assert to_notify([frio], cfg) == [] and len(to_notify([dict(frio, methods=["despega"])], cfg)) == 1
    txt = message(_cand())
    assert "🥇 Para publicar" in txt and "https://www.amazon.de/dp/B0DQD457KX" in txt
    assert "https://www.amazon.es/dp/B0DQD457KX" in txt and "350° en mydealz" in txt


def test_aviso_una_sola_vez(radar, data, ww, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(radar, "_send_publish", sent.append)
    radar.run_due(force=["pepper:mydealz"])
    con = db(data)
    # el del feed es antiguo: se hace reciente y caliente para probar el aviso
    hace = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    con.execute("UPDATE sightings SET posted_at = ?, temperature_max = 400 WHERE source = 'mydealz'", (hace,))
    con.commit()
    radar.run_due(force=["pepper:mydealz"])
    radar.run_due(force=["pepper:mydealz"])
    assert len(sent) == 1 and "B0C3CZX7GS" in sent[0]


def test_sigue_libre(radar, data, ww):  # noqa: F811
    radar.run_due(force=["pepper:chollometro"])
    pid = db(data).execute("SELECT id FROM products WHERE asin = 'B0GJDT9TWS'").fetchone()[0]
    r = ww.Handler.route(None, "/api/product/recheck", {"id": pid})
    assert r["es_status"] == "activo" and r["message"].startswith("🔥") and r["active_url"]

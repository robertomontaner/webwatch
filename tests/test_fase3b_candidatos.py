"""Fase 3b: comprobación en Chollometro, métodos de descubrimiento, imágenes y «Ahora no» / «Nunca»."""
from datetime import datetime, timedelta

from conftest import FIX
from test_fase3_pepper import RADAR, FakePolite, db, radar  # noqa: F401  (fixture)

LGD = "Long Gone Days Collector's Edition para PS5 – Edición coleccionista"


def test_busqueda_chollometro_se_lee_entera(ww):
    from productos import chollometro
    res = chollometro.parse_results((FIX / "chollometro_busqueda.html").read_text())
    assert [r["thread_id"] for r in res] == ["2106861", "2098819", "2026340", "1787418"]
    first = res[0]
    assert first["price"] == 39.42 and first["temperature"] == 180.46 and first["expired"] is False
    assert first["url"].startswith("https://www.chollometro.com/ofertas/") and first["url"].endswith("-2106861")
    assert first["image_url"].startswith("https://static.chollometro.com/threads/") and "/re/300x300/" in first["image_url"]
    assert res[2]["expired"] is True


def test_parecido_de_titulos(ww):
    from productos.chollometro import key_tokens, query_for, score
    assert key_tokens(LGD) == ["long", "ps5"]
    assert query_for(LGD) == "long gone days ps5"
    assert score(LGD, "PS5 - Long Gone Days - Edición Coleccionista") == 1.0
    assert score(LGD, "Days Gone PS5") == 0.0  # sin la marca no es el mismo producto
    t = "INIU Powerbank 10000mAh 45W USB C"
    assert score(t, "INIU Power Bank 10000mAh 22,5W") == 0.67
    assert score(t, "Anker Powerbank 10000mAh 45W") == 0.0
    # «Amazon Basics» es una marca, no una palabra vacía
    assert key_tokens("Amazon Basics Pilas AA 48 unidades")[0] == "amazon"


def test_estado_en_chollometro(ww):
    from productos.chollometro import status_of
    fmt = "%Y-%m-%d %H:%M:%S"
    hoy = datetime.now().strftime(fmt)
    viejo = (datetime.now() - timedelta(days=90)).strftime(fmt)
    assert status_of([]) == "sin_chollo"
    assert status_of([{"expired": False, "published_at": hoy}]) == "activo"
    assert status_of([{"expired": True, "published_at": hoy}]) == "pasado"
    assert status_of([{"expired": False, "published_at": viejo}]) == "pasado"  # sin caducar pero de hace meses


def test_velocidad_imagen_y_metodos(ww):
    from productos import candidatos, pepper
    at = datetime(2026, 12, 7, 12, 0)
    assert pepper.speed(300, "2026-12-07 10:00:00", at) == 150.0
    assert pepper.speed(100, "2026-12-07 11:59:00", at) == 400.0  # mínimo un cuarto de hora
    assert pepper.speed(None, "2026-12-07 10:00:00", at) is None
    page = 'x {"path":"threads\\/raw\\/AbC12","name":"2106861_1","width":800} y'
    assert pepper.image_from_page(page, "2106861", "static.chollometro.com") == \
        "https://static.chollometro.com/threads/raw/AbC12/2106861_1/re/300x300/qt/60/2106861_1.jpg"
    assert pepper.image_from_page(page, "999", "static.chollometro.com") is None
    m = candidatos.methods_of
    assert m([{"source": "mydealz", "speed": 20}], None, 60) == ["fuera"]
    assert m([{"source": "mydealz", "speed": 90}], "pasado", 60) == ["fuera", "espana", "rapido"]
    assert m([{"source": "chollometro", "speed": None}], "sin_chollo", 60) == ["espana"]


def test_comprobacion_en_chollometro_y_antes_que_chollometro(radar, data, ww):  # noqa: F811
    radar.run_due()
    con = db(data)
    st = {r["asin"]: r["es_status"] for r in con.execute("SELECT asin, es_status FROM products")}
    # el de Chollometro sale en su propia búsqueda (publicado hoy, sin caducar) → activo
    assert st["B0GJDT9TWS"] == "activo"
    # los extranjeros no aparecen en la búsqueda → sin chollo en España
    assert st["B0C3CZX7GS"] == "sin_chollo" and st["B07WF7L8BK"] == "sin_chollo"
    cands = {c["asin"]: c for c in ww.candidatos.listing()}
    es = cands["B0GJDT9TWS"]
    assert len(es["es_matches"]) == 4 and es["ahead_of_es"] is False and "espana" in es["methods"]
    assert es["image_url"]
    de = cands["B0C3CZX7GS"]
    assert de["ahead_of_es"] is True and "fuera" in de["methods"]


def test_sin_comprobar_no_dice_antes_que_chollometro(radar, data, ww, monkeypatch):  # noqa: F811
    import json
    from productos import ajustes
    cfg = json.loads(json.dumps(RADAR))
    cfg["publish"] = {"check_per_run": 0}  # sin la comprobación inmediata
    monkeypatch.setattr(ajustes, "load", lambda: cfg)
    radar.run_due(force=["pepper:mydealz"])
    de = next(c for c in ww.candidatos.listing() if c["asin"] == "B0C3CZX7GS")
    assert de["es_status"] is None and de["ahead_of_es"] is False


def test_ahora_no_vuelve_y_nunca_no(radar, data, ww):  # noqa: F811
    from productos import db as pdb
    from productos import pepper
    radar.run_due()
    con = db(data)
    ids = {r["asin"]: r["id"] for r in con.execute("SELECT asin, id FROM products")}
    ww.candidatos.act(ids["B0C3CZX7GS"], "descartar")
    ww.candidatos.act(ids["B07WF7L8BK"], "no_vigilar")
    with pdb.session() as c:
        for asin in ("B0C3CZX7GS", "B07WF7L8BK"):
            sid = c.execute("INSERT INTO sightings (source, external_id, title, asin, shop_url, resolved, first_seen_at, "
                            "seen_at) VALUES ('mydealz', ?, 'otro chollo', ?, 'https://www.amazon.de/dp/x', 1, "
                            "datetime('now'), datetime('now'))", ("n" + asin, asin)).lastrowid
            pepper.link_product(c, sid)
    st = {r["asin"]: r["status"] for r in db(data).execute("SELECT asin, status FROM products")}
    assert st["B0C3CZX7GS"] == "candidato"   # «Ahora no»: vuelve con un chollo nuevo
    assert st["B07WF7L8BK"] == "no_vigilar"  # «Nunca»: no vuelve


def test_icono_solo_nombres_validos(ww, data):
    assert ww.radar_icon("../config") is None and ww.radar_icon("") is None
    ww.ICONS_DIR.mkdir(parents=True, exist_ok=True)
    (ww.ICONS_DIR / "mydealz.img").write_bytes(b"<svg/>")
    assert ww.radar_icon("mydealz") == b"<svg/>"

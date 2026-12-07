"""Fase 3c: buscador en todas las webs, añadir desde la búsqueda y fotos que llegan tarde."""
import pytest

from test_fase3_pepper import db, radar  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def sin_traductor_macos(monkeypatch):
    """En los tests no se usa el traductor del sistema (depende de los idiomas descargados en cada Mac)."""
    from nucleo import traduccion
    monkeypatch.setattr(traduccion, "translate", lambda text, src, dst, timeout=20: (None, "no_disponible"))


def test_traductor_macos_primero_y_diccionario_de_respaldo(ww, monkeypatch):
    from nucleo import traduccion
    from productos import buscar
    cfg = {"pepper": {"sites": {"mydealz": {}, "hotukdeals": {}, "chollometro": {}}}}
    fake = {"de": ("Tragbarer Staubsauger", "ok"), "en": (None, "sin_descargar")}
    monkeypatch.setattr(traduccion, "translate", lambda text, src, dst, timeout=20: fake[dst])
    q = buscar.queries("aspirador portátil", cfg)
    assert q["mydealz"] == ("Tragbarer Staubsauger", "macos")
    assert q["hotukdeals"] == ("vacuum cordless", "diccionario:sin_descargar")  # falta el inglés: diccionario
    assert q["chollometro"] == ("aspirador portátil", "original")


def test_traduccion_de_la_busqueda(ww):
    from productos.buscar import translate
    assert translate("aspirador portátil", 0) == "staubsauger akku"
    assert translate("aspirador portátil", 1) == "vacuum cordless"
    assert translate("Freidora de aire Cosori", 1) == "air fryer cosori"  # expresión larga primero; la marca, igual
    assert translate("patinete", 0, {"patinete": ["e-scooter", "e-scooter"]}) == "e-scooter"


def test_busca_en_todas_y_una_caida_no_tumba_las_demas(radar, ww):  # noqa: F811
    r = radar.search("long gone days")
    cm = r["sites"]["chollometro"]
    assert len(cm["results"]) == 4 and cm["results"][0]["amazon"] is True
    assert cm["results"][0]["currency"] == "EUR" and cm["results"][0]["price_eur"] == 39.42
    assert "error" in r["sites"]["mydealz"]  # la búsqueda de prueba de mydealz da 404
    with pytest.raises(ValueError):
        radar.search(" ")


def test_anadir_desde_el_buscador(radar, data, ww):  # noqa: F811
    item = radar.search("long gone days")["sites"]["chollometro"]["results"][0]
    r = radar.add_from_search("chollometro", item)
    assert r["ok"] and r["message"] == "Añadido a candidatos"
    c = next(c for c in ww.candidatos.listing() if c["id"] == r["id"])
    assert c["asin"] == "B0GJDT9TWS" and "buscado" in c["methods"] and c["image_url"]
    # lo añades tú: vuelve aunque lo hubieras marcado «Nunca»
    ww.candidatos.act(r["id"], "no_vigilar")
    assert radar.add_from_search("chollometro", item)["ok"]
    assert db(data).execute("SELECT status FROM products WHERE id = ?", (r["id"],)).fetchone()[0] == "candidato"
    # algo que no es de Amazon no se añade
    otro = dict(item, thread_id="2098819", url=item["url"].replace("2106861", "2098819"))
    assert radar.add_from_search("chollometro", otro)["ok"] is False
    # un enlace de otra web no se acepta
    with pytest.raises(ValueError):
        radar.add_from_search("chollometro", dict(item, url="https://evil.example/x-2106861"))


def test_la_foto_que_llega_tarde_pasa_al_producto(radar, data, ww):  # noqa: F811
    from productos import db as pdb
    from productos import pepper
    radar.run_due()
    with pdb.session() as c:
        pid = c.execute("SELECT id FROM products WHERE asin = 'B0C3CZX7GS'").fetchone()[0]
        c.execute("UPDATE products SET image_url = NULL WHERE id = ?", (pid,))
        c.execute("UPDATE sightings SET image_url = 'https://static.mydealz.de/x.jpg' WHERE product_id = ?", (pid,))
        pepper.fill_images(c)
    assert db(data).execute("SELECT image_url FROM products WHERE id = ?", (pid,)).fetchone()[0].endswith("x.jpg")


def test_quita_resultados_que_no_tienen_que_ver(ww):
    from productos.buscar import relevant
    res = [{"title": "COSORI Heißluftfritteuse 5,5 L"}, {"title": "Zalando Geschenkkarte"}, {"title": "Air Fryer Ninja"}]
    keep, dropped = relevant(res, "Luftfritteuse")
    assert [x["title"] for x in keep] == ["COSORI Heißluftfritteuse 5,5 L"] and dropped == 2
    assert relevant(res, "tv")[1] == 0  # sin palabras largas no se filtra

"""Fase 3d: métodos nuevos (despega, descuento, mínimo histórico, varios países) y alertas."""
import json

import pytest

from test_fase3_pepper import RADAR, FakePolite, db, radar  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def sin_traductor_macos(monkeypatch):
    from nucleo import traduccion
    monkeypatch.setattr(traduccion, "translate", lambda text, src, dst, timeout=20: (None, "no_disponible"))


def test_metodos_nuevos(ww):
    from productos.candidatos import methods_of
    m = {"big_discount": 0.4}
    base = {"source": "mydealz", "speed": 10}
    assert "descuento" in methods_of([dict(base, discount=0.45)], None, 60, "", m)
    assert "descuento" not in methods_of([dict(base, discount=0.2)], None, 60, "", m)
    assert "minimo" in methods_of([base], None, 60, "Ninja Air Fryer – Bestpreis!", m)
    assert "minimo" in methods_of([base], None, 60, "Aspiradora (mínimo histórico)", m)
    assert "paises" in methods_of([base, {"source": "hotukdeals"}], None, 60, "", m)
    assert methods_of([dict(base, born=1, alerted=1)], None, 60, "", m)[:2] == ["alerta", "despega"]


def test_lista_de_nuevos_trae_los_que_despegan(radar, data, ww, monkeypatch):  # noqa: F811
    from productos import ajustes, pepper
    cfg = json.loads(json.dumps(RADAR))
    cfg["pepper"]["sites"]["chollometro"]["new_page"] = "/nuevos"
    cfg["pepper"]["sites"]["chollometro"]["deal_path"] = "/ofertas/"
    monkeypatch.setattr(ajustes, "load", lambda: cfg)
    monkeypatch.setattr(pepper, "speed", lambda t, p, at=None: 200.0)  # todas suben deprisa
    orig = FakePolite.get

    def get(self, url, **kw):
        if url.endswith("/nuevos"):
            return FakePolite.get(self, "https://www.chollometro.com/search?q=x", **kw)
        return orig(self, url, **kw)
    monkeypatch.setattr(FakePolite, "get", get)
    res = radar.run_due(force=["pepper:chollometro"])
    assert res["pepper:chollometro"]["new_page"] == 4
    con = db(data)
    # de las 4: dos caducadas (no) y una que ya venía del RSS (se actualiza, sigue siendo del radar)
    rows = con.execute("SELECT external_id, comment_count FROM sightings WHERE via = 'nuevos'").fetchall()
    assert [r[0] for r in rows] == ["2098819"] and rows[0][1] is not None
    assert con.execute("SELECT next_best_price FROM sightings WHERE external_id = '2106861'").fetchone()[0] is not None


def test_alertas_anadir_y_repetir(radar, data, ww, monkeypatch):  # noqa: F811
    from productos import ajustes, alertas
    cfg = json.loads(json.dumps(RADAR))
    cfg["alerts"] = {"max_age_days": 100000, "max_new_per_alert": 5}
    monkeypatch.setattr(ajustes, "load", lambda: cfg)
    assert alertas.act({"action": "add", "query": "long gone days"})["ok"]
    with pytest.raises(ValueError):
        alertas.act({"action": "add", "query": "Long Gone  Days"})  # repetida
    res = radar.run_due(force=["alertas"])
    assert res["alertas"] == {"long gone days": 1}  # solo uno de los 4 es de Amazon con ASIN conocido
    c = next(c for c in ww.candidatos.listing() if c["asin"] == "B0GJDT9TWS")
    assert "alerta" in c["methods"]
    a = alertas.listing()[0]
    assert a["last_found"] == 1 and a["total_found"] == 1 and "mydealz" in (a["last_error"] or "")
    # no le toca otra vez hasta dentro de 6 h; forzándola, no repite lo que ya tiene
    assert radar.run_due(force=["alertas"])["alertas"] == {}
    con = db(data)
    con.execute("UPDATE alerts SET last_run_at = NULL")
    con.commit()
    assert radar.run_due(force=["alertas"])["alertas"] == {"long gone days": 0}
    # «Nunca» se respeta aunque la alerta lo vuelva a encontrar
    ww.candidatos.act(c["id"], "no_vigilar")
    alertas.act({"action": "delete", "id": a["id"]})
    assert alertas.listing() == []


def test_valor_de_fabrica_antiguo_se_actualiza(ww, data):
    from productos import ajustes
    ajustes.load()  # copia la de fábrica
    (data / "radar.yaml").write_text("methods:\n  fast_degrees_per_hour: 60\n")
    assert ajustes.load()["methods"]["fast_degrees_per_hour"] == 300  # el antiguo de fábrica: se usa el nuevo
    (data / "radar.yaml").write_text("methods:\n  fast_degrees_per_hour: 90\n")
    assert ajustes.load()["methods"]["fast_degrees_per_hour"] == 90  # el tuyo se respeta

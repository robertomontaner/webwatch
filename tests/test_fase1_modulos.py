"""Fase 1: núcleo + Páginas + Productos, migración reversible y panel."""
import json
import sqlite3

from conftest import product_html

PAGE = {"id": "obra0001", "name": "Obra piso", "url": "https://obra.example/estado", "type": "change",
        "selector": "", "ignore": [], "render": "auto", "interval": None, "enabled": True}
PROD = {"id": "7e5747e2", "name": "Nintendo Switch 2", "url": "https://es.aliexpress.com/item/1005008758056694.html",
        "type": "product", "selector": "", "render": "auto", "interval": 6, "enabled": True, "screenshot": False,
        "below": 300.0, "drop_percent": 10, "any_change": False, "notify_min": True, "notify_stock": True}


def write_legacy(data, watches=(PAGE, PROD), prices=((("2026-12-01 10:00:00", 349.0), ("2026-12-02 10:00:00", 339.5)))):
    cfg = {"interval_hours": 4, "notify_desktop": False, "telegram": {"enabled": False, "token": "", "chat_id": ""},
           "csv": {"enabled": False}, "watches": [dict(w) for w in watches]}
    (data / "config.json").write_text(json.dumps(cfg))
    state = {PROD["id"]: {"data": {"price": 339.5, "currency": "EUR", "min": 339.5, "max": 349.0, "available": True},
                          "prices": [list(p) for p in prices], "last": {"t": "2026-12-02 10:00:00", "status": "OK"}},
             PAGE["id"]: {"data": {"hash": "x", "text": "hola"}}}
    (data / "state.json").write_text(json.dumps(state))
    (data / "history.json").write_text(json.dumps([{"t": "2026-12-02 10:00:00", "id": PROD["id"], "status": "OK"}]))


# ---------------------------------------------------------------- migración
def test_migracion_mueve_precio_a_productos(ww, data):
    write_legacy(data)
    done = ww.migracion.migrate()
    assert [d["id"] for d in done] == [PROD["id"]] and done[0]["prices"] == 2

    cfg = json.loads((data / "config.json").read_text())
    assert [w["id"] for w in cfg["watches"]] == [PAGE["id"]]
    assert cfg["migrated"][0]["id"] == PROD["id"] and cfg["migrated"][0]["migrated_to"] == "productos:7e5747e2"
    backups = list((data / "backups").iterdir())
    assert len(backups) == 1 and (backups[0] / "config.json").exists() and (backups[0] / "state.json").exists()

    con = sqlite3.connect(data / "productos.db")
    prod = con.execute("SELECT title, status, target_price FROM products").fetchall()
    assert prod == [("Nintendo Switch 2", "vigilando", 300.0)]
    lst = con.execute("SELECT key, shop, legacy_id, active FROM listings").fetchall()
    assert lst == [("7e5747e2", "aliexpress", "7e5747e2", 1)]
    assert con.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 2

    w = ww.find_watch(PROD["id"])  # el resto de la app lo ve igual que antes
    for k in ("name", "url", "type", "below", "interval", "drop_percent", "notify_min", "notify_stock"):
        assert w[k] == PROD[k], k
    assert w["enabled"] is True and w["module"] == "productos"


def test_migracion_es_idempotente(ww, data):
    write_legacy(data)
    ww.migracion.migrate()
    assert ww.migracion.migrate() == []
    assert ww.migracion.ensure() == []
    con = sqlite3.connect(data / "productos.db")
    assert con.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 2


def test_revert_devuelve_el_vigilante_con_sus_cambios(ww, data):
    write_legacy(data)
    ww.migracion.migrate()
    ww.catalogo.set_target(PROD["id"], 279.0)
    ww.catalogo.record_price(PROD["id"], "2026-12-03 10:00:00", 329.0, "EUR", True)

    assert ww.migracion.revert() == [PROD["id"]]
    cfg = json.loads((data / "config.json").read_text())
    back = next(w for w in cfg["watches"] if w["id"] == PROD["id"])
    assert back["below"] == 279.0 and back["url"] == PROD["url"] and "migrated_to" not in back
    assert cfg["migrated"] == [] and cfg["productos_revertido"] is True
    state = json.loads((data / "state.json").read_text())
    assert state[PROD["id"]]["prices"][-1] == ["2026-12-03 10:00:00", 329.0]
    assert ww.catalogo.as_watches() == []
    assert ww.migracion.ensure() == []  # no vuelve a migrar sola
    assert ww.migracion.migrate()  # pero sí si se pide a mano


def test_ensure_sin_nada_que_migrar(ww, data):
    write_legacy(data, watches=(PAGE,))
    assert ww.migracion.ensure() == []
    assert not (data / "backups").exists()


# ---------------------------------------------------------------- revisión
def test_check_price_jsonld_y_alerta_por_objetivo(ww, data):
    from productos.vigilancia import check_price

    class F:
        html = product_html(29.99)

        def get(self, w):
            return self.html, "http"

    w = {"id": "x", "url": "https://tienda.example/p/1", "type": "product", "below": 25, "notify_stock": True}
    r = check_price(w, {}, F())
    assert (r["price"], r["currency"], r["available"]) == (29.99, "EUR", True)
    assert r["alert"] is None and r["note"] == "primera lectura (referencia)"
    F.html = product_html(24.5)
    r2 = check_price(w, r["state"], F())
    assert r2["alert"] and "objetivo" in r2["alert"][1]
    assert r2["state"]["min"] == 24.5


def test_check_despacha_por_modulo(ww, data):
    class F:
        def get(self, w):
            return "<html><title>T</title><body>Estado: en obras</body></html>", "http"
    r = ww.check(dict(PAGE), {}, F())
    assert r["note"] == "primera lectura (referencia)" and "hash" in r["state"]
    r2 = ww.check(dict(PAGE), {"hash": "otro", "text": "Estado: acabado"}, F())
    assert r2["alert"][0] == "Cambio detectado"


def test_run_checks_paginas_y_productos(ww, data, fake_fetcher):
    write_legacy(data)
    fake_fetcher.pages = {PAGE["url"]: "<html><body>Estado: en obras</body></html>",
                          PROD["url"]: product_html(289.0, title="Switch 2")}
    res = ww.run_checks()  # migra sola al empezar
    by = {r["id"]: r for r in res}
    assert set(by) == {PAGE["id"], PROD["id"]}
    assert by[PROD["id"]]["module"] == "productos" and by[PAGE["id"]]["module"] == "paginas"
    assert by[PROD["id"]]["status"] == "ALERTA"  # 289 < objetivo 300
    prices = ww.catalogo.prices_of([PROD["id"]])[PROD["id"]]
    assert [p for _, p in prices] == [349.0, 339.5, 289.0]
    state = json.loads((data / "state.json").read_text())
    assert state[PROD["id"]]["errors"] == 0 and state[PROD["id"]]["data"]["price"] == 289.0
    assert sorted(ww.due_ids()) == []  # recién revisadas


def test_auto_name_de_producto_se_guarda_en_catalogo(ww, data, fake_fetcher):
    write_legacy(data, watches=(PAGE,))
    w = ww.clean_watch({"url": "https://tienda.example/p/2", "type": "product"})
    ww.catalogo.save_watch(w)
    fake_fetcher.pages = {PAGE["url"]: "<html><body>x</body></html>", w["url"]: product_html(10.0, title="Cargador 65W")}
    ww.run_checks([w["id"]])
    assert ww.find_watch(w["id"])["name"] == "Cargador 65W"
    assert "auto_name" not in ww.find_watch(w["id"])


# ---------------------------------------------------------------- panel / API
def route(ww, path, body):
    return ww.Handler.route(None, path, body)


def test_api_guardar_mover_pausar_borrar(ww, data):
    write_legacy(data, watches=(PAGE,))
    r = route(ww, "/api/watch", {"url": "https://www.amazon.es/dp/B0ABCDEFGH?tag=x", "type": "product",
                                 "name": "Auriculares", "below": "19,99"})
    key = r["id"]
    w = ww.find_watch(key)
    assert w["module"] == "productos" and w["url"] == "https://www.amazon.es/dp/B0ABCDEFGH" and w["below"] == 19.99
    con = sqlite3.connect(data / "productos.db")
    assert con.execute("SELECT asin FROM products").fetchone()[0] == "B0ABCDEFGH"
    assert con.execute("SELECT shop FROM listings").fetchone()[0] == "amazon_es"

    view = ww.build_view()
    secs = {x["id"]: x["section"] for x in view["watches"]}
    assert secs == {PAGE["id"]: "paginas", key: "productos"}

    route(ww, "/api/watch/toggle", {"id": key})
    assert ww.find_watch(key)["enabled"] is False
    route(ww, "/api/watch/toggle", {"id": PAGE["id"]})
    assert ww.find_watch(PAGE["id"])["enabled"] is False

    # cambiar el tipo lo mueve de módulo (y al revés)
    route(ww, "/api/watch", {"id": key, "url": "https://www.amazon.es/dp/B0ABCDEFGH", "type": "keyword",
                             "appears": "disponible"})
    assert ww.find_watch(key)["module"] == "config" and ww.catalogo.as_watches() == []
    route(ww, "/api/watch", {"id": key, "url": "https://www.amazon.es/dp/B0ABCDEFGH", "type": "product"})
    assert ww.find_watch(key)["module"] == "productos"
    assert all(x["id"] != key for x in json.loads((data / "config.json").read_text())["watches"])

    route(ww, "/api/watch/delete", {"id": key})
    assert ww.find_watch(key) is None
    assert con.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0


def test_export_import_incluye_productos(ww, data, monkeypatch, tmp_path):
    write_legacy(data)
    ww.migracion.migrate()
    monkeypatch.setattr(ww.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(ww.subprocess, "Popen", lambda *a, **k: None)
    out = ww.export_watches()
    items = json.loads(out.read_text())["watches"]
    assert {i["id"] for i in items} == {PAGE["id"], PROD["id"]}
    assert all("listing_id" not in i and "module" not in i for i in items)
    # en una instalación vacía, importar reparte cada uno en su módulo
    write_legacy(data, watches=())
    (data / "productos.db").unlink()
    added, total = ww.import_watches(out)
    assert (added, total) == (2, 2)
    assert [w["id"] for w in ww.catalogo.as_watches()] == [PROD["id"]]
    assert [w["id"] for w in ww.load_config()["watches"]] == [PAGE["id"]]


def test_telegram_objetivo_y_estado(ww, data):
    write_legacy(data)
    ww.migracion.migrate()
    cfg = ww.load_config()
    assert "Nintendo Switch 2" in ww._tg_status()
    msg = ww._tg_handle(cfg, "/objetivo 2 249,99")
    assert "249,99" in msg and ww.find_watch(PROD["id"])["below"] == 249.99

"""Vigilancia de precios de un listing: lee precio, stock y título y decide si hay que avisar.

Fase 1: mismas reglas que tenían los vigilantes de precio (objetivo, % de bajada, mínimo histórico, stock,
cualquier cambio). Las reglas nuevas del radar (media de 90 días, enfriamiento…) llegan en la fase 2.
"""
from nucleo.base import has_playwright, money, store_of
from nucleo.fetch import detect_block, extract_product


def check_price(watch, prev, fetcher):
    store = store_of(watch["url"])
    html, via = fetcher.get(watch)
    out = {"via": via, "price": None, "currency": None, "available": None, "title": None, "alert": None}
    info = extract_product(html, watch["url"], store, watch.get("selector"))
    if info["price"] is None and via == "http" and (watch.get("render") or "auto") == "auto" and has_playwright():
        html = fetcher.browser(watch["url"], store)
        detect_block(html, store)
        via = out["via"] = "navegador"
        info = extract_product(html, watch["url"], store, watch.get("selector"))
    out.update(info)
    price, avail = info["price"], info["available"]
    if price is None and avail is not False:
        raise RuntimeError("No encuentro el precio. Indica el selector CSS del precio en «Opciones avanzadas».")
    old, was, low, high = prev.get("price"), prev.get("available"), prev.get("min"), prev.get("max")
    cur = info["currency"] or prev.get("currency")
    nums = [x for x in (low, price) if x is not None]
    new = {"price": price if price is not None else old, "available": avail, "title": info["title"],
           "currency": cur, "min": min(nums) if nums else None,
           "max": max([x for x in (high, price) if x is not None]) if (high or price) else None}
    reasons, title = [], None
    if price is not None:
        below = watch.get("below")
        if below not in (None, "") and price <= float(below) and (old is None or old > float(below)):
            reasons.append(f"Precio {money(price, cur)} por debajo de tu objetivo ({money(float(below), cur)})")
        drop = watch.get("drop_percent")
        if drop not in (None, "") and old and price <= old * (1 - float(drop) / 100):
            reasons.append(f"Baja un {100 * (old - price) / old:.0f}%: de {money(old, cur)} a {money(price, cur)}")
        if watch.get("notify_min") and low is not None and price < low:
            reasons.append(f"Mínimo histórico: {money(price, cur)} (antes {money(low, cur)})")
        if watch.get("any_change") and old is not None and price != old and not reasons:
            reasons.append(f"El precio cambia de {money(old, cur)} a {money(price, cur)}")
        if reasons:
            title = "Oferta" if old is None or price < old else "Cambio de precio"
    if watch.get("notify_stock", True) and was is False and avail is True:
        reasons.append("Vuelve a haber stock")
        title = title or "Vuelve el stock"
    out["value"] = (money(price, cur) if price is not None else "Sin precio") + (" · sin stock" if avail is False else "")
    if "price" not in prev:
        out["note"] = "primera lectura (referencia)"
    elif price is None or price == old:
        out["note"] = "sin cambios" if avail == was else ("sin stock" if avail is False else "stock cambia")
    else:
        out["note"] = f"antes {money(old, cur)}"
    out["state"] = new
    if reasons:
        out["alert"] = (title, " · ".join(reasons))
    return out

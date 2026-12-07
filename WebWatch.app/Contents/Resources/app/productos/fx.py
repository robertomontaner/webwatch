"""Cambio de moneda a euros con los tipos diarios del BCE (una consulta al día, guardada en fx.json)."""
import re
from datetime import date

import requests

from nucleo.base import DATA, load_json, save_json

ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
FX_PATH_NAME = "fx.json"


def rates(fallback=None):
    """{'GBP': 1.17, …}: euros por unidad de cada moneda."""
    path = DATA / FX_PATH_NAME
    cache = load_json(path, {})
    today = date.today().isoformat()
    if cache.get("date") == today and cache.get("rates"):
        return cache["rates"]
    try:
        xml = requests.get(ECB_URL, timeout=15).text
        per_eur = {m.group(1): float(m.group(2)) for m in re.finditer(r"currency='([A-Z]{3})' rate='([\d.]+)'", xml)}
        if per_eur:
            r = {cur: round(1 / v, 6) for cur, v in per_eur.items() if v}
            save_json(path, {"date": today, "rates": r})
            return r
    except (requests.RequestException, ValueError):
        pass
    return cache.get("rates") or dict(fallback or {})


def to_eur(amount, currency, table):
    if amount is None:
        return None
    if not currency or currency == "EUR":
        return round(amount, 2)
    rate = table.get(currency)
    return round(amount * rate, 2) if rate else None

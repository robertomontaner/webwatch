"""Configuración del radar (radar.yaml en la carpeta de datos, encima de radar.default.yaml)."""
import shutil
from pathlib import Path

import yaml

from nucleo.base import DATA

DEFAULT_PATH = Path(__file__).resolve().parent / "radar.default.yaml"
USER_NAME = "radar.yaml"


def user_path():
    return DATA / USER_NAME


def _merge(base, over):
    """Mezcla diccionarios; listas y valores sueltos del usuario sustituyen a los de fábrica."""
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


# Valores de fábrica que cambiaron: radar.yaml es una copia completa, así que si aún tiene el valor antiguo (no lo
# tocaste) se usa el nuevo. (ruta, valor antiguo)
OLD_DEFAULTS = [(("methods", "fast_degrees_per_hour"), 60)]


def _upgrade(user):
    for path, old in OLD_DEFAULTS:
        d = user
        for k in path[:-1]:
            d = d.get(k) if isinstance(d, dict) else None
        if isinstance(d, dict) and d.get(path[-1]) == old:
            del d[path[-1]]
    return user


def load():
    default = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8")) or {}
    up = user_path()
    if not up.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEFAULT_PATH, up)  # con comentarios, para editarla a mano
        return _active(default)
    try:
        user = yaml.safe_load(up.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"radar.yaml tiene un error de formato: {e}") from e
    if not isinstance(user, dict):
        raise ValueError("radar.yaml no tiene el formato esperado")
    return _active(_merge(default, _upgrade(user)))


def _active(cfg):
    """Quita las webs con «enabled: false» (no se leen, no se buscan y sus productos no salen)."""
    pep = cfg.get("pepper") or {}
    sites = pep.get("sites") or {}
    off = [k for k, v in sites.items() if isinstance(v, dict) and v.get("enabled") is False]
    if off:
        cfg["pepper"] = dict(pep, sites={k: v for k, v in sites.items() if k not in off}, sites_off=off)
    return cfg


def category_for(site_map, categories, raw_category, title):
    """Mi categoría para un chollo: primero el mapa de categorías de Pepper, luego palabras clave del título."""
    if raw_category and raw_category in (site_map or {}):
        return site_map[raw_category]
    low = (title or "").lower()
    for name, c in (categories or {}).items():
        if any(k.lower() in low for k in (c or {}).get("keywords", [])):
            return name
    return None

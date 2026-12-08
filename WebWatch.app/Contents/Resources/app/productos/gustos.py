"""Palabras de un texto (sin tildes, minúsculas, sin palabras vacías): para comparar títulos e intereses."""
import re
import unicodedata

STOP = set("""
de del la las el los un una unos unas y o con sin para por en a al que se su sus tu mi lo como mas muy pack set
color negro blanco gris azul rojo verde talla unidades unidad uds pcs incluye compatible
the and for with of to in on by new kit edition version
der die das und mit fur von zu im ein eine
""".split())


def _fold(text):
    t = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def words(text):
    return [w for w in re.findall(r"[a-z0-9]+", _fold(text)) if (len(w) >= 3 or w.isdigit()) and w not in STOP]

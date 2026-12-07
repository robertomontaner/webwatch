"""Módulo A · Páginas: vigila cambios de texto o palabras en una web (diffs y alertas)."""
import difflib
import hashlib
import re

from bs4 import BeautifulSoup

from nucleo.base import norm
from nucleo.fetch import PARSER

KINDS = ("change", "keyword")


def extract_text(html, selector, ignore):
    soup = BeautifulSoup(html, PARSER)
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    if selector:
        els = soup.select(selector)
        if not els:
            raise RuntimeError(f"El selector «{selector}» no encuentra nada en la página")
    else:
        els = [soup.body or soup]
    text = norm(" ".join(e.get_text(" ") for e in els))
    for pat in ignore or []:
        try:
            text = re.sub(pat, "", text)
        except re.error as e:
            raise RuntimeError(f"Expresión a ignorar no válida «{pat}»: {e}")
    title = norm(soup.title.get_text()) if soup.title else None
    return norm(text), title


def describe_diff(old, new, limit=700):
    """Resume el cambio en frases legibles: «antes» → «ahora», añadido, quitado."""
    a, b = old.split(" "), new.split(" ")
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    out = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        ctx = " ".join(a[max(0, i1 - 3):i1])
        pre = f"…{ctx} " if ctx else ""
        was, now_ = " ".join(a[i1:i2]), " ".join(b[j1:j2])
        if op == "replace":
            out.append(f"✏️ {pre}«{was}» → «{now_}»")
        elif op == "insert":
            out.append(f"➕ {pre}«{now_}»")
        else:
            out.append(f"➖ {pre}«{was}»")
    txt = "\n".join(out) or "(cambio menor de formato)"
    return txt[:limit] + ("…" if len(txt) > limit else "")


def check_page(watch, prev, fetcher):
    """Revisa una página de tipo «change» (cambios de texto) o «keyword» (palabras)."""
    kind = watch.get("type", "change")
    html, via = fetcher.get(watch)
    out = {"via": via, "price": None, "currency": None, "available": None, "title": None, "alert": None}

    text, page_title = extract_text(html, watch.get("selector"), watch.get("ignore"))
    out["title"] = page_title
    if kind == "change":
        h = hashlib.sha256(text.encode()).hexdigest()
        out["state"], out["value"] = {"hash": h, "text": text, "title": page_title}, text[:240]
        if "hash" not in prev:
            out["note"] = "primera lectura (referencia)"
        elif h == prev["hash"]:
            out["note"] = "sin cambios"
        else:
            out["note"] = "CAMBIO"
            out["alert"] = ("Cambio detectado", describe_diff(prev.get("text", ""), text))
        return out

    if kind == "keyword":
        low_text = text.lower()
        appears = [k for k in watch.get("appears", []) if k.lower() in low_text]
        gone = [k for k in watch.get("disappears", []) if k.lower() not in low_text]
        out["state"] = {"appears": appears, "gone": gone, "title": page_title}
        parts = []
        if watch.get("appears"):
            parts.append("aparecen: " + (", ".join(appears) or "ninguna"))
        if watch.get("disappears"):
            parts.append("ya no están: " + (", ".join(gone) or "ninguna"))
        out["value"] = " · ".join(parts)
        if "appears" not in prev:
            out["note"] = "primera lectura (referencia)"
            return out
        reasons = [f"Aparece «{k}»" for k in appears if k not in prev["appears"]]
        reasons += [f"Desaparece «{k}»" for k in gone if k not in prev["gone"]]
        out["note"] = "CAMBIO" if reasons else "sin cambios"
        if reasons:
            out["alert"] = ("Palabra clave", " · ".join(reasons))
        return out

    raise RuntimeError(f"Tipo desconocido: {kind}")

"""Las pruebas usan una carpeta de datos temporal (WEBWATCH_DATA), nunca la de verdad."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "WebWatch.app" / "Contents" / "Resources" / "app"
FIX = Path(__file__).resolve().parent / "fixtures"
_DATA = Path(tempfile.mkdtemp(prefix="webwatch-test-"))
os.environ["WEBWATCH_DATA"] = str(_DATA)  # antes de importar nada de la app: fija las rutas
sys.path.insert(0, str(APP))


@pytest.fixture
def data():
    """Carpeta de datos vacía para cada prueba."""
    for p in _DATA.iterdir():
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    yield _DATA


@pytest.fixture
def ww(data):
    import webwatch
    return webwatch


class FakeFetcher:
    """Devuelve HTML guardado en vez de descargar. pages: {url: html}"""
    pages = {}

    def __init__(self, defaults=None):
        self.pre = {}

    def prefetch(self, watches, workers=4):
        pass

    def get(self, watch):
        return self.pages[watch["url"]], "http"

    def browser(self, url, store):
        return self.pages[url]

    def close(self):
        pass


@pytest.fixture
def fake_fetcher(ww, monkeypatch):
    FakeFetcher.pages = {}
    monkeypatch.setattr(ww, "Fetcher", FakeFetcher)
    return FakeFetcher


def product_html(price, title="Power bank XYZ 20000 mAh", stock=True):
    avail = "https://schema.org/InStock" if stock else "https://schema.org/OutOfStock"
    return (FIX / "producto_jsonld.html").read_text().replace("{{PRICE}}", f"{price:.2f}") \
        .replace("{{TITLE}}", title).replace("{{AVAIL}}", avail)

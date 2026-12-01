import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from label_station.api import create_app

ICONS = Path(__file__).resolve().parents[1] / "label_station" / "static" / "icons"


def load_builder():
    path = Path(__file__).resolve().parents[1] / "tools" / "icons" / "build_icons.py"
    spec = importlib.util.spec_from_file_location("build_icons", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_index_matches_files():
    index = json.loads((ICONS / "index.json").read_text())
    names = {i["n"] for i in index}
    assert len(names) == len(index) > 1000
    assert {"wifi", "fridge", "home", "alert-triangle", "brand-docker"} <= names
    files = {p.stem for p in ICONS.glob("*.svg")}
    assert names == files
    assert (ICONS / "LICENSE-tabler-icons.txt").exists()


@pytest.mark.parametrize(
    "svg",
    [
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><path d="M0 0"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0" fill="url(http://evil/x)"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><image href="http://evil/x.png"/></svg>',
        "not xml",
    ],
)
def test_sanitizer_rejects_unsafe_svg(svg):
    assert load_builder().sanitize(svg) is None


def test_sanitizer_keeps_shapes():
    out = load_builder().sanitize(
        '<svg xmlns="http://www.w3.org/2000/svg" class="x" stroke="currentColor"><path d="M1 1" /></svg>'
    )
    assert 'class=' not in out and 'stroke="#000"' in out and "<path" in out


def test_icons_are_served(config):
    client = TestClient(create_app(config))
    assert client.get("/icons/index.json").status_code == 200
    r = client.get("/icons/wifi.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert b"<script" not in r.content

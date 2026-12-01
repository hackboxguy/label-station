import pytest
from fastapi.testclient import TestClient
from PIL import Image

from label_station.api import create_app


@pytest.fixture
def client(config):
    return TestClient(create_app(config))


def test_index_and_health(client):
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["ok"]


def test_templates(client):
    ids = {t["id"] for t in client.get("/api/templates").json()}
    assert {"device", "serial", "cable", "wifi", "food"} <= ids


def test_printers(client):
    printers = {p["id"]: p for p in client.get("/api/printers").json()}
    assert printers["virtual"]["default"] is True
    assert printers["virtual"]["status"]["ready"] is True
    assert any(m["id"] == "29x90" for m in printers["virtual"]["media"])
    # network Brother printers have no status channel; reported as reachable-unknown
    assert printers["netql"]["detects_media"] is False


def test_preview_png(client):
    r = client.post("/api/preview", json={"template": "text", "data": {"text": "Hi"}, "media": "29"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert float(r.headers["x-label-height-mm"]) > 20


def test_preview_validation_error(client):
    r = client.post("/api/preview", json={"template": "serial", "data": {}})
    assert r.status_code == 400
    assert "required" in r.json()["detail"]
    r = client.post("/api/preview", json={"template": "nope"})
    assert r.status_code == 400


def test_print_history_reprint_favorite(client, tmp_path):
    r = client.post("/api/print", json={"template": "device", "data": {"hostname": "nas-01", "mac": "aabbccddeeff"}, "copies": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["media"] == "62"
    files = body["details"]["files"]
    assert len(files) == 2
    assert Image.open(files[0]).width == 696

    hist = client.get("/api/history").json()
    assert hist[0]["title"] == "nas-01" and hist[0]["copies"] == 2

    jid = hist[0]["id"]
    assert client.post(f"/api/history/{jid}/reprint?copies=1").json()["ok"]
    assert client.post(f"/api/history/{jid}/favorite", json={"favorite": True}).json()["ok"]
    favs = client.get("/api/history?favorites=true").json()
    assert [j["id"] for j in favs] == [jid]
    assert client.get("/api/history?q=nas").json()
    assert client.delete(f"/api/history/{jid}").json()["ok"]
    assert client.post(f"/api/history/{jid}/reprint").status_code == 404


def test_printers_overview_fields(client):
    printers = {p["id"]: p for p in client.get("/api/printers").json()}
    v = printers["virtual"]
    assert v["model"] == "QL-700" and v["device"]  # emulated model, output directory
    assert printers["netql"]["device"] == "tcp://127.0.0.1:9"
    assert "battery" in v["status"]


def test_status_age_from_server_clock(client):
    st = client.get("/api/printers/virtual/status?fresh=true").json()
    assert st["age_s"] == 0


@pytest.mark.parametrize("path", ["/", "/app.js", "/style.css"])
def test_ui_files_are_revalidated(client, path):
    r = client.get(path)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert client.get(path, headers={"If-None-Match": r.headers["etag"]}).status_code == 304


def test_preview_media_name_header_is_ascii_safe(tmp_path):
    from urllib.parse import unquote

    from label_station.config import Config, PrinterConfig

    cfg = Config(data_dir=tmp_path, default_printer="m", printers=[
        PrinterConfig("m", "M110S", "virtual", "40x30", {"emulate": "M110S", "directory": str(tmp_path)})])
    r = TestClient(create_app(cfg)).post("/api/preview", json={"template": "text", "data": {"text": "Hi"}})
    name = r.headers["x-label-media-name"]
    assert name.isascii() and unquote(name) == "40 × 30 mm labels"


def test_history_preview(client):
    client.post("/api/print", json={"template": "text", "data": {"text": "Hi"}, "media": "29"})
    job = client.get("/api/history").json()[0]
    r = client.get(f"/api/history/{job['id']}/preview")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-label-media"] == "29" and r.headers["x-label-count"] == "1"
    assert client.get("/api/history/99999/preview").status_code == 404


def test_history_preview_batch_and_missing_printer(client, config):
    client.post("/api/batch/print", json={"template": "serial", "rows": [{"serial": "A"}, {"serial": "B"}]})
    job = client.get("/api/history").json()[0]
    r = client.get(f"/api/history/{job['id']}/preview")
    assert r.status_code == 200 and r.headers["x-label-count"] == "2"
    # a job whose printer is no longer configured falls back to the default printer
    svc = client.app.state.service
    jid = svc.history.add(template="text", title="old", data={"text": "x"}, printer="gone", media="62",
                          orientation="auto", length_mm=None, copies=1, ok=1, message="")
    assert client.get(f"/api/history/{jid}/preview").status_code == 200

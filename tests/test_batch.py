import pytest
from fastapi.testclient import TestClient

from label_station.api import create_app
from label_station.batch import parse_rows
from label_station.templates import get_template


def test_plain_list_goes_to_primary_field():
    res = parse_rows(get_template("serial"), "SN-1\nSN-2\n\nSN-3\n")
    assert not res["header"]
    assert [r["data"] for r in res["rows"]] == [{"serial": "SN-1"}, {"serial": "SN-2"}, {"serial": "SN-3"}]
    assert all(r["error"] is None for r in res["rows"])


def test_csv_with_header_matches_names_and_labels():
    text = "Hostname;MAC address;S/N;IP\nnas;aabbccddeeff;123;10.0.0.2\npi;;456;\n"
    res = parse_rows(get_template("device"), text)
    assert res["header"]
    assert res["columns"] == ["hostname", "mac", "serial", "ip"]
    assert res["rows"][0]["data"] == {"hostname": "nas", "mac": "aabbccddeeff", "serial": "123", "ip": "10.0.0.2"}


def test_csv_without_header_uses_field_order():
    res = parse_rows(get_template("adapter"), "Router,12V,2A\nSwitch,5V,1A")
    assert res["rows"][1]["data"] == {"device": "Switch", "voltage": "5V", "current": "1A"}


def test_row_errors_are_reported():
    res = parse_rows(get_template("storage"), "title,location\n,Garage\nBox,Attic")
    assert "required" in res["rows"][0]["error"]
    assert res["rows"][1]["error"] is None


def test_quoted_csv():
    res = parse_rows(get_template("text"), 'text,qr\n"Hello, world",https://x\n')
    assert res["rows"][0]["data"] == {"text": "Hello, world", "qr": "https://x"}


@pytest.fixture
def client(config):
    return TestClient(create_app(config))


def test_batch_print_and_reprint(client):
    rows = [{"serial": f"SN-{i}"} for i in range(3)]
    r = client.post("/api/batch/print", json={"template": "serial", "rows": rows, "copies": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 3 and len(body["details"]["files"]) == 6

    job = client.get("/api/history").json()[0]
    assert job["kind"] == "batch" and job["title"].startswith("3 × Serial")
    assert job["data"]["rows"] == rows
    r = client.post(f"/api/history/{job['id']}/reprint?copies=1")
    assert r.status_code == 200 and len(r.json()["details"]["files"]) == 3


def test_batch_print_rejects_bad_row(client):
    r = client.post("/api/batch/print", json={"template": "serial", "rows": [{"serial": "ok"}, {"serial": ""}]})
    assert r.status_code == 400 and "row 2" in r.json()["detail"]


def test_batch_parse_endpoint(client):
    r = client.post("/api/batch/parse", json={"template": "serial", "text": "A\nB"})
    assert [row["data"]["serial"] for row in r.json()["rows"]] == ["A", "B"]

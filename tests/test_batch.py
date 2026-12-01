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
    assert res["mapping"] == {"hostname": "Hostname", "mac": "MAC address", "serial": "S/N", "ip": "IP"}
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


NETWORK_CSV = "hostname,model,mac,ip,qr\nnas,Fujitsu,90:1B:0E:D3:81:EA,10.0.0.60,mac\npi,Raspberry Pi,DC:A6:32:01:02:03,10.0.0.19,mac\n"


def test_header_from_another_template_is_recognised():
    # device columns loaded into the Serial/barcode type: header detected, nothing mapped yet
    res = parse_rows(get_template("serial"), NETWORK_CSV)
    assert res["header"] and res["headers"] == ["hostname", "model", "mac", "ip", "qr"]
    assert len(res["rows"]) == 2  # the header isn't treated as a label
    assert all("required" in r["error"] for r in res["rows"])


def test_column_mapping():
    res = parse_rows(get_template("serial"), NETWORK_CSV, {"serial": "mac", "product": "hostname", "code": None})
    assert [r["data"] for r in res["rows"]] == [
        {"serial": "90:1B:0E:D3:81:EA", "product": "nas"},
        {"serial": "DC:A6:32:01:02:03", "product": "pi"},
    ]
    assert all(r["error"] is None for r in res["rows"])
    assert res["mapping"] == {"serial": "mac", "product": "hostname"}


def test_same_column_for_two_fields():
    res = parse_rows(get_template("serial"), NETWORK_CSV, {"serial": "mac", "product": "mac"})
    assert res["rows"][0]["data"] == {"serial": "90:1B:0E:D3:81:EA", "product": "90:1B:0E:D3:81:EA"}


def test_batch_parse_endpoint_with_mapping(client):
    r = client.post("/api/batch/parse", json={"template": "serial", "text": NETWORK_CSV, "mapping": {"serial": "hostname"}})
    assert [row["data"] for row in r.json()["rows"]] == [{"serial": "nas"}, {"serial": "pi"}]

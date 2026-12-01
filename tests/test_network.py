from fastapi.testclient import TestClient

from label_station import network
from label_station.api import create_app
from label_station.network import Device, _dns_query, _parse_oui, _parse_ptr_answers, _ptr_name


def _ptr_response(qname: str, target: str) -> bytes:
    """Build a DNS response with a compressed owner name pointing at the question."""
    query = _dns_query(7, qname)
    header = query[:2] + b"\x84\x00" + b"\x00\x01\x00\x01\x00\x00\x00\x00"
    question = query[12:]
    rdata = b"".join(len(p).to_bytes(1, "big") + p.encode() for p in target.split(".")) + b"\x00"
    answer = b"\xc0\x0c" + b"\x00\x0c\x00\x01" + b"\x00\x00\x00\x3c" + len(rdata).to_bytes(2, "big") + rdata
    return header + question + answer


def test_ptr_roundtrip():
    qname = _ptr_name("192.168.1.13")
    assert qname == "13.1.168.192.in-addr.arpa"
    msg = _ptr_response(qname, "tasmota-kitchen.local")
    assert _parse_ptr_answers(msg) == {qname: "tasmota-kitchen.local"}


def test_ptr_parser_ignores_garbage():
    assert _parse_ptr_answers(b"\x00" * 5) == {}
    assert _parse_ptr_answers(b"\x00\x01\x84\x00\x00\x00\x00\x05" + b"\xff" * 10) == {}


def test_mac_helpers():
    assert network.is_random_mac("DA:A1:19:00:00:01")  # locally administered bit set
    assert not network.is_random_mac("DC:A6:32:01:02:03")
    assert network.short_hostname("nas-01.fritz.box") == "nas-01"
    assert network.short_hostname("192.168.1.5") == "192.168.1.5"


def test_oui_formats(tmp_path):
    csv = tmp_path / "oui.csv"
    csv.write_text('Registry,Assignment,Organization Name,Organization Address\nMA-L,DCA632,Raspberry Pi Trading Ltd,"Cambridge"\n')
    assert _parse_oui(csv) == {"DCA632": "Raspberry Pi Trading Ltd"}
    txt = tmp_path / "oui.txt"
    txt.write_text("DC-A6-32   (hex)\t\tRaspberry Pi Trading Ltd\nDCA632     (base 16)\t\tRaspberry Pi Trading Ltd\n")
    assert _parse_oui(txt) == {"DCA632": "Raspberry Pi Trading Ltd"}
    nm = tmp_path / "nmap-mac-prefixes"
    nm.write_text("# comment\nDCA632 Raspberry Pi Trading\n")
    assert _parse_oui(nm) == {"DCA632": "Raspberry Pi Trading"}


def test_network_endpoint(config, monkeypatch):
    fake = [Device("192.168.1.2", "DC:A6:32:01:02:03", "pi", "Raspberry Pi", "eth0")]
    monkeypatch.setattr(network.NetworkScanner, "_scan", lambda self: fake)
    client = TestClient(create_app(config))
    body = client.get("/api/network/devices").json()
    assert body["devices"][0]["hostname"] == "pi" and body["scanned_at"] > 0

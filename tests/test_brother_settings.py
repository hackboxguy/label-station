import pytest
from fastapi.testclient import TestClient

from label_station.api import create_app
from label_station.printers import brother
from label_station.printers.brother import BrotherQLPrinter


class FakeQL700:
    """Answers ESC i U 'A' like the real QL-700 (reply captured on the Pi, 2026-12-02)."""

    def __init__(self):
        self.value = 6  # 10-minute units: factory default 60 min
        self.sent = []
        self.ignore_writes = False
        self.silent = False
        self._out = b""

    def reply(self) -> bytes:
        r = bytearray.fromhex("80204234350000000000 3e0a0000150000000000000000000000000000000000".replace(" ", ""))
        r[18], r[30], r[31] = 0xF0, self.value, 1
        return bytes(r)

    def transport(self, device):
        fake = self

        class T:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def write(self, data):
                fake.sent.append(data)
                if fake.silent:
                    return
                if data == b"\x1biUA\x00" + data[5:6] and len(data) == 6 and not fake.ignore_writes:
                    fake.value = data[5]
                fake._out += fake.reply()

            def read(self, timeout):
                out, fake._out = fake._out, b""
                return out

        return T()


@pytest.fixture
def ql(tmp_path, monkeypatch):
    fake = FakeQL700()
    dev = tmp_path / "brother-ql"
    dev.write_bytes(b"")
    monkeypatch.setattr(brother, "_Transport", fake.transport)
    p = BrotherQLPrinter("ql", "QL-700", {"model": "QL-700", "device": f"file://{dev}"}, "62")
    return p, fake


def test_read_auto_power_off(ql):
    p, fake = ql
    assert p.has_settings
    (setting,) = p.settings()
    assert setting["id"] == "auto_power_off" and setting["value"] == 60
    assert [o["value"] for o in setting["options"]] == [0, 10, 20, 30, 40, 50, 60]
    assert fake.sent == [b"\x1b\x69\x55\x41\x01"]  # read form, nothing else


def test_change_auto_power_off(ql):
    p, fake = ql
    assert p.change_setting("auto_power_off", 0)["value"] == 0
    assert fake.sent == [b"\x1b\x69\x55\x41\x00\x00", b"\x1b\x69\x55\x41\x01"]  # write, then read back
    assert p.change_setting("auto_power_off", "30")["value"] == 30 and fake.value == 3


def test_invalid_values_are_never_sent(ql):
    p, fake = ql
    for bad in (5, 70, 2550, -10, "x", None):
        with pytest.raises(ValueError):
            p.change_setting("auto_power_off", bad)
    with pytest.raises(ValueError):
        p.change_setting("something_else", 1)
    assert fake.sent == []


def test_read_back_mismatch_is_reported(ql):
    p, fake = ql
    fake.ignore_writes = True
    with pytest.raises(brother.PrinterError, match="reports 60 minutes"):
        p.change_setting("auto_power_off", 0)


def test_no_reply(ql):
    p, fake = ql
    fake.silent = True
    with pytest.raises(brother.PrinterError, match="No reply"):
        p.settings()


def test_only_ql700_over_usb_has_the_setting():
    assert not BrotherQLPrinter("a", "a", {"model": "QL-800", "device": "file:///dev/null"}, "62").has_settings
    assert not BrotherQLPrinter("b", "b", {"model": "QL-700", "device": "tcp://1.2.3.4:9100"}, "62").has_settings


def test_api(config, ql):
    p, fake = ql
    app = create_app(config)
    app.state.service.printers["ql"] = p
    c = TestClient(app)
    assert [x["has_settings"] for x in c.get("/api/printers").json() if x["id"] == "ql"] == [True]
    assert c.get("/api/printers/ql/settings").json()[0]["value"] == 60
    r = c.put("/api/printers/ql/settings/auto_power_off", json={"value": 0})
    assert r.status_code == 200 and r.json()["value"] == 0
    assert c.put("/api/printers/ql/settings/auto_power_off", json={"value": 7}).status_code == 400
    assert c.get("/api/printers/virtual/settings").json() == []
    assert c.get("/api/printers/nope/settings").status_code == 404
    fake.silent = True
    assert c.get("/api/printers/ql/settings").status_code == 409

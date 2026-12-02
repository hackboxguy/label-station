import os
import select
import threading
import tty

import pytest

from label_station.printers.phomemo import PhomemoPrinter, raster_bytes
from label_station.service import LabelService

from .conftest import SAMPLES


class FakeM110:
    """Simulated M110S on a pseudo-terminal: answers status queries like the real printer."""

    def __init__(self):
        self.master, slave = os.openpty()
        tty.setraw(slave)
        self.slave = slave  # keep open so the raw settings stick
        self.path = os.ttyname(slave)
        self.on, self.lid_open, self.paper = True, False, True
        self.drop_first = False  # Q31 behaviour: first command after opening the port is lost
        self.timer = 4  # auto power-off level, as read from the real M110S
        self.received = bytearray()
        self._stop = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _reply(self, data):
        if self.on:
            os.write(self.master, data)

    def _run(self):
        pending = b""
        while not self._stop:
            r, _, _ = select.select([self.master], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            self.received += chunk
            pending += chunk
            while True:
                hits = [(pending.find(q), q) for q in (b"\x1f\x11\x11", b"\x1f\x11\x12", b"\x1f\x11\x08", END, Q_END,
                                                       b"\x1f\x11\x07", b"\x1f\x11\x09", b"\x1f\x11\x0e", SET_TIMER)]
                hits = [(i, q) for i, q in hits if i >= 0]
                if not hits:
                    pending = pending[-4:]
                    break
                i, q = min(hits)
                pending = pending[i + len(q):]
                if q == SET_TIMER:
                    if len(pending) < 1:
                        pending = q + pending
                        break
                    self.timer, pending = pending[0], pending[1:]
                    continue
                if self.drop_first:
                    self.drop_first = False
                    continue
                if q == b"\x1f\x11\x11":
                    self._reply(b"\x1a\x06" + (b"\x89" if self.paper else b"\x88"))
                elif q == b"\x1f\x11\x12":
                    self._reply(b"\x1a\x05" + (b"\x99" if self.lid_open else b"\x98"))
                elif q == b"\x1f\x11\x08":
                    self._reply(b"\x1a\x04\x50")
                elif q == b"\x1f\x11\x07":
                    self._reply(b"\x1a\x07\x02\x02\x03")
                elif q == b"\x1f\x11\x09":
                    self._reply(b"\x1a\x08Q467G5BK8180114")
                elif q == b"\x1f\x11\x0e":
                    self._reply(b"\x1a\x09" + bytes([self.timer]))
                else:
                    self._reply(b"\x1a\x0f\x0c")

    def close(self):
        self._stop = True
        self._thread.join()
        os.close(self.master)
        os.close(self.slave)


END = b"\x1f\xf0\x05\x00\x1f\xf0\x03\x00"
Q_END = b"\x1bd\x00"
SET_TIMER = b"\x1b\x40\x1b\x4e\x07"


@pytest.fixture
def fake():
    f = FakeM110()
    yield f
    f.close()


@pytest.fixture
def printer(fake):
    return PhomemoPrinter("m110", "M110", {"model": "M110S", "device": f"file://{fake.path}"}, None), fake


def test_media(printer):
    p, _ = printer
    m = p.get_media("40x30")
    assert (m.across_dots, m.along_dots, m.dpi, m.kind) == (304, 240, 203, "die-cut")
    assert p.get_media("50x30").across_dots == 384  # full 48 mm head
    assert all(m.across_dots % 8 == 0 for m in p.media_list())
    assert p.default_media == "40x30" and not p.detects_media


def test_raster_bytes_black_is_one():
    from PIL import Image

    img = Image.new("L", (16, 2), 255)
    img.putpixel((0, 0), 0)
    wb, lines, data = raster_bytes(img)
    assert (wb, lines) == (2, 2)
    assert data == bytes([0x80, 0, 0, 0])


def test_job_bytes_protocol(printer, config):
    p, _ = printer
    svc = LabelService(config)
    svc.printers["m110"] = p
    label = svc.render("serial", {"serial": "SN-1"}, "m110", "40x30")
    data = p.job_bytes([label.raster()] * 2)
    header = b"\x1bN\x0d\x05\x1bN\x04\x0a\x1f\x11\x0a\x1dv0\x00" + (38).to_bytes(2, "little") + (240).to_bytes(2, "little")
    assert data.startswith(header)
    assert data.count(END) == 2
    assert len(data) == 2 * (len(header) + 38 * 240 + 8)


def test_print_waits_for_confirmation(printer, config):
    p, fake = printer
    svc = LabelService(config)
    svc.printers["m110"] = p
    _, result, _ = svc.print("serial", {"serial": "SN-1"}, "m110", "40x30", copies=2)
    assert result.ok and result.message == "Printed 2 labels"
    assert bytes(fake.received).count(END) == 2


@pytest.mark.parametrize(
    "setup,expected",
    [
        (lambda f: setattr(f, "lid_open", True), "Lid open"),
        (lambda f: setattr(f, "paper", False), "No labels detected"),
        (lambda f: setattr(f, "on", False), "switched off"),
    ],
)
def test_print_queued_when_not_ready(printer, config, setup, expected):
    p, fake = printer
    setup(fake)
    svc = LabelService(config)
    svc.printers["m110"] = p
    _, result, job_id = svc.print("text", {"text": "x"}, "m110", "40x30")
    assert result.ok and result.details["queued"] and expected in result.message
    assert END not in bytes(fake.received)  # nothing was sent yet
    assert svc.history.get(job_id)["state"] == "queued"
    # printer ready again -> the queue prints it
    fake.on, fake.lid_open, fake.paper = True, False, True
    p._status = None
    svc.queue.run_once()
    job = svc.history.get(job_id)
    assert job["state"] == "printed" and job["ok"]
    assert bytes(fake.received).count(END) == 1


@pytest.mark.parametrize("media_id", ["20x10", "25x10", "40x30", "50x80"])
@pytest.mark.parametrize("template_id", sorted(SAMPLES))
def test_templates_fit_phomemo_labels(printer, config, template_id, media_id):
    p, _ = printer
    svc = LabelService(config)
    svc.printers["m110"] = p
    label = svc.render(template_id, SAMPLES[template_id], "m110", media_id)
    r = label.raster()
    assert (r.width, r.height) == (label.media.across_dots, label.media.along_dots)


def test_status(printer):
    p, fake = printer
    st = p.status(max_age=0)
    assert st.ready and st.message == "Ready · battery 80%"
    fake.lid_open = True
    st = p.status(max_age=0)
    assert st.online and not st.ready and st.errors == ["Lid open"]
    fake.on = False
    st = p.status(max_age=0)
    assert not st.online and "switched off" in st.message


def test_status_missing_device(tmp_path):
    p = PhomemoPrinter("m", "M", {"device": f"file://{tmp_path}/nope"}, None)
    st = p.status(max_age=0)
    assert not st.online and "not found" in st.message


def test_parse_replies():
    from label_station.printers.phomemo import parse_replies

    events, rest = parse_replies(bytes.fromhex("1a0689" "1a0598" "00" "1a0f0c" "1a07020203" "1a04"))
    assert events == [(6, 0x89), (5, 0x98), (15, 0x0C), (7, 2)]
    assert rest == b"\x1a\x04"


def test_bad_options():
    with pytest.raises(ValueError):
        PhomemoPrinter("x", "x", {"model": "M02"}, None)
    with pytest.raises(ValueError):
        PhomemoPrinter("x", "x", {"device": "tcp://1.2.3.4:9100"}, None)


def test_virtual_printer_can_emulate_phomemo(tmp_path):
    from label_station.printers.virtual import VirtualPrinter

    v = VirtualPrinter("v", "V", {"emulate": "M110S", "directory": str(tmp_path)}, None)
    assert v.get_media("40x30").dpi == 203


# -- Q30 / Q31 (D-series protocol, USB serial) ------------------------------------------
@pytest.fixture
def q31(fake):
    return PhomemoPrinter("q31", "Q31", {"model": "Q31", "device": f"file://{fake.path}"}, None), fake


def test_q31_media(q31):
    p, _ = q31
    assert p.default_media == "12x40"
    m = p.get_media("12x40")
    assert (m.across_dots, m.along_dots, m.kind) == (96, 320, "die-cut")
    assert p.get_media("14x40").across_dots == 96  # the head is 12 mm wide
    assert p.get_media("12").continuous and p.get_media("12").across_dots == 96
    assert p.get_media("d14").kind == "round"


def test_q31_job_bytes(q31, config):
    p, _ = q31
    svc = LabelService(config)
    svc.printers["q31"] = p
    label = svc.render("text", {"text": "Hi"}, "q31", "12x40")
    raster = label.raster()
    assert raster.size == (96, 320)  # a line runs across the 12 mm label
    data = p.job_bytes([raster], label.media)
    lines = round(320 * 193 / 203)  # scaled along the feed: the Q31 advances 193 lines/inch
    assert data.startswith(b"\x1f\x11\x24\x00\x1b@\x1dv0\x00" + (12).to_bytes(2, "little") + lines.to_bytes(2, "little"))
    assert data.endswith(Q_END) and len(data) == 4 + 2 + 8 + 12 * lines + 3
    cont = p.get_media("12")
    data = p.job_bytes([raster], cont)
    assert not data.endswith(Q_END)  # continuous tape: feed with blank lines, no gap stop


@pytest.mark.parametrize("media_id", ["12x40", "12x22", "d14", "15"])
@pytest.mark.parametrize("template_id", sorted(SAMPLES))
def test_templates_fit_q31_labels(q31, config, template_id, media_id):
    p, _ = q31
    svc = LabelService(config)
    svc.printers["q31"] = p
    label = svc.render(template_id, SAMPLES[template_id], "q31", media_id)
    r = label.raster()
    assert r.width == label.media.across_dots


def test_q31_print(q31, config):
    p, fake = q31
    svc = LabelService(config)
    svc.printers["q31"] = p
    _, result, _ = svc.print("serial", {"serial": "SN-1"}, "q31", "14x40")
    assert result.ok and result.message == "Printed 1 label"
    assert bytes(fake.received).count(Q_END) == 1


def test_status_survives_dropped_first_command(q31):
    p, fake = q31
    fake.drop_first = True
    st = p.status(max_age=0)
    assert st.online and st.ready and "battery" in st.message


def test_q31_offset_moves_print_towards_bottom(q31):
    from PIL import Image, ImageDraw

    p, _ = q31
    design = Image.new("L", (320, 96), 255)
    ImageDraw.Draw(design).line([(0, 0), (319, 0)], fill=0)  # line along the label's top edge
    raster = design.rotate(90, expand=True)  # as the print pipeline does
    p.feed_dpi = 203  # 1:1 rows, to keep the check simple

    def first_row(offset):
        p.offset_dots = offset
        job = p.job_bytes([raster], p.get_media("12x40"))
        return int.from_bytes(job[14:14 + 12], "big")  # 96 bits, leftmost dot = highest bit

    assert first_row(0) & 1  # the label's top edge is the raster's right-most dot
    assert first_row(2) == 0b100  # moved 2 dots towards the label's bottom edge



# -- settings ------------------------------------------------------------------------------
def test_m110_settings(printer):
    p, fake = printer
    items = {i["id"]: i for i in p.settings()}
    assert items["firmware"]["value"] == "2.2.3" and items["serial"]["value"] == "Q467G5BK8180114"
    assert items["auto_off"]["value"] == 4 and items["auto_off"]["options"][0]["label"] == "Never"
    assert items["density"]["value"] == 10 and items["speed"]["value"] == 5


def test_m110_change_auto_off(printer):
    p, fake = printer
    assert p.change_setting("auto_off", 0)["value"] == 0 and fake.timer == 0
    assert SET_TIMER + b"\x00" in bytes(fake.received)
    for bad in (13, -1, "x"):
        with pytest.raises(ValueError):
            p.change_setting("auto_off", bad)


def test_m110_settings_when_off(printer):
    p, fake = printer
    fake.on = False
    items = p.settings()
    assert items[0]["readonly"] and "unavailable" in items[0]["value"]
    assert [i["id"] for i in items[1:]] == ["density", "speed"]  # still changeable
    with pytest.raises(Exception, match="switch it on"):
        p.change_setting("auto_off", 2)


def test_density_setting_reaches_the_job(printer, config):
    p, _ = printer
    svc = LabelService(config)
    svc.printers["m110"] = p
    p.save_local = svc._save_printer_setting
    p.change_setting("density", 14)
    raster = svc.render("text", {"text": "x"}, "m110", "40x30").raster()
    assert p.job_bytes([raster]).startswith(b"\x1bN\x0d\x05\x1bN\x04\x0e")
    with pytest.raises(ValueError):
        p.change_setting("density", 16)


def test_q31_auto_off_is_read_only(q31):
    p, fake = q31
    items = {i["id"]: i for i in p.settings()}
    assert items["auto_off"]["readonly"] and items["auto_off"]["value"] == "≈ 20 minutes"
    assert "density" not in items
    with pytest.raises(ValueError):
        p.change_setting("auto_off", 0)

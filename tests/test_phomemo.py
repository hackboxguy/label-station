import pytest

from label_station.printers.phomemo import PhomemoPrinter, raster_bytes
from label_station.service import LabelService

from .conftest import SAMPLES


@pytest.fixture
def printer(tmp_path):
    dev = tmp_path / "lp0"
    dev.write_bytes(b"")
    return PhomemoPrinter("m110", "M110", {"model": "M110S", "device": f"file://{dev}"}, None), dev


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


def test_print_writes_protocol(printer, config):
    p, dev = printer
    svc = LabelService(config)
    svc.printers["m110"] = p
    label, result, _ = svc.print("serial", {"serial": "SN-1"}, "m110", "40x30", copies=2)
    assert result.ok
    data = dev.read_bytes()
    header = b"\x1bN\x0d\x05\x1bN\x04\x0a\x1f\x11\x0a\x1dv0\x00" + (38).to_bytes(2, "little") + (240).to_bytes(2, "little")
    assert data.startswith(header)
    assert data.count(b"\x1f\xf0\x05\x00\x1f\xf0\x03\x00") == 2
    assert len(data) == 2 * (len(header) + 38 * 240 + 8)


@pytest.mark.parametrize("media_id", ["20x10", "25x10", "40x30", "50x80"])
@pytest.mark.parametrize("template_id", sorted(SAMPLES))
def test_templates_fit_phomemo_labels(printer, config, template_id, media_id):
    p, _ = printer
    svc = LabelService(config)
    svc.printers["m110"] = p
    label = svc.render(template_id, SAMPLES[template_id], "m110", media_id)
    r = label.raster()
    assert (r.width, r.height) == (label.media.across_dots, label.media.along_dots)


def test_status(printer, tmp_path):
    p, dev = printer
    assert p.status(max_age=0).ready
    dev.unlink()
    st = p.status(max_age=0)
    assert not st.online and "not found" in st.message


def test_bad_options():
    with pytest.raises(ValueError):
        PhomemoPrinter("x", "x", {"model": "Q31"}, None)
    with pytest.raises(ValueError):
        PhomemoPrinter("x", "x", {"device": "tcp://1.2.3.4:9100"}, None)


def test_virtual_printer_can_emulate_phomemo(tmp_path):
    from label_station.printers.virtual import VirtualPrinter

    v = VirtualPrinter("v", "V", {"emulate": "M110S", "directory": str(tmp_path)}, None)
    assert v.get_media("40x30").dpi == 203

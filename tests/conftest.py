import io
import tempfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from label_station.config import Config, PrinterConfig
from label_station.service import LabelService


def make_logo() -> bytes:
    """A small transparent PNG 'logo': black ring + bar on a transparent background."""
    img = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([20, 20, 180, 180], outline=(0, 0, 0, 255), width=24)
    d.rectangle([200, 60, 280, 140], fill=(20, 20, 20, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


LOGO = make_logo()
with tempfile.TemporaryDirectory() as _tmp:
    from label_station.images import ImageStore

    LOGO_ID = ImageStore(Path(_tmp)).save(LOGO)["id"]


@pytest.fixture
def config(tmp_path):
    from label_station.images import ImageStore

    ImageStore(tmp_path / "images").save(LOGO)  # same bytes -> same id as LOGO_ID
    return Config(
        data_dir=tmp_path,
        default_printer="virtual",
        printers=[
            PrinterConfig("virtual", "Virtual", "virtual", "62", {"emulate": "QL-700", "directory": str(tmp_path / "prints")}),
            # tcp:// devices are never contacted unless a job is printed
            PrinterConfig("netql", "Network QL", "brother_ql", "29", {"model": "QL-700", "device": "tcp://127.0.0.1:9"}),
        ],
    )


@pytest.fixture
def service(config):
    return LabelService(config)


SAMPLES = {
    "device": {"hostname": "nas-01", "model": "Raspberry Pi 4", "mac": "dca632010203", "serial": "100000001234abcd", "ip": "192.168.1.10"},
    "serial": {"serial": "TC52-21345B0123", "product": "Zebra TC52"},
    "cable": {"text": "NAS -> switch p4", "text2": "CAT6"},
    "adapter": {"device": "Router", "voltage": "12V", "current": "2A"},
    "storage": {"title": "Christmas lights", "contents": "LED strings\nCords", "location": "Garage", "qr": "https://x"},
    "food": {"item": "Soup"},
    "wifi": {"ssid": "Home;Net", "password": "p:a,ss"},
    "text": {"text": "Hello\nWorld", "qr": "hi"},
    "image": {"image": LOGO_ID, "caption": "Workshop"},
}

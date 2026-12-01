import pytest

from label_station.config import Config, PrinterConfig
from label_station.service import LabelService


@pytest.fixture
def config(tmp_path):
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
}

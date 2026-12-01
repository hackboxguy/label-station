"""Demo instance of label-station with made-up data, for README screenshots.

No real printers or network are touched: printers are simulated (they save PNGs to a temporary
directory and report fixed states), the network scan returns fictitious devices, and the
history is pre-filled.

    python tools/screenshots/demo_server.py [port]     # default 8099
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import uvicorn

from label_station import network
from label_station.api import create_app
from label_station.config import Config, PrinterConfig
from label_station.network import Device
from label_station.printers import DRIVERS
from label_station.printers.base import PrinterStatus
from label_station.printers.virtual import VirtualPrinter


class DemoPrinter(VirtualPrinter):
    """A virtual printer that reports a fixed, configurable state."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.driver = self.options.get("show_driver", "demo")
        self.detects_media = bool(self.options.get("detects_media", False))

    def _read_status(self) -> PrinterStatus:
        o = self.options
        return PrinterStatus(
            online=o.get("online", True),
            ready=o.get("ready", True),
            media_id=o.get("media_id"),
            errors=list(o.get("errors", [])),
            message=o.get("message", "Ready"),
            battery=o.get("battery"),
        )


DEVICES = [
    Device("192.168.1.1", "D8:50:E6:12:34:56", "router", "ASUSTek COMPUTER INC.", "eth0"),
    Device("192.168.1.10", "90:1B:0E:AB:CD:01", "nas-01", "Fujitsu Technology Solutions", "eth0"),
    Device("192.168.1.21", "48:55:19:17:00:21", "esp-kitchen-light", "Espressif Inc.", "eth0"),
    Device("192.168.1.22", "48:55:19:17:00:22", "esp-garage-door", "Espressif Inc.", "eth0"),
    Device("192.168.1.30", "EC:71:DB:00:00:30", "camera-garden", "Reolink Innovation Limited", "eth0"),
    Device("192.168.1.40", "30:05:5C:00:00:40", "printer-office", "Brother industries, LTD.", "eth0"),
    Device("192.168.1.50", "DC:A6:32:00:00:50", "pi4-label-station", "Raspberry Pi Trading Ltd", "eth0", self=True),
    Device("192.168.1.61", "98:E7:43:00:00:61", "laptop-work", "Dell Inc.", "eth0"),
    Device("192.168.1.77", "DA:A1:19:00:00:77", "", "", "eth0", random_mac=True),
]

HISTORY = [
    ("device", {"hostname": "nas-01", "model": "Fujitsu", "mac": "901b0eabcd01", "ip": "192.168.1.10"}, "ql700", None, 1),
    ("food", {"item": "Tomato soup", "note": "2 portions"}, "m110s", "40x30", 2),
    ("cable", {"text": "NAS → switch p4", "text2": "CAT6 · 2m"}, "ql700", "62", 1),
    ("wifi", {"ssid": "Guest-WiFi", "password": "welcome-home-2026"}, "ql700", None, 1),
    ("serial", {"serial": "TC52-21345B0123", "product": "Zebra TC52"}, "m110s", "40x30", 3),
    ("storage", {"title": "Christmas lights", "contents": "LED strings\nExtension cords", "location": "Garage B2"}, "ql700", None, 1),
]


def build_app(tmp: Path):
    DRIVERS["demo"] = DemoPrinter
    network.NetworkScanner._scan = lambda self: list(DEVICES)
    printers = [
        PrinterConfig("ql700", "Brother QL-700", "demo", "62", {
            "emulate": "QL-700", "show_driver": "brother_ql", "device": "file:///dev/usb/brother-ql",
            "detects_media": True, "media_id": "62", "message": "Ready", "directory": str(tmp / "prints"),
        }),
        PrinterConfig("m110s", "Phomemo M110S", "demo", "40x30", {
            "emulate": "M110S", "show_driver": "phomemo", "device": "file:///dev/usb/phomemo",
            "message": "Ready · battery 85%", "battery": 85, "directory": str(tmp / "prints"),
        }),
        PrinterConfig("q31", "Phomemo Q31", "demo", "12x40", {
            "emulate": "Q31", "show_driver": "phomemo", "device": "file:///dev/phomemo-q31",
            "ready": False, "errors": ["Lid open"], "message": "Lid open · battery 60%", "battery": 60,
            "directory": str(tmp / "prints"),
        }),
    ]
    app = create_app(Config(data_dir=tmp, default_printer="ql700", printers=printers))
    service = app.state.service
    for template, data, printer, media, copies in HISTORY:
        _, _, job_id = service.print(template, data, printer, media, copies=copies)
        if template in ("food", "wifi"):
            service.history.set_favorite(job_id, True)
    return app


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    with tempfile.TemporaryDirectory(prefix="label-station-demo-") as tmp:
        uvicorn.run(build_app(Path(tmp)), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()

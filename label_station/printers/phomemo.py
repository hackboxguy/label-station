"""Phomemo M110 / M110S / M120 label printers (203 dpi, 48 mm print head) over USB.

Protocol (as used by https://github.com/vivier/phomemo-tools, GPL-3.0), per label:

    ESC N 0x0D <speed>          print speed
    ESC N 0x04 <density>        print density
    1F 11 <type>                media: 0x0A labels with gaps, 0x0B continuous, 0x26 black marks
    GS v 0 <m> <xL xH> <yL yH>  raster image: bytes per line, number of lines, 1 bit = black dot
    1F F0 05 00 / 1F F0 03 00   end of label (feed to the next gap)

These printers do not answer status requests over USB, so the loaded label size can't be
detected: the user picks it in the UI (or ``default_media`` in the config).
"""
from __future__ import annotations

import os

from PIL import Image, ImageOps

from ..media import MM_PER_INCH, Media
from .base import Printer, PrinterError, PrinterStatus, PrintResult, device_path, open_device

DPI = 203
HEAD_DOTS = 384  # 48 mm
SIDE_MARGIN_MM = 1.0  # unprintable strip on each side of the label

MEDIA_TYPES = {"gaps": 0x0A, "continuous": 0x0B, "marks": 0x26}

# label sizes (width x height mm) offered by Phomemo for the M110 family
LABEL_SIZES = [
    (20, 10), (20, 20), (20, 100), (25, 10), (25, 30), (25, 38), (30, 20), (30, 25), (30, 30),
    (35, 15), (40, 20), (40, 30), (40, 40), (40, 60), (40, 80), (45, 60), (50, 20), (50, 30),
    (50, 50), (50, 70), (50, 80),
]
MODELS = ("M110", "M110S", "M120")


def _dots(mm: float) -> int:
    return round(mm * DPI / MM_PER_INCH)


def _label_media(width: int, height: int) -> Media:
    across = min(HEAD_DOTS, _dots(width - 2 * SIDE_MARGIN_MM)) // 8 * 8  # whole bytes per line
    return Media(
        id=f"{width}x{height}",
        name=f"{width} × {height} mm labels",
        kind="die-cut",
        width_mm=width,
        length_mm=height,
        across_dots=across,
        along_dots=_dots(height),
        dpi=DPI,
    )


def raster_bytes(img: Image.Image) -> tuple[int, int, bytes]:
    """(bytes per line, lines, packed data) with 1 bits for black dots."""
    mono = ImageOps.invert(img.convert("L")).convert("1", dither=Image.Dither.NONE)
    width_bytes = (mono.width + 7) // 8
    if mono.width != width_bytes * 8:
        padded = Image.new("1", (width_bytes * 8, mono.height), 0)
        padded.paste(mono, (0, 0))
        mono = padded
    return width_bytes, mono.height, mono.tobytes()


class PhomemoPrinter(Printer):
    driver = "phomemo"
    detects_media = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.model = str(self.options.get("model", "M110")).upper()
        if self.model not in MODELS:
            raise ValueError(f"unsupported Phomemo model '{self.model}' (supported: {', '.join(MODELS)})")
        self.device = str(self.options.get("device", "file:///dev/usb/lp0"))
        if not device_path(self.device):
            raise ValueError("Phomemo printers are supported over USB only (device: file:///dev/usb/lp0)")
        self.density = int(self.options.get("density", 10))  # 1 (light) .. 15 (dark)
        self.speed = int(self.options.get("speed", 5))  # 1 (slow) .. 5 (fast)
        media_type = str(self.options.get("media_type", "gaps"))
        if media_type not in MEDIA_TYPES:
            raise ValueError(f"media_type must be one of {list(MEDIA_TYPES)}")
        self.media_type = MEDIA_TYPES[media_type]
        if not 1 <= self.density <= 15 or not 1 <= self.speed <= 5:
            raise ValueError("density must be 1..15 and speed 1..5")
        self._media = [_label_media(w, h) for w, h in LABEL_SIZES]
        if self.default_media is None:
            self.default_media = "40x30"

    def media_list(self) -> list[Media]:
        return self._media

    def _read_status(self) -> PrinterStatus:
        path = device_path(self.device)
        if not os.path.exists(path):
            return PrinterStatus(online=False, ready=False, message=f"Printer not found at {path} – is it switched on and plugged in?")
        if not os.access(path, os.W_OK):
            return PrinterStatus(online=False, ready=False, message=f"No permission to use {path} – add the user to the 'lp' group")
        return PrinterStatus(online=True, ready=True, message="Connected (this printer can't report paper status)")

    def job_bytes(self, rasters: list[Image.Image]) -> bytes:
        out = bytearray()
        for img in rasters:
            width_bytes, lines, data = raster_bytes(img)
            if lines > 0xFFFF:
                raise PrinterError("label too long for this printer")
            out += b"\x1bN\x0d" + bytes([self.speed])
            out += b"\x1bN\x04" + bytes([self.density])
            out += b"\x1f\x11" + bytes([self.media_type])
            out += b"\x1dv0\x00" + width_bytes.to_bytes(2, "little") + lines.to_bytes(2, "little") + data
            out += b"\x1f\xf0\x05\x00\x1f\xf0\x03\x00"
        return bytes(out)

    def _print(self, rasters: list[Image.Image], media: Media, cut: bool) -> PrintResult:
        data = self.job_bytes(rasters)
        fd = open_device(device_path(self.device), os.O_WRONLY)
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
        finally:
            os.close(fd)
        n = len(rasters)
        return PrintResult(True, f"Sent {n} label{'s' if n != 1 else ''} to {self.name}", {"bytes": len(data)})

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

import errno
import os
import select
import time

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
        with UsbLp(device_path(self.device)) as dev:
            return self._to_status(dev.query_state())

    @staticmethod
    def _to_status(state: dict[int, int]) -> PrinterStatus:
        if not state:
            return PrinterStatus(
                online=False, ready=False,
                message="The printer doesn't answer – it is probably switched off (charging): press its power button",
            )
        errors = []
        if state.get(R_LID) == LID_OPEN:
            errors.append("Lid open")
        if state.get(R_PAPER) == PAPER_MISSING:
            errors.append("No labels detected – reseat the roll and close the lid")
        msg = "; ".join(errors) or "Ready"
        if R_BATTERY in state:
            msg += f" · battery {state[R_BATTERY]}%"
        return PrinterStatus(online=True, ready=not errors, errors=errors, message=msg)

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
        n = len(rasters)
        with UsbLp(device_path(self.device)) as dev:
            st = self._to_status(dev.query_state())
            if not st.ready:
                raise PrinterError(st.message.split(" · ")[0])
            dev.write(data, timeout=self.write_timeout)
            printed = 0
            deadline = time.monotonic() + 10 + 4 * n
            while printed < n and time.monotonic() < deadline:
                for kind, value in dev.read_replies(0.5):
                    if kind == R_PRINTED:
                        printed += 1
                    elif kind == R_LID and value == LID_OPEN:
                        raise PrinterError(f"Lid opened while printing ({printed} of {n} printed)")
                    elif kind == R_PAPER and value == PAPER_MISSING:
                        raise PrinterError(f"Ran out of labels ({printed} of {n} printed)")
        plural = "s" if n != 1 else ""
        if printed >= n:
            return PrintResult(True, f"Printed {n} label{plural}", {"printed": printed, "bytes": len(data)})
        return PrintResult(True, f"Sent {n} label{plural} (the printer confirmed {printed})", {"printed": printed, "bytes": len(data)})

    write_timeout = 8.0


# -- USB I/O ------------------------------------------------------------------------------
# Replies are "1A <type> <value>"; the printer only answers while it is switched on.
R_STATE, R_BATTERY, R_LID, R_PAPER, R_TIMER, R_PRINTED = 0x03, 0x04, 0x05, 0x06, 0x09, 0x0F
LID_CLOSED, LID_OPEN = 0x98, 0x99
PAPER_MISSING, PAPER_OK = 0x88, 0x89
QUERIES = {R_PAPER: b"\x1f\x11\x11", R_LID: b"\x1f\x11\x12", R_BATTERY: b"\x1f\x11\x08"}


def parse_replies(buf: bytes) -> tuple[list[tuple[int, int]], bytes]:
    """Split printer replies into (type, value) pairs; returns the unparsed rest."""
    events, i = [], 0
    while i < len(buf):
        if buf[i] != 0x1A:
            i += 1
            continue
        if i + 1 >= len(buf):
            break
        kind = buf[i + 1]
        if kind == 0x08:  # serial number: variable length, not used
            return events, b""
        size = 5 if kind == 0x07 else 3  # firmware version has 3 value bytes
        if i + size > len(buf):
            break
        events.append((kind, buf[i + 2]))
        i += size
    return events, buf[i:]


class UsbLp:
    """Linux USB printer device (usblp) with safe non-blocking I/O.

    * non-blocking writes + select(): a printer that is off / asleep / out of paper stops taking
      data, and a blocking write would hang forever;
    * usblp accepts one transfer at a time: wait until writable before each write;
    * wait for the last transfer to complete before close(): usblp cancels unfinished
      transfers on close, which silently truncates the job (nothing gets printed).
    """

    def __init__(self, path: str):
        self.fd = open_device(path, os.O_RDWR | os.O_NONBLOCK)
        self._buf = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            select.select([], [self.fd], [], 2.0)  # let a pending transfer finish
        finally:
            os.close(self.fd)

    def write(self, data: bytes, timeout: float = 8.0, chunk: int = 4096) -> None:
        sent = 0
        deadline = time.monotonic() + timeout
        while sent < len(data):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [self.fd], [], remaining)[1]:
                if sent == 0:
                    raise PrinterError("The printer isn't accepting data – is it switched on?")
                raise PrinterError(f"The printer stopped accepting data ({sent} of {len(data)} bytes sent)")
            try:
                n = os.write(self.fd, data[sent : sent + chunk])
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno in (errno.ENODEV, errno.EIO, errno.ESHUTDOWN):
                    raise PrinterError(f"The printer disconnected ({exc.strerror})") from None
                raise
            sent += n
            deadline = time.monotonic() + timeout  # progress extends the deadline
        if not select.select([], [self.fd], [], timeout)[1]:  # last transfer completed
            raise PrinterError("The printer didn't take the end of the job")

    def read_replies(self, timeout: float) -> list[tuple[int, int]]:
        end = time.monotonic() + timeout
        events: list[tuple[int, int]] = []
        while time.monotonic() < end:
            if not select.select([self.fd], [], [], max(0.0, end - time.monotonic()))[0]:
                break
            try:
                chunk = os.read(self.fd, 64)
            except (BlockingIOError, InterruptedError):
                continue
            if not chunk:
                time.sleep(0.02)  # nothing to read (e.g. a plain file)
                continue
            new, self._buf = parse_replies(self._buf + chunk)
            events += new
            if new:
                break
        return events

    def query_state(self, timeout: float = 0.8) -> dict[int, int]:
        """{reply type: value} for paper, lid and battery; empty if the printer doesn't answer."""
        state: dict[int, int] = {}
        for kind, query in QUERIES.items():
            if not select.select([], [self.fd], [], timeout)[1]:
                break
            try:
                os.write(self.fd, query)
            except BlockingIOError:
                break
            end = time.monotonic() + timeout
            while kind not in state and time.monotonic() < end:
                for k, v in self.read_replies(end - time.monotonic()):
                    state[k] = v
            if not state:  # no answer to the first query: switched off
                break
        return state

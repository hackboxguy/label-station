"""Phomemo label printers over USB (203 dpi).

Two protocol families (reverse-engineered by https://github.com/vivier/phomemo-tools and
https://github.com/peterparnes/phomymo):

M110 / M110S / M120 (48 mm head, USB printer class -> /dev/usb/lpN), per label:

    ESC N 0x0D <speed>          print speed
    ESC N 0x04 <density>        print density
    1F 11 <type>                media: 0x0A labels with gaps, 0x0B continuous, 0x26 black marks
    GS v 0 <m> <xL xH> <yL yH>  raster image: bytes per line, number of lines, 1 bit = black dot
    1F F0 05 00 / 1F F0 03 00   end of label (feed to the next gap)

Q30 / Q31 / D30 "D-series" (12-15 mm labels, USB serial -> /dev/ttyACMn), per label:

    1F 11 24 00                 start of job
    ESC @                       initialise
    GS v 0 ...                  raster, rotated so a line runs across the narrow label (96 dots)
    ESC d 0                     print, stop at the next gap
                                (continuous tape: blank lines instead, to feed past the tear edge)

Measured on a Q31: the head is 96 dots (12 mm at 203 dpi) across, but the paper advances at
~193 lines/inch, so rasters are scaled along the feed (``feed_dpi``) to print true to size.
Lines wider than the head are rejected (reply 1A 0B B8).

Both answer status queries (1F 11 xx -> 1A <type> <value>) while switched on; see UsbLp.
The loaded label *size* can't be read: the user picks it (or ``default_media``).
"""
from __future__ import annotations

import errno
import os
import select
import time
import tty

from PIL import Image, ImageOps

from ..media import MM_PER_INCH, Media
from .base import Printer, PrinterError, PrinterStatus, PrintResult, device_path, open_device

DPI = 203
HEAD_DOTS = 384  # 48 mm
SIDE_MARGIN_MM = 1.0  # unprintable strip on each side of the label

MEDIA_TYPES = {"gaps": 0x0A, "continuous": 0x0B, "marks": 0x26}
# auto power-off: read 1F 11 0E -> 1A 09 <n>; write ESC @ + 1B 4E 07 <n> (documented for the M08F,
# verified to store and read back on an M110S); 0 = never on the M08F, 5-minute steps there
AUTO_OFF_MAX = 12

# label sizes (width x height mm) offered by Phomemo for the M110 family
LABEL_SIZES = [
    (20, 10), (20, 20), (20, 100), (25, 10), (25, 30), (25, 38), (30, 20), (30, 25), (30, 30),
    (35, 15), (40, 20), (40, 30), (40, 40), (40, 60), (40, 80), (45, 60), (50, 20), (50, 30),
    (50, 50), (50, 70), (50, 80),
]
M_MODELS = ("M110", "M110S", "M120")
Q_MODELS = ("Q30", "Q30S", "Q31", "D30")
MODELS = M_MODELS + Q_MODELS

# Q30 / Q31 / D30 labels: (width across the head, length) in mm
Q_LABEL_SIZES = [(12, 22), (12, 30), (12, 40), (12, 50), (14, 30), (14, 40), (14, 50), (15, 30), (15, 40), (15, 50)]
Q_TAPE_WIDTHS = (12, 14, 15)
Q_HEAD_DOTS = 96  # 12 mm
Q_FEED_DPI = 193  # paper advance (lines per inch), measured on a Q31 (head: 203 dpi)
Q_FEED_MM = 7  # moves continuous tape past the tear edge
Q_OFFSET_DOTS = 1  # measured on a Q31: centres the 96-dot print on the 12 mm label
# Known issue (Q31): the first label after a pause can lose its beginning (the paper isn't at
# the print position yet). Labels printed right after another one come out correctly. Paced
# sending made it worse (and shortened labels), so jobs are sent at full speed.


def _dots(mm: float) -> int:
    return round(mm * DPI / MM_PER_INCH)


def _q_media() -> list[Media]:
    media = [
        Media(
            id=f"{w}x{h}", name=f"{w} × {h} mm labels", kind="die-cut", width_mm=w, length_mm=h,
            across_dots=min(Q_HEAD_DOTS, _dots(w) // 8 * 8), along_dots=_dots(h), dpi=DPI,
        )
        for w, h in Q_LABEL_SIZES
    ]
    media.append(
        Media(id="d14", name="14 mm round labels", kind="round", width_mm=14, length_mm=14,
              across_dots=Q_HEAD_DOTS, along_dots=Q_HEAD_DOTS, dpi=DPI)
    )
    media += [
        Media(
            id=f"{w}", name=f"{w} mm continuous", kind="continuous", width_mm=w, length_mm=None,
            across_dots=min(Q_HEAD_DOTS, _dots(w) // 8 * 8), along_dots=None, dpi=DPI,
            min_length_dots=_dots(10), max_length_dots=_dots(250),
        )
        for w in Q_TAPE_WIDTHS
    ]
    return media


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
            raise ValueError("Phomemo printers are supported over USB only (e.g. file:///dev/usb/lp0, file:///dev/ttyACM0)")
        self.density = int(self.options.get("density", 10))  # 1 (light) .. 15 (dark)
        self.speed = int(self.options.get("speed", 5))  # 1 (slow) .. 5 (fast)
        media_type = str(self.options.get("media_type", "gaps"))
        if media_type not in MEDIA_TYPES:
            raise ValueError(f"media_type must be one of {list(MEDIA_TYPES)}")
        self.media_type = MEDIA_TYPES[media_type]
        if not 1 <= self.density <= 15 or not 1 <= self.speed <= 5:
            raise ValueError("density must be 1..15 and speed 1..5")
        self.family = "q" if self.model in Q_MODELS else "m"
        if self.family == "q":
            self._media = _q_media()
            self.default_media = self.default_media or "12x40"
            self.feed_dpi = float(self.options.get("feed_dpi", Q_FEED_DPI))
            # the label sits a little off-centre under the head: move the print across the label
            # (positive = towards the label's bottom edge, in dots)
            self.offset_dots = int(self.options.get("offset_dots", Q_OFFSET_DOTS))
        else:
            self._media = [_label_media(w, h) for w, h in LABEL_SIZES]
            self.default_media = self.default_media or "40x30"
        self._init_settings()

    # -- settings ---------------------------------------------------------------------
    def _init_settings(self) -> None:
        if self.family == "m":
            self.LOCAL_SETTINGS = {
                "density": {
                    "label": "Print darkness", "attr": "density",
                    "options": [(n, f"{n}" + (" (light)" if n == 1 else " (dark)" if n == 15 else " (default)" if n == 10 else "")) for n in range(1, 16)],
                    "help": "Sent with every label. Raise it for faint prints, lower it for smudged ones.",
                },
                "speed": {
                    "label": "Print speed", "attr": "speed",
                    "options": [(n, f"{n}" + (" (slow, sharpest)" if n == 1 else " (fast, default)" if n == 5 else "")) for n in range(1, 6)],
                    "help": "Sent with every label. Slower can give crisper fine lines.",
                },
            }

    @property
    def has_settings(self) -> bool:
        return True  # device info is always shown

    def _auto_off_item(self, level: int) -> dict:
        label = (lambda n: "Never" if n == 0 else f"≈ {n * 5} minutes")
        item = {
            "id": "auto_off", "label": "Auto power-off", "value": level,
            "help": "Stored in the printer. Phomemo documents 5-minute steps for similar models; "
                    "this printer's exact steps aren't published.",
        }
        if self.family != "m":  # writing it is only verified on the M110S
            return item | {"readonly": True, "value": label(level)}
        levels = list(range(0, AUTO_OFF_MAX + 1))
        if level not in levels:
            levels.append(level)
        return item | {"options": [{"value": n, "label": label(n)} for n in levels]}

    def _device_items(self) -> list[dict]:
        with self._lock, UsbLp(device_path(self.device)) as dev:
            if not dev.query_state():
                raise PrinterError("the printer doesn't answer – switched off?")
            fw = dev.ask(b"\x1f\x11\x07", 0x07, 3)
            serial = dev.ask(b"\x1f\x11\x09", 0x08, 15)
            timer = dev.ask(b"\x1f\x11\x0e", 0x09, 1)
        items = []
        if fw:
            items.append({"id": "firmware", "label": "Firmware", "readonly": True, "value": ".".join(str(b) for b in fw)})
        if serial:
            items.append({"id": "serial", "label": "Serial number", "readonly": True,
                          "value": serial.decode("ascii", "replace").strip("\x00 ")})
        if timer:
            items.append(self._auto_off_item(timer[0]))
        return items

    def settings(self) -> list[dict]:
        try:
            device = self._device_items()
        except (PrinterError, OSError) as exc:
            device = [{"id": "device", "label": "Printer info", "readonly": True, "value": f"unavailable – {exc}"}]
        return device + self.local_items()

    def change_setting(self, key: str, value) -> dict:
        if key != "auto_off":
            return super().change_setting(key, value)
        if self.family != "m":
            raise ValueError("the auto power-off can only be changed on M110/M110S/M120 printers")
        try:
            level = int(value)
        except (TypeError, ValueError):
            raise ValueError("auto power-off must be a number") from None
        if not 0 <= level <= AUTO_OFF_MAX:
            raise ValueError(f"auto power-off must be 0..{AUTO_OFF_MAX}")
        with self._lock, UsbLp(device_path(self.device)) as dev:
            if not dev.query_state():
                raise PrinterError("the printer doesn't answer – switch it on first")
            dev.write(b"\x1b\x40\x1b\x4e\x07" + bytes([level]))  # ESC @, ESC N 07 n
            back = dev.ask(b"\x1f\x11\x0e", 0x09, 1)
        if not back or back[0] != level:
            raise PrinterError(f"The printer reports {back[0] if back else 'nothing'} after setting {level}")
        return self._auto_off_item(level)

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
        return PrinterStatus(online=True, ready=not errors, errors=errors, message=msg, battery=state.get(R_BATTERY))

    def job_bytes(self, rasters: list[Image.Image], media: Media | None = None) -> bytes:
        if self.family == "q":
            return self._q_job_bytes(rasters, media)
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

    def _q_job_bytes(self, rasters: list[Image.Image], media: Media | None) -> bytes:
        continuous = bool(media and media.continuous)
        out = bytearray()
        for img in rasters:
            # same orientation as the Phomemo app: the label's top edge leads
            img = img.rotate(180)
            if self.offset_dots:  # the design's top is on the raster's right-hand side
                shifted = Image.new("L", img.size, 255)
                shifted.paste(img.convert("L"), (-self.offset_dots, 0))
                img = shifted
            # the paper advance (feed_dpi) differs from the head's dot pitch: rescale along the feed
            lines = round(img.height * self.feed_dpi / DPI)
            if lines != img.height:
                img = img.convert("L").resize((img.width, lines), Image.Resampling.NEAREST)
            if continuous:  # blank lines so the end of the label clears the tear edge
                fed = Image.new("L", (img.width, img.height + round(Q_FEED_MM * self.feed_dpi / MM_PER_INCH)), 255)
                fed.paste(img, (0, 0))
                img = fed
            width_bytes, lines, data = raster_bytes(img)
            out += b"\x1f\x11\x24\x00\x1b@"
            out += b"\x1dv0\x00" + width_bytes.to_bytes(2, "little") + lines.to_bytes(2, "little") + data
            if not continuous:
                out += b"\x1bd\x00"  # stop at the next gap
        return bytes(out)

    def _print(self, rasters: list[Image.Image], media: Media, cut: bool) -> PrintResult:
        """Send one label at a time and wait for the printer's "printed" reply before the next:
        accurate counts, and the printer's small buffer is never overrun."""
        n = len(rasters)
        printed = sent_bytes = 0
        with UsbLp(device_path(self.device)) as dev:
            st = self._to_status(dev.query_state())
            if not st.ready:
                raise PrinterError(st.message.split(" · ")[0])
            for i, raster in enumerate(rasters):
                data = self.job_bytes([raster], media)
                dev.write(data, timeout=self.write_timeout)
                sent_bytes += len(data)
                # the first label after an idle period can take a while (engine wake-up)
                if self._wait_printed(dev, printed, n, timeout=30.0 if i == 0 else 15.0):
                    printed += 1
        plural = "s" if n != 1 else ""
        details = {"printed": printed, "bytes": sent_bytes}
        if printed >= n:
            return PrintResult(True, f"Printed {n} label{plural}", details)
        return PrintResult(True, f"Sent {n} label{plural} (the printer confirmed {printed})", details)

    def _wait_printed(self, dev: "UsbLp", printed: int, n: int, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for kind, value in dev.read_replies(0.5):
                if kind == R_PRINTED:
                    return True
                if kind == R_LID and value == LID_OPEN:
                    raise PrinterError(f"Lid opened while printing ({printed} of {n} printed)")
                if kind == R_PAPER and value == PAPER_MISSING:
                    raise PrinterError(f"Ran out of labels ({printed} of {n} printed)")
        return False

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
        self.fd = open_device(path, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
        if os.isatty(self.fd):  # USB serial (Q30/Q31): raw 8-bit, no echo / line editing
            tty.setraw(self.fd)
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

    def ask(self, query: bytes, kind: int, size: int, timeout: float = 1.0, tries: int = 2) -> bytes | None:
        """Send a query and return the ``size`` value bytes of the reply "1A <kind> ..."."""
        for _ in range(tries):
            if not select.select([], [self.fd], [], timeout)[1]:
                return None
            try:
                os.write(self.fd, query)
            except BlockingIOError:
                continue
            buf, end = b"", time.monotonic() + timeout
            while time.monotonic() < end:
                if select.select([self.fd], [], [], 0.05)[0]:
                    try:
                        buf += os.read(self.fd, 64)
                    except (BlockingIOError, InterruptedError):
                        pass
                i = buf.find(bytes([0x1A, kind]))
                if i >= 0 and len(buf) >= i + 2 + size:
                    return buf[i + 2 : i + 2 + size]
        return None

    def query_state(self, timeout: float = 0.6, rounds: int = 2) -> dict[int, int]:
        """{reply type: value} for paper, lid and battery; empty if the printer doesn't answer.

        Replies are matched by type, not order: the Q30/Q31 (USB serial) drop the first command
        after the port is opened and answer the rest late, so ask again for anything missing.
        """
        state: dict[int, int] = {}
        for _ in range(rounds):
            missing = [(k, q) for k, q in QUERIES.items() if k not in state]
            if not missing:
                break
            for kind, query in missing:
                if not select.select([], [self.fd], [], timeout)[1]:
                    return state  # not taking data
                try:
                    os.write(self.fd, query)
                except BlockingIOError:
                    return state
                end = time.monotonic() + timeout
                while kind not in state and time.monotonic() < end:
                    for k, v in self.read_replies(end - time.monotonic()):
                        state[k] = v
            if not state and _ > 0:
                break
        for k, v in self.read_replies(0.2):  # late stragglers
            state[k] = v
        return state

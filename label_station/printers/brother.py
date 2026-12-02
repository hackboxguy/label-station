"""Brother QL series driver (QL-500 ... QL-1110NWB) built on the brother_ql_next library.

``device`` may be:
  * ``file:///dev/usb/lp0``           - Linux USB printer device (status + media detection)
  * ``usb://0x04f9:0x2042[/serial]``   - libusb via pyusb (status + media detection)
  * ``tcp://192.168.1.20:9100``        - network models (print only, no status)
"""
from __future__ import annotations

import logging
import os
import select
import time

from PIL import Image

from ..media import Media
from .base import Printer, PrinterError, PrinterStatus, PrintResult, device_path, open_device

log = logging.getLogger(__name__)

STATUS_REQUEST = b"\x1b\x69\x53"  # ESC i S
BROTHER_USB_VENDOR = "04f9"
IN_USE = "In use by another print job"

# Undocumented "ESC i U" settings, reverse-engineered from Brother's setting tool for the QL-700
# (https://marc.schuetze.io/blog/brother-ql700-auto-power-off/): read = ESC i U <key> 01,
# write = ESC i U <key> 00 <value>; the reply is a 32-byte status block with byte 18 = 0xF0,
# byte 30 = value, byte 31 = ack. Only the auto power-off key ('A') is used – other keys exist
# and probing them can reset printer settings.
SETTING_PREFIX = b"\x1b\x69\x55"
AUTO_POWER_OFF = b"A"
POWER_OFF_CHOICES = [0, 10, 20, 30, 40, 50, 60]  # minutes; Brother's own tool offers this range
SYSFS_USB = "/sys/bus/usb/devices"


def brother_on_usb(sysfs: str = SYSFS_USB) -> bool:
    """A Brother device is attached to USB (even if its /dev/usb/lpN node is gone)."""
    try:
        entries = os.listdir(sysfs)
    except OSError:
        return False
    for entry in entries:
        try:
            with open(os.path.join(sysfs, entry, "idVendor")) as fh:
                if fh.read().strip() == BROTHER_USB_VENDOR:
                    return True
        except OSError:
            continue
    return False
INITIALIZE = b"\x1b\x40"  # ESC @
RESPONSE_SIZE = 32


def _labels(model_id: str):
    """Labels usable with ``model_id``.

    (brother_ql's ``Label.works_with_model`` ignores ``restricted_to_models``, so check it here.)
    """
    from brother_ql.labels import ALL_LABELS

    return [lbl for lbl in ALL_LABELS if not lbl.restricted_to_models or model_id in lbl.restricted_to_models]


class _Transport:
    """Minimal I/O wrapper: direct device file access, or a brother_ql backend."""

    def __init__(self, device: str):
        self.device = device
        self.fd: int | None = None
        self.backend = None
        path = device_path(device)
        if path:
            self.fd = open_device(path)
        else:
            from brother_ql.backends import backend_factory, guess_backend

            be = backend_factory(guess_backend(device))
            self.backend = be["backend_class"](device)

    @property
    def can_read(self) -> bool:
        return self.fd is not None or not self.device.startswith("tcp://")

    def write(self, data: bytes) -> None:
        if self.fd is not None:
            view = memoryview(data)
            while view:
                n = os.write(self.fd, view)
                view = view[n:]
        else:
            self.backend.write(data)

    def read(self, timeout: float) -> bytes:
        if self.fd is not None:
            ready, _, _ = select.select([self.fd], [], [], timeout)
            return os.read(self.fd, 64) if ready else b""
        end = time.time() + timeout
        while time.time() < end:
            data = self.backend.read()
            if data:
                return data
            time.sleep(0.01)
        return b""

    def close(self) -> None:
        try:
            if self.fd is not None:
                os.close(self.fd)
            elif self.backend is not None:
                self.backend.dispose()
        except Exception:  # pragma: no cover - best effort
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _parse(chunk: bytes) -> dict | None:
    from brother_ql.reader import interpret_response

    try:
        return interpret_response(chunk)
    except Exception:
        return None


class BrotherQLPrinter(Printer):
    driver = "brother_ql"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from brother_ql.models import ModelsManager

        self.model_id = self.options.get("model", "QL-700")
        try:
            self.model = ModelsManager()[self.model_id]
        except KeyError:
            raise ValueError(f"unknown Brother model '{self.model_id}'") from None
        self.device = self.options.get("device", "file:///dev/usb/lp0")
        self.detects_media = not self.device.startswith("tcp://")
        self._media = self._build_media()
        self.cut_mode = "each"
        if self.model.cutting:
            self.LOCAL_SETTINGS = {
                "cut_mode": {
                    "label": "Cutting",
                    "attr": "cut_mode",
                    "options": [("each", "After every label"), ("end", "Once, after the last label")],
                    "help": "“Once” keeps the labels of a batch / copies together on one strip.",
                }
            }

    # -- media ------------------------------------------------------------------------
    def _build_media(self) -> list[Media]:
        from brother_ql.labels import Color, FormFactor

        kinds = {FormFactor.ENDLESS: "continuous", FormFactor.DIE_CUT: "die-cut", FormFactor.ROUND_DIE_CUT: "round"}
        min_len, max_len = self.model.min_max_length_dots
        out = []
        for lbl in _labels(self.model_id):
            if lbl.color != Color.BLACK_WHITE and not self.model.two_color:
                continue
            kind = kinds[lbl.form_factor]
            out.append(
                Media(
                    id=lbl.identifier,
                    name=lbl.name,
                    kind=kind,
                    width_mm=lbl.tape_size[0],
                    length_mm=lbl.tape_size[1] or None,
                    across_dots=lbl.dots_printable[0],
                    along_dots=lbl.dots_printable[1] or None,
                    dpi=300,
                    min_length_dots=min_len if kind == "continuous" else 0,
                    max_length_dots=max_len if kind == "continuous" else 0,
                )
            )
        return out

    def media_list(self) -> list[Media]:
        return self._media

    def _media_from_status(self, st: dict) -> str | None:
        from brother_ql.labels import Color, FormFactor

        width, length, mtype = st.get("media_width"), st.get("media_length"), st.get("media_type")
        for lbl in _labels(self.model_id):
            if lbl.color != Color.BLACK_WHITE:
                continue
            if mtype == "Continuous length tape" and lbl.form_factor == FormFactor.ENDLESS and lbl.tape_size[0] == width:
                return lbl.identifier
            if mtype == "Die-cut labels" and lbl.form_factor != FormFactor.ENDLESS and lbl.tape_size == (width, length):
                return lbl.identifier
        return None

    # -- status -----------------------------------------------------------------------
    def _query(self, t: _Transport, timeout: float = 3.0) -> dict:
        t.write(b"\x00" * self.model.num_invalidate_bytes + INITIALIZE + STATUS_REQUEST)
        buf = b""
        end = time.time() + timeout
        while time.time() < end and len(buf) < RESPONSE_SIZE:
            buf += t.read(max(0.0, end - time.time()))
        parsed = _parse(buf[:RESPONSE_SIZE]) if len(buf) >= RESPONSE_SIZE else None
        if not parsed:
            raise PrinterError("No status reply from the printer (is it switched on?)")
        return parsed

    def _to_status(self, st: dict) -> PrinterStatus:
        errors = list(st.get("errors") or [])
        media_id = self._media_from_status(st)
        if st.get("media_type") == "No media":
            errors.append("No labels loaded")
        msg = "Ready" if not errors else "; ".join(errors)
        return PrinterStatus(online=True, ready=not errors, media_id=media_id, errors=errors, message=msg)

    # -- settings ---------------------------------------------------------------------
    @property
    def _has_power_off(self) -> bool:
        return self.model_id == "QL-700" and bool(device_path(self.device))

    @property
    def has_settings(self) -> bool:
        return self._has_power_off or bool(self.LOCAL_SETTINGS)

    def _setting_io(self, command: bytes) -> int:
        """Send an ESC i U command and return the value byte of the acknowledged reply."""
        if self._in_use_elsewhere():
            raise PrinterError(IN_USE)
        with _Transport(self.device) as t:
            t.write(command)
            buf = b""
            end = time.time() + 3
            while time.time() < end:
                buf += t.read(max(0.0, end - time.time()))
                while len(buf) >= RESPONSE_SIZE:
                    reply, buf = buf[:RESPONSE_SIZE], buf[RESPONSE_SIZE:]
                    if reply[:3] == b"\x80\x20\x42" and reply[18] == 0xF0:
                        if reply[31] != 1:
                            raise PrinterError("The printer did not accept the setting")
                        return reply[30]
        raise PrinterError("No reply from the printer (is it switched on?)")

    def _power_off_minutes(self) -> int:
        return self._setting_io(SETTING_PREFIX + AUTO_POWER_OFF + b"\x01") * 10

    def _power_off_setting(self, minutes: int) -> dict:
        labels = {0: "Never"} | {m: f"after {m} minutes" for m in POWER_OFF_CHOICES[1:]}
        return {
            "id": "auto_power_off",
            "label": "Auto power-off",
            "value": minutes,
            "options": [{"value": m, "label": labels[m]} for m in POWER_OFF_CHOICES]
            + ([{"value": minutes, "label": f"after {minutes} minutes"}] if minutes not in labels else []),
            "help": "Stored in the printer. When it switches itself off, print jobs wait until you switch it on.",
        }

    def settings(self) -> list[dict]:
        items = []
        if self._has_power_off:
            try:
                with self._lock:
                    items.append(self._power_off_setting(self._power_off_minutes()))
            except (PrinterError, OSError) as exc:
                items.append({"id": "auto_power_off", "label": "Auto power-off", "readonly": True,
                              "value": f"unavailable – {exc}"})
        return items + self.local_items()

    def change_setting(self, key: str, value) -> dict:
        if key != "auto_power_off" or not self._has_power_off:
            return super().change_setting(key, value)
        try:
            minutes = int(value)
        except (TypeError, ValueError):
            raise ValueError("auto power-off must be a number of minutes") from None
        if minutes not in POWER_OFF_CHOICES:
            raise ValueError(f"auto power-off must be one of {POWER_OFF_CHOICES} minutes")
        with self._lock:
            self._setting_io(SETTING_PREFIX + AUTO_POWER_OFF + b"\x00" + bytes([minutes // 10]))
            confirmed = self._power_off_minutes()  # read back: trust the printer, not the ack
        if confirmed != minutes:
            raise PrinterError(f"The printer reports {confirmed} minutes after setting {minutes}")
        return self._power_off_setting(confirmed)

    def _in_use_elsewhere(self) -> bool:
        """CUPS' USB backend detaches the kernel printer driver while it prints, so the device
        node disappears although the printer is still plugged in."""
        path = device_path(self.device)
        return bool(path) and not os.path.exists(path) and brother_on_usb()

    def _read_status(self) -> PrinterStatus:
        if not self.detects_media:
            return PrinterStatus(online=True, ready=True, message="Network printer (status not available)")
        if self._in_use_elsewhere():
            return PrinterStatus(online=True, ready=False, busy=True, message=IN_USE)
        with _Transport(self.device) as t:
            return self._to_status(self._query(t))

    # -- printing ---------------------------------------------------------------------
    def build_instructions(self, rasters: list[Image.Image], media: Media, cut: bool) -> bytes:
        from brother_ql.conversion import convert
        from brother_ql.raster import BrotherQLRaster

        cut_every = 1
        if cut and self.cut_mode == "end" and len(rasters) > 1:
            cut_every = min(len(rasters), 255)  # one cut after the last label (+ cut at end)

        class Raster(BrotherQLRaster):
            def add_cut_every(self, n=1):
                super().add_cut_every(cut_every)

        qlr = Raster(self.model_id)
        qlr.exception_on_warning = True
        return convert(
            qlr,
            rasters,
            label=media.id,
            cut=cut,
            rotate=0,
            dither=False,
            compress=self.model.compression,
            threshold=50,
        ) or qlr.data

    in_use_wait = 30.0

    def _print(self, rasters: list[Image.Image], media: Media, cut: bool) -> PrintResult:
        data = self.build_instructions(rasters, media, cut)
        # another program (CUPS) is printing: wait for it instead of failing
        deadline = time.monotonic() + self.in_use_wait
        while self._in_use_elsewhere():
            if time.monotonic() > deadline:
                raise PrinterError(f"{IN_USE} – try again in a moment")
            time.sleep(0.5)
        with _Transport(self.device) as t:
            if not self.detects_media:
                t.write(data)
                return PrintResult(True, f"Sent {len(rasters)} label(s) to {self.name}")

            st = self._to_status(self._query(t))
            if st.errors:
                raise PrinterError(st.message)
            if st.media_id and st.media_id != media.id:
                loaded = self.get_media(st.media_id).name if st.media_id else "unknown"
                raise PrinterError(f"Loaded labels are {loaded}, but the job is for {media.name}")

            t.write(data)
            return self._wait_for_completion(t, len(rasters))

    def _wait_for_completion(self, t: _Transport, pages: int) -> PrintResult:
        printed = 0
        buf = b""
        end = time.time() + 10 + 5 * pages
        while time.time() < end:
            buf += t.read(0.5)
            while len(buf) >= RESPONSE_SIZE:
                chunk, buf = buf[:RESPONSE_SIZE], buf[RESPONSE_SIZE:]
                st = _parse(chunk)
                if not st:
                    continue
                if st["errors"]:
                    return PrintResult(False, "; ".join(st["errors"]), {"printed": printed})
                if st["status_type"] == "Printing completed":
                    printed += 1
                if printed >= pages:
                    return PrintResult(True, f"Printed {printed} label(s)", {"printed": printed})
        return PrintResult(False, f"Timed out waiting for the printer ({printed}/{pages} printed)", {"printed": printed})

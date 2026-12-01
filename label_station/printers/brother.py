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

        qlr = BrotherQLRaster(self.model_id)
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

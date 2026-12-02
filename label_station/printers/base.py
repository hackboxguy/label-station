"""Printer driver interface.

To add a printer family (e.g. Phomemo M110 over USB/Bluetooth), subclass :class:`Printer`,
implement ``media_list``, ``_read_status`` and ``_print``, and register the class in
``label_station.printers.DRIVERS``.
"""
from __future__ import annotations

import os
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any

from PIL import Image

from ..media import Media


class PrinterError(Exception):
    pass


def device_path(device: str) -> str | None:
    """'file:///dev/usb/lp0' or '/dev/usb/lp0' -> '/dev/usb/lp0'; None for other URIs."""
    if device.startswith("file://"):
        return device[7:]
    if device.startswith("/"):
        return device
    return None


def open_device(path: str, flags: int = os.O_RDWR) -> int:
    """Open a printer device file, turning common failures into friendly messages."""
    try:
        return os.open(path, flags)
    except FileNotFoundError:
        raise PrinterError(f"Printer not found at {path} – is it switched on and plugged in?") from None
    except PermissionError:
        raise PrinterError(f"No permission to use {path} – add the user to the 'lp' group") from None


@dataclass
class PrinterStatus:
    online: bool
    ready: bool
    media_id: str | None = None  # media detected in the printer, if the printer reports it
    errors: list[str] = field(default_factory=list)
    message: str = ""
    busy: bool = False
    battery: int | None = None  # percent, for battery-powered printers
    checked_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PrintResult:
    ok: bool
    message: str
    details: dict[str, Any] = field(default_factory=dict)


class Printer(ABC):
    driver = ""
    #: whether the printer can tell us which media is loaded
    detects_media = False
    status_max_age = 5.0

    def __init__(self, id: str, name: str, options: dict[str, Any] | None = None, default_media: str | None = None):
        self.id = id
        self.name = name
        self.options = dict(options or {})
        self.default_media = default_media
        self._lock = threading.Lock()
        self._status: PrinterStatus | None = None
        self._printing = False

    # -- to implement -----------------------------------------------------------------
    @abstractmethod
    def media_list(self) -> list[Media]: ...

    @abstractmethod
    def _read_status(self) -> PrinterStatus: ...

    @abstractmethod
    def _print(self, rasters: list[Image.Image], media: Media, cut: bool) -> PrintResult:
        """Send ready-made rasters (width == media.across_dots, black/white 'L' images)."""

    # -- public API -------------------------------------------------------------------
    def get_media(self, media_id: str) -> Media:
        for m in self.media_list():
            if m.id == media_id:
                return m
        raise ValueError(f"printer '{self.id}' does not support media '{media_id}'")

    def status(self, max_age: float | None = None) -> PrinterStatus:
        max_age = self.status_max_age if max_age is None else max_age
        cached = self._status
        if cached and time.time() - cached.checked_at < max_age:
            return cached
        # while a job prints, don't queue status reads behind it; otherwise wait for a
        # concurrent status read to finish and use its result
        if self._printing or not self._lock.acquire(timeout=6):
            busy = PrinterStatus(**{**(cached.to_dict() if cached else {"online": True, "ready": False}), "busy": True})
            busy.message = "Printing…" if self._printing else "Busy…"
            return busy
        if self._status is not None and self._status is not cached:  # refreshed while we waited
            self._lock.release()
            return self._status
        try:
            self._status = self._safe_read_status()
        finally:
            self._lock.release()
        return self._status

    def _safe_read_status(self) -> PrinterStatus:
        try:
            return self._read_status()
        except Exception as exc:  # device unplugged, permission denied, ...
            return PrinterStatus(online=False, ready=False, message=str(exc) or exc.__class__.__name__)

    def print(self, rasters: list[Image.Image], media: Media, cut: bool = True) -> PrintResult:
        with self._lock:
            self._printing = True
            try:
                result = self._print(rasters, media, cut)
            except PrinterError as exc:
                result = PrintResult(False, str(exc))
            except OSError as exc:
                result = PrintResult(False, f"Cannot reach printer: {exc}")
            finally:
                self._printing = False
            self._status = None  # force a fresh status read
            return result

    def resolve_media(self, media_id: str | None = None) -> Media:
        if media_id:
            return self.get_media(media_id)
        if self.detects_media:
            st = self.status()
            if st.media_id:
                try:
                    return self.get_media(st.media_id)
                except ValueError:
                    pass
        if self.default_media:
            return self.get_media(self.default_media)
        return self.media_list()[0]

    # -- settings ---------------------------------------------------------------------
    # Two kinds: settings stored in the printer itself (drivers override settings() /
    # change_setting()), and "local" settings label-station applies to every job (LOCAL_SETTINGS:
    # key -> {label, attr, options: [(value, label)], help}), saved via the service's save_local.
    LOCAL_SETTINGS: dict[str, dict] = {}
    save_local = None  # callable(printer_id, key, value), set by the service

    @property
    def has_settings(self) -> bool:
        return bool(self.LOCAL_SETTINGS)

    def apply_local(self, key: str, value: Any) -> bool:
        spec = self.LOCAL_SETTINGS.get(key)
        if spec is None or value not in [v for v, _ in spec["options"]]:
            return False
        setattr(self, spec["attr"], value)
        return True

    def local_items(self) -> list[dict]:
        return [
            {
                "id": key, "label": spec["label"], "value": getattr(self, spec["attr"]),
                "options": [{"value": v, "label": lbl} for v, lbl in spec["options"]],
                "help": spec.get("help", ""), "local": True,
            }
            for key, spec in self.LOCAL_SETTINGS.items()
        ]

    def change_local(self, key: str, value: Any) -> dict:
        spec = self.LOCAL_SETTINGS[key]
        kind = type(spec["options"][0][0])
        try:
            value = kind(value)
        except (TypeError, ValueError):
            raise ValueError(f"invalid value for {spec['label']}") from None
        if not self.apply_local(key, value):
            raise ValueError(f"{spec['label']} must be one of {[v for v, _ in spec['options']]}")
        if self.save_local:
            self.save_local(self.id, key, value)
        return next(i for i in self.local_items() if i["id"] == key)

    def settings(self) -> list[dict]:
        """[{id, label, value, options|readonly, help}] – printer-stored items first, then local ones."""
        return self.local_items()

    def change_setting(self, key: str, value: Any) -> dict:
        if key in self.LOCAL_SETTINGS:
            return self.change_local(key, value)
        raise ValueError(f"printer '{self.id}' has no setting '{key}'")

    def info(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "driver": self.driver,
            "model": self.options.get("model") or self.options.get("emulate"),
            "device": self.options.get("device") or self.options.get("directory"),
            "detects_media": self.detects_media,
            "has_settings": self.has_settings,
            "default_media": self.default_media,
            "media": [m.to_dict() for m in self.media_list()],
        }

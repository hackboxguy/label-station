"""Printer drivers. Register new printer families in DRIVERS."""
from __future__ import annotations

from typing import Any

from .base import Printer, PrinterError, PrinterStatus, PrintResult
from .brother import BrotherQLPrinter
from .phomemo import PhomemoPrinter
from .virtual import VirtualPrinter

DRIVERS: dict[str, type[Printer]] = {
    "brother_ql": BrotherQLPrinter,
    "phomemo": PhomemoPrinter,  # M110 / M110S / M120 over USB (Q31 / Bluetooth: planned)
    "virtual": VirtualPrinter,
}


def create_printer(id: str, name: str, driver: str, options: dict[str, Any], default_media: str | None) -> Printer:
    try:
        cls = DRIVERS[driver]
    except KeyError:
        raise ValueError(f"unknown printer driver '{driver}' (available: {', '.join(DRIVERS)})") from None
    return cls(id, name, options, default_media)


__all__ = ["Printer", "PrinterError", "PrinterStatus", "PrintResult", "DRIVERS", "create_printer"]

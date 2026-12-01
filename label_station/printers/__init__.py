"""Printer drivers. Register new printer families in DRIVERS."""
from __future__ import annotations

from typing import Any

from .base import Printer, PrinterError, PrinterStatus, PrintResult
from .brother import BrotherQLPrinter
from .virtual import VirtualPrinter

DRIVERS: dict[str, type[Printer]] = {
    "brother_ql": BrotherQLPrinter,
    "virtual": VirtualPrinter,
    # "phomemo": PhomemoPrinter,  # planned: M110 (USB/BLE), Q31 (BLE)
}


def create_printer(id: str, name: str, driver: str, options: dict[str, Any], default_media: str | None) -> Printer:
    try:
        cls = DRIVERS[driver]
    except KeyError:
        raise ValueError(f"unknown printer driver '{driver}' (available: {', '.join(DRIVERS)})") from None
    return cls(id, name, options, default_media)


__all__ = ["Printer", "PrinterError", "PrinterStatus", "PrintResult", "DRIVERS", "create_printer"]

"""Virtual printer: saves each label as a PNG. Useful for testing without hardware."""
from __future__ import annotations

import time
from pathlib import Path

from PIL import Image

from ..media import Media
from .base import Printer, PrinterStatus, PrintResult


class VirtualPrinter(Printer):
    driver = "virtual"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.directory = Path(self.options.get("directory", "data/prints"))
        emulate = self.options.get("emulate", "QL-700")
        from .brother import BrotherQLPrinter

        self._media = BrotherQLPrinter(
            "_emulated", emulate, {"model": emulate, "device": "tcp://emulated"}
        ).media_list()

    def media_list(self) -> list[Media]:
        return self._media

    def _read_status(self) -> PrinterStatus:
        return PrinterStatus(online=True, ready=True, message=f"Saves PNGs to {self.directory}")

    def _print(self, rasters: list[Image.Image], media: Media, cut: bool) -> PrintResult:
        self.directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        paths = []
        for i, img in enumerate(rasters, 1):
            path = self.directory / f"{stamp}-{media.id}-{i}.png"
            img.save(path)
            paths.append(str(path))
        return PrintResult(True, f"Saved {len(paths)} label(s)", {"files": paths})

"""Glue between templates, media, printers and history."""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any

from PIL import Image

from .config import Config
from .history import History
from .images import ImageStore, set_store
from .media import Canvas, Media, make_canvas
from .printers import Printer, PrintResult, create_printer
from .render import binarize
from .templates import LabelTemplate, get_template


@dataclass
class RenderedLabel:
    template: LabelTemplate
    data: dict[str, Any]
    printer: Printer
    media: Media
    canvas: Canvas
    design: Image.Image  # readable orientation, black/white

    @property
    def size_mm(self) -> tuple[float, float]:
        w, h = self.design.size
        return round(self.canvas.to_mm(w), 1), round(self.canvas.to_mm(h), 1)

    def raster(self) -> Image.Image:
        """Image as sent to the printer: width runs across the print head."""
        img = self.design.rotate(90, expand=True) if self.canvas.rotated else self.design
        if img.width != self.media.across_dots:  # pad/crop defensively
            fixed = Image.new("L", (self.media.across_dots, img.height), 255)
            fixed.paste(img, ((self.media.across_dots - img.width) // 2, 0))
            img = fixed
        if self.media.continuous and img.height < self.media.min_length_dots:
            fixed = Image.new("L", (img.width, self.media.min_length_dots), 255)
            fixed.paste(img, (0, (self.media.min_length_dots - img.height) // 2))
            img = fixed
        return img

    def png(self) -> bytes:
        buf = io.BytesIO()
        self.design.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


class LabelService:
    def __init__(self, config: Config):
        self.config = config
        self.printers: dict[str, Printer] = {
            p.id: create_printer(p.id, p.name, p.driver, p.options, p.default_media) for p in config.printers
        }
        self.history = History(config.data_dir / "history.db")
        self.images = ImageStore(config.data_dir / "images")
        set_store(self.images)

    def printer(self, printer_id: str | None) -> Printer:
        pid = printer_id or self.config.default_printer
        try:
            return self.printers[pid]
        except KeyError:
            raise ValueError(f"unknown printer '{pid}'") from None

    def render(
        self,
        template_id: str,
        data: dict[str, Any] | None,
        printer_id: str | None = None,
        media_id: str | None = None,
        orientation: str = "auto",
        length_mm: float | None = None,
    ) -> RenderedLabel:
        template = get_template(template_id)
        cleaned = template.clean(data)
        printer = self.printer(printer_id)
        media = printer.resolve_media(media_id)
        canvas = make_canvas(
            media, orientation, length_mm, template.preferred_aspect(cleaned),
            forced_orientation=template.orientation if media.continuous else None,
        )
        design = binarize(template.render(cleaned, canvas))
        return RenderedLabel(template, cleaned, printer, media, canvas, design)

    def print(
        self,
        template_id: str,
        data: dict[str, Any] | None,
        printer_id: str | None = None,
        media_id: str | None = None,
        orientation: str = "auto",
        length_mm: float | None = None,
        copies: int = 1,
        cut: bool = True,
    ) -> tuple[RenderedLabel, PrintResult, int]:
        label = self.render(template_id, data, printer_id, media_id, orientation, length_mm)
        result = label.printer.print([label.raster()] * copies, label.media, cut=cut)
        job_id = self.history.add(
            template=label.template.id,
            title=label.template.summary(label.data),
            data=data or {},
            printer=label.printer.id,
            media=label.media.id,
            orientation=orientation,
            length_mm=length_mm,
            copies=copies,
            ok=int(result.ok),
            message=result.message,
        )
        return label, result, job_id

    def print_batch(
        self,
        template_id: str,
        rows: list[dict[str, Any]],
        printer_id: str | None = None,
        media_id: str | None = None,
        orientation: str = "auto",
        length_mm: float | None = None,
        copies: int = 1,
        cut: bool = True,
    ) -> tuple[list[RenderedLabel], PrintResult, int]:
        """Print one label per row as a single printer job. All rows are validated first."""
        from .batch import MAX_ROWS

        if not rows:
            raise ValueError("nothing to print")
        if len(rows) * copies > MAX_ROWS:
            raise ValueError(f"too many labels (max {MAX_ROWS})")
        labels = []
        for i, data in enumerate(rows, 1):
            try:
                labels.append(self.render(template_id, data, printer_id, media_id, orientation, length_mm))
            except ValueError as exc:
                raise ValueError(f"row {i}: {exc}") from None
            media_id = media_id or labels[0].media.id  # resolve the loaded roll once
        first = labels[0]
        rasters = [lbl.raster() for lbl in labels for _ in range(copies)]
        result = first.printer.print(rasters, first.media, cut=cut)
        summaries = [first.template.summary(lbl.data) for lbl in labels]
        title = f"{len(labels)} × {first.template.name}: {summaries[0]}"
        if len(summaries) > 1:
            title += f" … {summaries[-1]}"
        job_id = self.history.add(
            template=first.template.id,
            title=title,
            data={"rows": rows},
            printer=first.printer.id,
            media=first.media.id,
            orientation=orientation,
            length_mm=length_mm,
            copies=copies,
            ok=int(result.ok),
            message=result.message,
            kind="batch",
        )
        return labels, result, job_id

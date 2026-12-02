"""Glue between templates, media, printers and history."""
from __future__ import annotations

import io
import json
import re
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
        self._settings_file = config.data_dir / "printer-settings.json"
        self._load_printer_settings()
        self.images = ImageStore(config.data_dir / "images")
        set_store(self.images)
        from .jobqueue import JobQueue

        self.queue = JobQueue(self)

    # -- label-station's own per-printer settings (darkness, cut mode, …) -------------------
    def _load_printer_settings(self) -> None:
        try:
            saved = json.loads(self._settings_file.read_text())
        except (OSError, ValueError):
            saved = {}
        for pid, printer in self.printers.items():
            printer.save_local = self._save_printer_setting
            for key, value in (saved.get(pid) or {}).items():
                printer.apply_local(key, value)  # ignores values that are no longer valid

    def _save_printer_setting(self, printer_id: str, key: str, value: Any) -> None:
        try:
            saved = json.loads(self._settings_file.read_text())
        except (OSError, ValueError):
            saved = {}
        saved.setdefault(printer_id, {})[key] = value
        tmp = self._settings_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(saved, indent=2))
        tmp.replace(self._settings_file)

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

    # -- printing (with a queue for printers that are off / need attention) ----------------
    def availability(self, printer: Printer, fresh: bool = False) -> tuple[bool, str]:
        """(can print now, why not). A printer that is busy printing counts as available:
        the printer lock makes the next job wait for it."""
        st = printer.status(max_age=0 if fresh else None)
        if st.busy or (st.online and st.ready):
            return True, ""
        why = re.sub(r" · battery \d+%$", "", st.message or "")  # the battery level isn't a reason
        return False, why or ("switched off or unplugged" if not st.online else "not ready")

    def _queue(self, target: Printer, why: str, job: dict) -> tuple[PrintResult, int]:
        why = why or "earlier jobs are waiting"
        job_id = self.history.add(**job, ok=0, state="queued", message=f"Waiting: {why}")
        self.queue.wake()
        return PrintResult(True, f"Waiting for {target.name} ({why}) – it prints when the printer is ready",
                           {"queued": True, "reason": why}), job_id

    def _submit(self, printer: Printer, rasters: list[Image.Image], media: Media, cut: bool, job: dict) -> tuple[PrintResult, int]:
        """Print now, or queue the job if the printer can't print (or others are waiting)."""
        ready, why = self.availability(printer)
        if not ready or self.history.queued(printer.id):
            return self._queue(printer, why, job)
        result = printer.print(rasters, media, cut=cut)
        if not result.ok:
            ready, why = self.availability(printer, fresh=True)
            if not ready:  # switched off / lid opened just now: keep the job
                return self._queue(printer, why, job)
        job_id = self.history.add(**job, ok=int(result.ok), state="printed" if result.ok else "failed", message=result.message)
        return result, job_id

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
        job = dict(
            template=label.template.id, title=label.template.summary(label.data), data=data or {},
            printer=label.printer.id, media=label.media.id, orientation=orientation,
            length_mm=length_mm, copies=copies,
        )
        result, job_id = self._submit(label.printer, [label.raster()] * copies, label.media, cut, job)
        return label, result, job_id

    def _render_batch(self, template_id, rows, printer_id, media_id, orientation, length_mm, copies) -> list[RenderedLabel]:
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
        return labels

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
        labels = self._render_batch(template_id, rows, printer_id, media_id, orientation, length_mm, copies)
        first = labels[0]
        summaries = [first.template.summary(lbl.data) for lbl in labels]
        title = f"{len(labels)} × {first.template.name}: {summaries[0]}"
        if len(summaries) > 1:
            title += f" … {summaries[-1]}"
        job = dict(
            template=first.template.id, title=title, data={"rows": rows}, printer=first.printer.id,
            media=first.media.id, orientation=orientation, length_mm=length_mm, copies=copies, kind="batch",
        )
        rasters = [lbl.raster() for lbl in labels for _ in range(copies)]
        result, job_id = self._submit(first.printer, rasters, first.media, cut, job)
        return labels, result, job_id

    def print_stored(self, job: dict) -> PrintResult:
        """Print a stored (queued) job again from its saved template, data and layout."""
        printer = self.printer(job["printer"])
        if job.get("kind") == "batch":
            labels = self._render_batch(job["template"], job["data"]["rows"], job["printer"], job["media"],
                                        job["orientation"], job["length_mm"], job["copies"])
        else:
            labels = [self.render(job["template"], job["data"], job["printer"], job["media"], job["orientation"], job["length_mm"])]
        rasters = [lbl.raster() for lbl in labels for _ in range(job["copies"])]
        return printer.print(rasters, labels[0].media)

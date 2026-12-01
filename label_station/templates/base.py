"""Base classes for label templates.

A template declares its form ``fields`` (used to build the web form and validate API input)
and draws one label design onto a :class:`~label_station.media.Canvas`.
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Union

from PIL import Image

from ..media import Canvas
from ..render import WHITE, Line, draw_lines, fit_lines, margin_for, pack_lines

FIELD_TYPES = ("text", "textarea", "number", "date", "select", "checkbox", "mac", "image")


@dataclass
class Field:
    name: str
    label: str
    type: str = "text"
    default: Any = ""
    required: bool = False
    placeholder: str = ""
    help: str = ""
    options: list[tuple[str, str]] | None = None  # (value, label) for "select"
    scan: bool = False  # offer barcode scanning into this field in the UI

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.options is not None:
            d["options"] = [{"value": v, "label": lbl} for v, lbl in self.options]
        if self.default == "today":
            d["default"] = _dt.date.today().isoformat()
        return d


class LabelTemplate:
    id: str = ""
    name: str = ""
    description: str = ""
    icon: str = "🏷️"
    category: str = "General"
    fields: list[Field] = []
    aspect: float = 2.2  # preferred width / height when the length is up to us
    orientation: str | None = None  # force "banner" or "across" on continuous rolls

    # -- input handling ---------------------------------------------------------------
    def clean(self, data: dict[str, Any] | None) -> dict[str, Any]:
        data = dict(data or {})
        out: dict[str, Any] = {}
        for f in self.fields:
            raw = data.get(f.name, None)
            if raw is None or (isinstance(raw, str) and raw.strip() == "" and f.type != "checkbox"):
                raw = _dt.date.today().isoformat() if f.default == "today" else f.default
            out[f.name] = self._convert(f, raw)
            if f.required and out[f.name] in ("", None):
                raise ValueError(f"'{f.label}' is required")
        return out

    def _convert(self, f: Field, raw: Any) -> Any:
        if f.type == "checkbox":
            if isinstance(raw, str):
                return raw.strip().lower() in ("1", "true", "yes", "on")
            return bool(raw)
        if f.type == "number":
            if raw in ("", None):
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"'{f.label}' must be a number") from None
        if f.type == "date":
            if raw in ("", None):
                return ""
            try:
                return _dt.date.fromisoformat(str(raw).strip()).isoformat()
            except ValueError:
                raise ValueError(f"'{f.label}' must be a date (YYYY-MM-DD)") from None
        if f.type == "select":
            value = str(raw)
            allowed = [v for v, _ in (f.options or [])]
            if allowed and value not in allowed:
                raise ValueError(f"'{f.label}' must be one of {allowed}")
            return value
        if f.type == "mac":
            return normalize_mac(str(raw))
        if f.type == "image":  # id of an uploaded image (see label_station.images)
            value = str(raw).strip()
            if value and not re.fullmatch(r"[0-9a-f]{16}", value):
                raise ValueError(f"'{f.label}' is not a valid image id")
            return value
        value = str(raw)
        return value.strip() if f.type == "text" else value.strip("\n")

    def summary(self, data: dict[str, Any]) -> str:
        """Short human description for the print history."""
        for f in self.fields:
            v = data.get(f.name)
            if isinstance(v, str) and v.strip():
                return v.strip().splitlines()[0][:80]
        return self.name

    # -- drawing ----------------------------------------------------------------------
    def preferred_aspect(self, data: dict[str, Any]) -> float:
        """Width / height to use when the label length is free (continuous rolls)."""
        return self.aspect

    def render(self, data: dict[str, Any], canvas: Canvas) -> Image.Image:
        raise NotImplementedError

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "icon": self.icon,
            "category": self.category,
            "orientation": self.orientation,
            "fields": [f.to_dict() for f in self.fields],
        }


_MAC_HEX = re.compile(r"[^0-9a-fA-F]")


def normalize_mac(value: str, sep: str = ":") -> str:
    """'aabb.ccdd.eeff' / 'AA-BB-CC-DD-EE-FF' -> 'AA:BB:CC:DD:EE:FF'. Leaves other text untouched."""
    value = value.strip()
    digits = _MAC_HEX.sub("", value)
    if len(digits) == 12 and len(value) <= 17:
        return sep.join(digits[i : i + 2] for i in range(0, 12, 2)).upper()
    return value


CodeArg = Union[Image.Image, Callable[[int], Image.Image], None]


def code_and_text(
    canvas: Canvas,
    lines: list[Line],
    code: CodeArg = None,
    align: str = "left",
) -> Image.Image:
    """Common layout: an optional square code (QR) on the left, auto-fitted text on the right.

    ``code`` is either a ready image (made for ``code_size(canvas)`` pixels) or a function
    ``size -> image``. With a function, small fixed-size labels can switch to a stacked layout
    (code + first lines on top, remaining lines across the full width below) when that keeps
    the text larger.
    """
    make_code = code if callable(code) else None
    if make_code is not None:
        code = make_code(code_size(canvas))
    side = _side_by_side(canvas, lines, code, align)
    if make_code is None or not canvas.width or len([ln for ln in lines if ln.text]) < 3:
        return side[0]
    stacked = _stacked(canvas, lines, make_code, align)
    return stacked[0] if stacked and stacked[1] > side[1] * 1.15 else side[0]


def _min_height(fitted) -> int:
    return min((f.height for f in fitted), default=0)


def _side_by_side(canvas: Canvas, lines: list[Line], code: Image.Image | None, align: str) -> tuple[Image.Image, int]:
    H = canvas.height
    m = margin_for(H, canvas.width)
    inner_h = H - 2 * m
    lines = pack_lines(lines, inner_h, canvas.dpi)
    has_text = any(ln.text for ln in lines)
    code_w = code.width if code is not None else 0
    gap = m if (code is not None and has_text) else 0

    if canvas.width:
        W = canvas.width
        text_w = max(0, W - 2 * m - code_w - gap)
        fitted = fit_lines(lines, inner_h, text_w)
        content_w = W - 2 * m
    else:
        max_text = max(0, canvas.max_width - 2 * m - code_w - gap)
        fitted = fit_lines(lines, inner_h, max_text)
        text_w = max((f.width for f in fitted), default=0)
        content_w = code_w + gap + text_w
        W = max(content_w + 2 * m, canvas.min_width)

    img = Image.new("L", (W, H), WHITE)
    x0 = m if canvas.width else (W - content_w) // 2
    if code is not None:
        img.paste(code, (x0, (H - code.height) // 2))
    tx = x0 + code_w + gap
    tw = (W - m - tx) if canvas.width else text_w
    draw_lines(img, fitted, tx, m, tw, inner_h, align=align)
    return img, _min_height(fitted)


def _stacked(canvas: Canvas, lines: list[Line], make_code: Callable[[int], Image.Image], align: str):
    """Code + first two lines on top, the other lines full width underneath."""
    W, H = canvas.width, canvas.height
    m = margin_for(H, W)
    inner_w, inner_h = W - 2 * m, H - 2 * m
    lines = [ln for ln in lines if ln.text]
    top, bottom = lines[:2], lines[2:]
    gap = max(2, m // 2)
    best = None
    for share in (0.62, 0.55, 0.48):
        code = make_code(min(int(inner_h * share), int(inner_w * 0.5)))
        top_h = code.height
        bottom_h = inner_h - top_h - gap
        if bottom_h <= 0:
            continue
        top_fit = fit_lines(top, top_h, inner_w - code.width - m)
        bottom_fit = fit_lines(pack_lines(bottom, bottom_h, canvas.dpi), bottom_h, inner_w)
        score = _min_height(top_fit + bottom_fit)
        if best is None or score > best[0]:
            best = (score, code, top_fit, bottom_fit, top_h, bottom_h)
    if best is None:
        return None
    score, code, top_fit, bottom_fit, top_h, bottom_h = best
    img = Image.new("L", (W, H), WHITE)
    img.paste(code, (m, m))
    draw_lines(img, top_fit, m + code.width + m, m, inner_w - code.width - m, top_h, align=align)
    draw_lines(img, bottom_fit, m, m + top_h + gap, inner_w, bottom_h, align=align)
    return img, score


def code_size(canvas: Canvas, max_share: float = 0.45) -> int:
    """Pixel size for a square code: full inner height, but at most ``max_share`` of a fixed width."""
    m = margin_for(canvas.height, canvas.width)
    size = canvas.height - 2 * m
    if canvas.width:
        size = min(size, int((canvas.width - 2 * m) * max_share))
    return max(10, size)

"""Drawing helpers shared by label templates: fonts, auto-fitting text, QR codes, barcodes."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFont

WHITE = 255
BLACK = 0

FONT_CANDIDATES = {
    "bold": ["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "NotoSans-Bold.ttf", "FreeSansBold.ttf"],
    "regular": ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf", "FreeSans.ttf"],
    "mono": ["DejaVuSansMono-Bold.ttf", "LiberationMono-Bold.ttf", "NotoSansMono-Bold.ttf", "FreeMonoBold.ttf"],
    "condensed": ["DejaVuSansCondensed-Bold.ttf", "LiberationSansNarrow-Bold.ttf", "DejaVuSans-Bold.ttf"],
}
FONT_STYLES = tuple(FONT_CANDIDATES)


def _font_dirs() -> list[Path]:
    dirs = [Path(__file__).parent / "fonts"]
    extra = os.environ.get("LABEL_STATION_FONT_DIR")
    if extra:
        dirs.insert(0, Path(extra))
    dirs += [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts"]
    return [d for d in dirs if d.is_dir()]


@lru_cache(maxsize=1)
def _font_index() -> dict[str, str]:
    index: dict[str, str] = {}
    for d in _font_dirs():
        for root, _, files in os.walk(d):
            for f in files:
                index.setdefault(f, os.path.join(root, f))
    return index


@lru_cache(maxsize=None)
def font_path(style: str) -> str | None:
    index = _font_index()
    for name in FONT_CANDIDATES.get(style, FONT_CANDIDATES["regular"]):
        if name in index:
            return index[name]
    return None


@lru_cache(maxsize=1024)
def get_font(style: str, size: int) -> ImageFont.FreeTypeFont:
    path = font_path(style)
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def line_height(font: ImageFont.FreeTypeFont) -> int:
    ascent, descent = font.getmetrics()
    return ascent + descent


@lru_cache(maxsize=1024)
def font_size_for_height(style: str, px: int) -> int:
    """Largest font size whose line height (ascent + descent) fits in ``px``."""
    size = max(6, int(px / 1.1) + 2)
    while size > 6 and line_height(get_font(style, size)) > px:
        size -= 1
    return size


@dataclass
class Line:
    text: str
    style: str = "regular"
    weight: float = 1.0  # relative share of the available height


@dataclass
class FittedLine:
    text: str
    font: ImageFont.FreeTypeFont
    width: int
    height: int


MIN_LINE_MM = 2.4  # smallest line height (ascent + descent) still comfortably readable


def pack_lines(lines: list[Line], box_h: int, dpi: int = 300, sep: str = "  ·  ") -> list[Line]:
    """Merge lines into fewer rows when the label is too short to show each on its own row.

    The first line (usually the title) keeps its own row when there is room for two or more rows;
    the rest are joined left to right, keeping their order.
    """
    lines = [ln for ln in lines if ln.text]
    min_px = MIN_LINE_MM * dpi / 25.4
    rows = max(1, int(box_h / (min_px * 1.18)))
    if len(lines) <= rows:
        return lines

    def join(group: list[Line]) -> Line:
        return Line(sep.join(g.text for g in group), group[0].style, max(g.weight for g in group))

    if rows == 1:
        return [join(lines)]
    head, rest = lines[0], lines[1:]
    k = rows - 1
    size, extra = divmod(len(rest), k)
    out, i = [head], 0
    for r in range(k):
        n = size + (1 if r < extra else 0)
        if n:
            out.append(join(rest[i : i + n]))
        i += n
    return out


def fit_lines(lines: list[Line], box_h: int, box_w: int | None = None, gap_ratio: float = 0.18) -> list[FittedLine]:
    """Size each line to its share of ``box_h``; shrink any line wider than ``box_w``."""
    lines = [ln for ln in lines if ln.text]
    if not lines:
        return []
    total = sum(ln.weight for ln in lines)
    fitted = []
    for ln in lines:
        slot = box_h * ln.weight / total
        size = font_size_for_height(ln.style, max(6, int(slot / (1 + gap_ratio))))
        font = get_font(ln.style, size)
        width = int(font.getlength(ln.text))
        while box_w and width > box_w and size > 6:
            size = max(6, min(size - 1, int(size * box_w / width)))
            font = get_font(ln.style, size)
            width = int(font.getlength(ln.text))
        fitted.append(FittedLine(ln.text, font, width, line_height(font)))
    return fitted


def draw_lines(img: Image.Image, fitted: list[FittedLine], x: int, y: int, w: int, h: int, align: str = "left") -> None:
    """Draw fitted lines in the box, vertically centred with even spacing."""
    if not fitted:
        return
    draw = ImageDraw.Draw(img)
    text_h = sum(f.height for f in fitted)
    free = max(0, h - text_h)
    n = len(fitted)
    avg = text_h / n
    gap = min(free / (n - 1), avg * 0.35) if n > 1 else 0
    cy = y + (h - text_h - gap * (n - 1)) / 2
    for f in fitted:
        if align == "center":
            cx = x + (w - f.width) / 2
        elif align == "right":
            cx = x + w - f.width
        else:
            cx = x
        draw.text((round(cx), round(cy)), f.text, font=f.font, fill=BLACK, anchor="la")
        cy += f.height + gap


def qr_image(data: str, size_px: int, ec: str = "M") -> Image.Image:
    """A crisp QR code (whole-pixel modules, no quiet zone) no larger than ``size_px``."""
    levels = {
        "L": qrcode.constants.ERROR_CORRECT_L,
        "M": qrcode.constants.ERROR_CORRECT_M,
        "Q": qrcode.constants.ERROR_CORRECT_Q,
        "H": qrcode.constants.ERROR_CORRECT_H,
    }
    qr = qrcode.QRCode(error_correction=levels[ec], box_size=1, border=0)
    qr.add_data(data)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    module = max(1, size_px // n)
    img = Image.new("L", (n * module, n * module), WHITE)
    draw = ImageDraw.Draw(img)
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                draw.rectangle([c * module, r * module, (c + 1) * module - 1, (r + 1) * module - 1], fill=BLACK)
    return img


def code128_modules(data: str) -> str:
    from barcode import Code128

    return Code128(data).build()[0]


def code128_image(data: str, height_px: int, module_px: int = 3) -> Image.Image:
    """Code 128 barcode with crisp whole-pixel bars and a quiet zone of 10 modules each side."""
    pattern = "0" * 10 + code128_modules(data) + "0" * 10
    module_px = max(1, module_px)
    img = Image.new("L", (len(pattern) * module_px, max(1, height_px)), WHITE)
    draw = ImageDraw.Draw(img)
    x = 0
    for bit in pattern:
        if bit == "1":
            draw.rectangle([x, 0, x + module_px - 1, height_px - 1], fill=BLACK)
        x += module_px
    return img


def code128_module_px(data: str, max_width: int | None, preferred: int = 3) -> int:
    if not max_width:
        return preferred
    count = len(code128_modules(data)) + 20
    return max(1, min(preferred, max_width // count))


def binarize(img: Image.Image, threshold: int = 128) -> Image.Image:
    """Black/white image as the thermal printer will print it."""
    gray = img.convert("L")
    return gray.point(lambda v: BLACK if v < threshold else WHITE, mode="L")


def margin_for(height: int, width: int | None = None) -> int:
    short = min(height, width) if width else height
    return max(6, round(short * 0.07))


# -- pictures (logos, icons, photos) -----------------------------------------------------
def trim_white(img: Image.Image, level: int = 245) -> Image.Image:
    """Crop the white border around a picture so the content fills the label."""
    mask = img.point(lambda v: 255 if v < level else 0)
    box = mask.getbbox()
    return img.crop(box) if box else img


def looks_like_photo(img: Image.Image) -> bool:
    """Many mid-grey pixels -> photo (dither); mostly black/white -> logo (threshold)."""
    small = img.copy()
    small.thumbnail((256, 256))
    hist = small.histogram()
    total = sum(hist) or 1
    return sum(hist[40:216]) / total > 0.3


def picture_bw(img: Image.Image, max_w: int, max_h: int, mode: str = "logo", darkness: int = 50) -> Image.Image:
    """Scale ``img`` (greyscale) to fit max_w x max_h and turn it into pure black/white.

    mode "logo": hard threshold (crisp edges; ``darkness`` % = how dark a grey still prints white)
    mode "photo": Floyd-Steinberg dithering after auto-contrast.
    """
    from PIL import ImageOps

    scale = min(max_w / img.width, max_h / img.height)
    size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    resized = img.resize(size, Image.Resampling.LANCZOS)
    if mode == "photo":
        bits = ImageOps.autocontrast(resized, cutoff=1).convert("1", dither=Image.Dither.FLOYDSTEINBERG)
        return bits.convert("L")
    threshold = round(255 * max(1, min(99, darkness)) / 100)
    return resized.point(lambda v: BLACK if v < threshold else WHITE)

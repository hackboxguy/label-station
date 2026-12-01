"""Uploaded images (logos, icons, photos) for image labels.

Uploads are validated and normalised once: flattened onto white (transparent logos), converted to
greyscale, limited to MAX_SIDE pixels and stored as PNG under a content hash, so the same file
always gets the same id and print history entries can refer to it.
"""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000  # refuse decompression bombs before decoding
MAX_SIDE = 2000
ID_RE = re.compile(r"^[0-9a-f]{16}$")


class ImageError(ValueError):
    pass


class ImageStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)

    def path(self, image_id: str) -> Path:
        if not ID_RE.match(image_id or ""):
            raise ImageError("invalid image id")
        return self.directory / f"{image_id}.png"

    def save(self, data: bytes) -> dict:
        if not data:
            raise ImageError("empty upload")
        if len(data) > MAX_UPLOAD_BYTES:
            raise ImageError(f"image too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB)")
        try:
            img = Image.open(io.BytesIO(data))
            if img.width * img.height > MAX_PIXELS:
                raise ImageError("image has too many pixels")
            img = ImageOps.exif_transpose(img)  # phone photos: honour the orientation tag
            img.load()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError):
            raise ImageError("not a supported image (PNG, JPEG, GIF, BMP or WebP; SVG is converted in the browser)") from None
        img = flatten(img)
        img.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        png = buf.getvalue()
        image_id = hashlib.sha256(png).hexdigest()[:16]
        target = self.path(image_id)
        if not target.exists():
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(png)
            tmp.replace(target)
        return {"id": image_id, "width": img.width, "height": img.height}

    def open(self, image_id: str) -> Image.Image:
        path = self.path(image_id)
        if not path.exists():
            raise ImageError(f"image {image_id} not found")
        with Image.open(path) as img:
            return img.convert("L")


def flatten(img: Image.Image) -> Image.Image:
    """Greyscale image with any transparency composited onto white."""
    if img.mode == "P":
        img = img.convert("RGBA")
    if img.mode in ("RGBA", "LA") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(white, rgba)
    return img.convert("L")


# The app sets this at start-up; image templates read pictures from it.
_store: ImageStore | None = None


def set_store(store: ImageStore) -> None:
    global _store
    _store = store


def get_store() -> ImageStore:
    if _store is None:
        raise ImageError("image store not configured")
    return _store

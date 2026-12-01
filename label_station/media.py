"""Label media (rolls / die-cut sheets) and the drawing canvas derived from them.

Conventions
-----------
* ``across_dots`` is the printable width *across* the paper feed (the print head width used).
* ``along_dots`` is the printable length *along* the feed; ``None`` for continuous rolls.
* Templates always draw a "design" image that reads naturally (width >= height in most cases).
  ``Canvas.rotated`` tells the print pipeline whether that design must be turned 90 degrees
  so that its height runs across the print head.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

MM_PER_INCH = 25.4

# Text runs along the tape (like a P-touch labeller); good for narrow tape and cable flags.
BANNER = "banner"
# Text runs across the tape width; good for wide (50mm+) tape.
ACROSS = "across"
ORIENTATIONS = ("auto", BANNER, ACROSS)

# Upper bound for automatically sized continuous labels.
MAX_AUTO_LENGTH_MM = 250


@dataclass(frozen=True)
class Media:
    id: str
    name: str
    kind: str  # "continuous" | "die-cut" | "round"
    width_mm: float
    length_mm: float | None
    across_dots: int
    along_dots: int | None
    dpi: int = 300
    min_length_dots: int = 0
    max_length_dots: int = 0

    @property
    def continuous(self) -> bool:
        return self.kind == "continuous"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["continuous"] = self.continuous
        return d


@dataclass(frozen=True)
class Canvas:
    """The area a template draws on (design orientation, in printer dots)."""

    width: int | None  # None: the template chooses the length (continuous roll)
    height: int
    dpi: int
    rotated: bool  # design must be rotated 90 degrees to become the printer raster
    min_width: int = 0
    max_width: int = 0

    def mm(self, value: float) -> int:
        return round(value * self.dpi / MM_PER_INCH)

    def to_mm(self, dots: int) -> float:
        return dots * MM_PER_INCH / self.dpi

    @property
    def auto_width(self) -> bool:
        return self.width is None


def resolve_orientation(media: Media, orientation: str = "auto", forced: str | None = None) -> str:
    if forced:
        return forced
    if orientation in (BANNER, ACROSS):
        return orientation
    return ACROSS if media.width_mm >= 50 else BANNER


def make_canvas(
    media: Media,
    orientation: str = "auto",
    length_mm: float | None = None,
    aspect: float = 2.2,
    forced_orientation: str | None = None,
) -> Canvas:
    """Build the drawing canvas for a template on the given media.

    ``aspect`` (width / height) is the template's preferred shape, used when the label length
    is not otherwise fixed and the text runs across the tape.
    """
    if orientation not in ORIENTATIONS:
        raise ValueError(f"orientation must be one of {ORIENTATIONS}")
    dpi = media.dpi
    to_dots = lambda mm: round(mm * dpi / MM_PER_INCH)  # noqa: E731

    if not media.continuous:
        a, b = media.across_dots, media.along_dots or media.across_dots
        if a <= b:  # e.g. 29x90: draw 90 wide x 29 high, then rotate
            return Canvas(width=b, height=a, dpi=dpi, rotated=True)
        return Canvas(width=a, height=b, dpi=dpi, rotated=False)

    min_len = media.min_length_dots
    max_len = media.max_length_dots or to_dots(1000)
    if length_mm is not None and length_mm > 0:
        length = max(min_len, min(max_len, to_dots(length_mm)))
    else:
        length = None

    if resolve_orientation(media, orientation, forced_orientation) == BANNER:
        return Canvas(
            width=length,
            height=media.across_dots,
            dpi=dpi,
            rotated=True,
            min_width=min_len,
            max_width=min(max_len, to_dots(MAX_AUTO_LENGTH_MM)),
        )
    height = length if length else max(min_len, round(media.across_dots / aspect))
    return Canvas(width=media.across_dots, height=height, dpi=dpi, rotated=False)

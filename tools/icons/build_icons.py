"""Build the icon library served by the web app from a Tabler Icons release (MIT licence).

    curl -sL -o icons.tgz https://registry.npmjs.org/@tabler/icons/-/icons-<version>.tgz
    tar -xzf icons.tgz                       # -> package/
    python -I tools/icons/build_icons.py package label_station/static/icons

Selects the categories that make sense on labels plus a hand-picked set of brands and extra
icons, sanitises every SVG (only basic shapes and presentation attributes survive) and writes
``index.json`` with names, categories and search tags.
"""
from __future__ import annotations

import json
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

CATEGORIES = {
    "Devices": "Devices", "Computers": "Computers", "Electrical": "Electrical",
    "Communication": "Communication", "Database": "Servers & data", "Buildings": "Buildings",
    "Food": "Food", "Laundry": "Laundry", "Health": "Health", "Vehicles": "Vehicles",
    "Symbols": "Symbols",
}
BRANDS = """android apple amd amazon aws azure chrome debian discord docker dropbox firefox git github
gitlab google google-drive google-home linux mysql mongodb netflix nextcloud nodejs office onedrive
open-source openvpn printables python redhat signal slack speedtest spotify steam teams telegram tesla
thingiverse ubuntu vlc whatsapp windows xbox youtube zoom cloudflare""".split()
EXTRAS = """home alert-triangle alert-octagon alert-circle flame snowflake box package packages tool tools
hammer key lock lock-open trash recycle droplet sun moon battery battery-charging plug plug-connected
router wifi bluetooth usb server server-2 cpu printer glass-full umbrella hand-stop biohazard
radioactive skull bolt temperature temperature-snow fridge microwave tag tags barcode qrcode gift heart
star bookmark map-pin calendar clock alarm school book books folder file archive flag leaf plant
plant-2 paw baby-carriage first-aid-kit pill medicine-syrup vaccine bandage virus mask scissors paint
brush ruler pencil needle-thread wash shirt shoe camera video microphone headphones bell phone mail
device-gamepad-2 arrow-up arrow-down arrow-left arrow-right arrow-big-up check x plus minus
info-circle help-circle question-mark exclamation-mark ban power player-play""".split()

SVG_NS = "http://www.w3.org/2000/svg"
TAGS = {"svg", "path", "circle", "rect", "line", "polyline", "polygon", "ellipse", "g"}
ATTRS = {
    "xmlns", "width", "height", "viewBox", "fill", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "d", "cx", "cy", "r", "rx", "ry", "x", "y", "x1", "y1", "x2", "y2", "points",
    "transform", "fill-rule", "clip-rule",
}


def sanitize(svg_text: str) -> str | None:
    """Minified SVG with only whitelisted elements/attributes; None if anything else is found."""
    ET.register_namespace("", SVG_NS)
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError:
        return None
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag not in TAGS:
            return None
        for attr in list(el.attrib):
            name = attr.split("}")[-1]
            value = el.attrib[attr]
            if name == "class":
                del el.attrib[attr]
            elif name not in ATTRS or "url(" in value or "javascript" in value.lower():
                return None
            elif value == "currentColor":
                el.attrib[attr] = "#000"
        el.text = el.text.strip() if el.text and el.text.strip() else None
        el.tail = None
    return ET.tostring(root, encoding="unicode", short_empty_elements=True)


def main(src: Path, out: Path) -> None:
    meta = json.loads((src / "icons.json").read_text())
    selected: dict[str, str] = {}
    for name, info in meta.items():
        cat = info.get("category")
        if cat in CATEGORIES:
            selected[name] = CATEGORIES[cat]
    for brand in BRANDS:
        if f"brand-{brand}" in meta:
            selected[f"brand-{brand}"] = "Brands"
    for name in EXTRAS:
        if name in meta:
            selected.setdefault(name, "General")

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    index, skipped = [], []
    for name in sorted(selected):
        path = src / "icons" / "outline" / f"{name}.svg"
        clean = sanitize(path.read_text()) if path.exists() else None
        if clean is None:
            skipped.append(name)
            continue
        (out / f"{name}.svg").write_text(clean)
        tags = [t for t in meta[name].get("tags", []) if isinstance(t, str)][:8]
        index.append({"n": name, "c": selected[name], "t": tags})
    (out / "index.json").write_text(json.dumps(index, separators=(",", ":")))
    shutil.copy(src / "LICENSE", out / "LICENSE-tabler-icons.txt")
    version = json.loads((src / "package.json").read_text()).get("version")
    (out / "SOURCE.txt").write_text(
        f"Icons from Tabler Icons {version} (https://tabler.io/icons), MIT licence (see LICENSE-tabler-icons.txt).\n"
        "Generated by tools/icons/build_icons.py - do not edit by hand.\n"
    )
    print(f"{len(index)} icons written to {out}, {len(skipped)} skipped: {' '.join(skipped[:20])}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

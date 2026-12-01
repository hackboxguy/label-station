"""Built-in label templates."""
from __future__ import annotations

import datetime as _dt
import math

from PIL import Image, ImageDraw

from ..media import BANNER, Canvas
from ..render import (
    BLACK,
    WHITE,
    Line,
    code128_image,
    code128_module_px,
    draw_lines,
    fit_lines,
    margin_for,
    looks_like_photo,
    pack_lines,
    picture_bw,
    qr_image,
    trim_white,
)
from .base import Field, LabelTemplate, code_and_text, code_size


def _date_text(iso: str) -> str:
    if not iso:
        return ""
    return _dt.date.fromisoformat(iso).strftime("%d %b %Y")


# --------------------------------------------------------------------------------------
class DeviceLabel(LabelTemplate):
    id = "device"
    name = "Device / IT"
    description = "Hostname, MAC, serial number and IP with an optional QR code."
    icon = "🖥️"
    category = "Devices"
    aspect = 2.4
    fields = [
        Field("hostname", "Hostname / name", placeholder="nas-01"),
        Field("model", "Model", placeholder="Raspberry Pi 4"),
        Field("mac", "MAC address", type="mac", placeholder="AA:BB:CC:DD:EE:FF", scan=True),
        Field("serial", "Serial number", placeholder="SN123456", scan=True),
        Field("ip", "IP address", placeholder="192.168.1.10"),
        Field(
            "qr",
            "QR code",
            type="select",
            default="mac",
            options=[
                ("none", "No QR code"),
                ("mac", "MAC address"),
                ("serial", "Serial number"),
                ("hostname", "Hostname"),
                ("all", "All details"),
                ("url", "Custom URL / text"),
            ],
        ),
        Field("url", "QR URL / text", placeholder="http://nas-01.local", help="Used when QR code = Custom URL"),
    ]

    def summary(self, data):
        return data.get("hostname") or data.get("serial") or data.get("mac") or self.name

    def qr_content(self, d) -> str:
        choice = d["qr"]
        if choice == "none":
            return ""
        if choice == "url":
            return d["url"]
        if choice == "all":
            parts = [
                ("Host", d["hostname"]),
                ("Model", d["model"]),
                ("MAC", d["mac"]),
                ("S/N", d["serial"]),
                ("IP", d["ip"]),
            ]
            return "\n".join(f"{k}: {v}" for k, v in parts if v)
        return d.get(choice, "")

    def render(self, d, canvas):
        lines = [
            Line(d["hostname"], "bold", 1.5),
            Line(d["model"], "regular", 0.9),
            Line(f"MAC {d['mac']}" if d["mac"] else "", "mono", 1.0),
            Line(f"S/N {d['serial']}" if d["serial"] else "", "mono", 1.0),
            Line(f"IP {d['ip']}" if d["ip"] else "", "mono", 1.0),
        ]
        content = self.qr_content(d)
        code = (lambda size: qr_image(content, size)) if content else None
        return code_and_text(canvas, lines, code)


# --------------------------------------------------------------------------------------
class SerialLabel(LabelTemplate):
    id = "serial"
    name = "Serial / barcode"
    description = "Scannable Code 128 barcode (or QR) with the number printed below."
    icon = "🔢"
    category = "Devices"
    aspect = 2.6
    fields = [
        Field("serial", "Serial / asset number", required=True, placeholder="SN123456", scan=True),
        Field("product", "Product / title", placeholder="Zebra TC52 handheld"),
        Field("code", "Code type", type="select", default="code128", options=[("code128", "Barcode (Code 128)"), ("qr", "QR code")]),
    ]

    def summary(self, data):
        return data["serial"]

    def render(self, d, canvas):
        if d["code"] == "qr":
            lines = [Line(d["product"], "regular", 0.9), Line(d["serial"], "mono", 1.2)]
            return code_and_text(canvas, lines, qr_image(d["serial"], code_size(canvas)))

        H = canvas.height
        m = margin_for(H, canvas.width)
        inner_h = H - 2 * m
        # short labels (e.g. 12mm tape): skip the product line, keep the number readable
        has_product = bool(d["product"]) and inner_h >= canvas.mm(12)
        # vertical budget: product 20% | barcode | serial text 22%
        prod_h = int(inner_h * 0.2) if has_product else 0
        text_h = max(int(inner_h * 0.22), min(int(inner_h * 0.32), canvas.mm(2.4)))
        gap = max(2, int(inner_h * 0.04))
        bar_h = inner_h - prod_h - text_h - gap * (2 if has_product else 1)

        max_w = (canvas.width or canvas.max_width) - 2 * m
        module = code128_module_px(d["serial"], max_w, preferred=max(2, canvas.dpi // 100))
        bars = code128_image(d["serial"], bar_h, module)
        text_lines = fit_lines([Line(d["serial"], "mono")], text_h, max_w)
        prod_lines = fit_lines([Line(d["product"], "regular")], prod_h, max_w) if has_product else []

        content_w = max([bars.width] + [f.width for f in text_lines + prod_lines])
        W = canvas.width or max(content_w + 2 * m, canvas.min_width)
        img = Image.new("L", (W, H), WHITE)
        y = m
        if has_product:
            draw_lines(img, prod_lines, m, y, W - 2 * m, prod_h, align="center")
            y += prod_h + gap
        img.paste(bars, ((W - bars.width) // 2, y))
        y += bar_h + gap
        draw_lines(img, text_lines, m, y, W - 2 * m, text_h, align="center")
        return img


# --------------------------------------------------------------------------------------
class CableFlag(LabelTemplate):
    id = "cable"
    name = "Cable flag"
    description = "Wraps around a cable; the text is printed twice so the flag reads from both sides."
    icon = "🔌"
    category = "Cables"
    orientation = BANNER
    fields = [
        Field("text", "Label", required=True, placeholder="NAS → switch p4"),
        Field("text2", "Second line", placeholder="CAT6 · 2m"),
        Field("diameter", "Cable diameter (mm)", type="number", default=6, help="Sets the blank wrap-around section"),
    ]

    def render(self, d, canvas):
        H = canvas.height
        m = margin_for(H)
        diameter = max(1.0, d["diameter"] or 6)
        wrap = canvas.mm(math.pi * diameter + 4)
        lines = pack_lines([Line(d["text"], "bold", 1.4), Line(d["text2"], "regular", 1.0)], H - 2 * m, canvas.dpi)
        if canvas.width:
            flag_w = max(10, (canvas.width - wrap) // 2)
            fitted = fit_lines(lines, H - 2 * m, flag_w - 2 * m)
        else:
            fitted = fit_lines(lines, H - 2 * m, canvas.max_width // 3)
            flag_w = max(f.width for f in fitted) + 2 * m
        W = canvas.width or max(2 * flag_w + wrap, canvas.min_width)
        flag_w = (W - wrap) // 2
        img = Image.new("L", (W, H), WHITE)
        draw = ImageDraw.Draw(img)
        for x0 in (0, flag_w + wrap):
            draw_lines(img, fitted, x0 + m, m, flag_w - 2 * m, H - 2 * m, align="center")
        # fold guides: short ticks at both ends of the wrap section
        tick = max(3, H // 10)
        for x in (flag_w, flag_w + wrap):
            draw.line([(x, 0), (x, tick)], fill=BLACK, width=2)
            draw.line([(x, H - tick), (x, H)], fill=BLACK, width=2)
        return img


# --------------------------------------------------------------------------------------
class AdapterLabel(LabelTemplate):
    id = "adapter"
    name = "Power adapter"
    description = "Which device a power supply belongs to, with its voltage and current."
    icon = "🔋"
    category = "Cables"
    aspect = 2.6
    fields = [
        Field("device", "Belongs to", required=True, placeholder="Router"),
        Field("voltage", "Voltage", placeholder="12V"),
        Field("current", "Current", placeholder="2A"),
        Field(
            "polarity",
            "Polarity",
            type="select",
            default="",
            options=[("", "—"), ("center +", "Centre positive"), ("center −", "Centre negative")],
        ),
        Field("note", "Note", placeholder="Barrel 5.5×2.1mm"),
    ]

    def render(self, d, canvas):
        spec = "  ".join(p for p in (d["voltage"], d["current"], d["polarity"]) if p)
        lines = [Line(d["device"], "bold", 1.5), Line(spec, "mono", 1.0), Line(d["note"], "regular", 0.8)]
        return code_and_text(canvas, lines)


# --------------------------------------------------------------------------------------
class StorageLabel(LabelTemplate):
    id = "storage"
    name = "Storage box"
    description = "Box or drawer label: title, contents and location, with an optional QR code."
    icon = "📦"
    category = "Home"
    aspect = 2.0
    fields = [
        Field("title", "Title", required=True, placeholder="Christmas lights"),
        Field("contents", "Contents", type="textarea", placeholder="One item per line"),
        Field("location", "Location", placeholder="Garage shelf B"),
        Field("qr", "QR code URL / text", placeholder="https://homebox.local/item/42"),
    ]

    def render(self, d, canvas):
        contents = [c.strip() for c in d["contents"].splitlines() if c.strip()][:6]
        lines = [Line(d["title"], "bold", 1.8)]
        lines += [Line(c, "regular", 0.8) for c in contents]
        if d["location"]:
            lines.append(Line(f"@ {d['location']}", "regular", 0.8))
        code = (lambda size: qr_image(d["qr"], size)) if d["qr"] else None
        return code_and_text(canvas, lines, code)


# --------------------------------------------------------------------------------------
class FoodLabel(LabelTemplate):
    id = "food"
    name = "Food / freezer"
    description = "Contents with the date it was made and a use-by date."
    icon = "🥫"
    category = "Home"
    aspect = 2.2
    fields = [
        Field("item", "Contents", required=True, placeholder="Tomato soup"),
        Field("made", "Made / frozen on", type="date", default="today"),
        Field("days", "Keeps for (days)", type="number", default=90, help="Used when no use-by date is set"),
        Field("use_by", "Use by", type="date"),
        Field("note", "Note", placeholder="2 portions"),
    ]

    def clean(self, data):
        d = super().clean(data)
        if not d["use_by"] and d["made"] and d["days"]:
            made = _dt.date.fromisoformat(d["made"])
            d["use_by"] = (made + _dt.timedelta(days=int(d["days"]))).isoformat()
        return d

    def summary(self, data):
        return data["item"]

    def render(self, d, canvas):
        lines = [
            Line(d["item"], "bold", 1.6),
            Line(f"Made {_date_text(d['made'])}" if d["made"] else "", "regular", 0.9),
            Line(f"Use by {_date_text(d['use_by'])}" if d["use_by"] else "", "bold", 1.0),
            Line(d["note"], "regular", 0.8),
        ]
        return code_and_text(canvas, lines)


# --------------------------------------------------------------------------------------
def _wifi_escape(value: str) -> str:
    for ch in ("\\", ";", ",", ":", '"'):
        value = value.replace(ch, "\\" + ch)
    return value


class WifiLabel(LabelTemplate):
    id = "wifi"
    name = "Wi-Fi QR"
    description = "Scan to join the network: QR code with the network name and password."
    icon = "📶"
    category = "Home"
    aspect = 2.2
    fields = [
        Field("ssid", "Network name (SSID)", required=True),
        Field("password", "Password"),
        Field("security", "Security", type="select", default="WPA", options=[("WPA", "WPA/WPA2/WPA3"), ("WEP", "WEP"), ("nopass", "Open (no password)")]),
        Field("hidden", "Hidden network", type="checkbox", default=False),
        Field("show_password", "Print the password as text", type="checkbox", default=True),
        Field("title", "Title", default="Wi-Fi"),
    ]

    def summary(self, data):
        return f"Wi-Fi {data['ssid']}"

    def payload(self, d) -> str:
        sec = d["security"]
        s = f"WIFI:T:{sec};S:{_wifi_escape(d['ssid'])};"
        if sec != "nopass" and d["password"]:
            s += f"P:{_wifi_escape(d['password'])};"
        if d["hidden"]:
            s += "H:true;"
        return s + ";"

    def render(self, d, canvas):
        lines = [
            Line(d["title"], "bold", 1.3),
            Line(d["ssid"], "bold", 1.0),
            Line(d["password"] if d["show_password"] and d["security"] != "nopass" else "", "mono", 1.0),
        ]
        return code_and_text(canvas, lines, lambda size: qr_image(self.payload(d), size))


# --------------------------------------------------------------------------------------
class TextLabel(LabelTemplate):
    id = "text"
    name = "Free text"
    description = "Any text, one or more lines, with an optional QR code."
    icon = "✏️"
    category = "General"
    aspect = 2.5
    fields = [
        Field("text", "Text", type="textarea", required=True, placeholder="Line 1\nLine 2"),
        Field("style", "Font", type="select", default="bold", options=[("bold", "Bold"), ("regular", "Regular"), ("mono", "Monospace"), ("condensed", "Condensed")]),
        Field("align", "Alignment", type="select", default="center", options=[("center", "Centre"), ("left", "Left")]),
        Field("big_first", "First line larger", type="checkbox", default=True),
        Field("qr", "QR code URL / text"),
    ]

    def render(self, d, canvas):
        rows = [r for r in d["text"].splitlines() if r.strip()] or [" "]
        lines = [
            Line(r, d["style"], 1.4 if (i == 0 and d["big_first"] and len(rows) > 1) else 1.0)
            for i, r in enumerate(rows)
        ]
        code = (lambda size: qr_image(d["qr"], size)) if d["qr"] else None
        return code_and_text(canvas, lines, code, align=d["align"])


# --------------------------------------------------------------------------------------
class ImageLabel(LabelTemplate):
    id = "image"
    name = "Image / logo"
    description = "A logo, icon or picture, with an optional caption."
    icon = "🖼️"
    category = "General"
    aspect = 1.5
    fields = [
        Field("image", "Image", type="image", required=True, help="PNG, JPEG, GIF, WebP or SVG. Logos and icons print best."),
        Field("caption", "Caption", placeholder="Optional text"),
        Field("caption_position", "Caption position", type="select", default="right", options=[("right", "Right of the image"), ("below", "Below the image")]),
        Field("mode", "Black & white", type="select", default="auto", options=[("auto", "Automatic"), ("logo", "Logo / icon (sharp edges)"), ("photo", "Photo (dots for grey)")]),
        Field("darkness", "Darkness (%)", type="number", default=50, help="Logo mode: higher turns more grey into black"),
        Field("invert", "Invert (white on black)", type="checkbox", default=False),
        Field("rotate", "Rotate", type="select", default="0", options=[("0", "0°"), ("90", "90° left"), ("180", "180°"), ("270", "90° right")]),
    ]

    def summary(self, data):
        return data.get("caption") or "Image"

    def _source(self, d) -> Image.Image:
        from PIL import ImageOps

        from ..images import get_store

        img = get_store().open(d["image"])
        if d["rotate"] != "0":
            img = img.rotate(int(d["rotate"]), expand=True, fillcolor=255)
        if d["invert"]:
            img = ImageOps.invert(img)
        return trim_white(img)

    def preferred_aspect(self, d) -> float:
        try:
            img = self._source(d)
        except Exception:  # unknown image: the form shows the error on render
            return self.aspect
        ratio = img.width / max(1, img.height)
        if d["caption"].strip():
            ratio = ratio + 1.6 if d["caption_position"] == "right" else ratio * 0.72
        return max(0.4, min(8.0, ratio))

    def render(self, d, canvas):
        src = self._source(d)
        mode = d["mode"] if d["mode"] != "auto" else ("photo" if looks_like_photo(src) else "logo")
        darkness = int(d["darkness"] if d["darkness"] is not None else 50)
        caption = d["caption"].strip()
        H = canvas.height
        m = margin_for(H, canvas.width)
        inner_h = H - 2 * m
        inner_w = (canvas.width or canvas.max_width) - 2 * m

        if caption and d["caption_position"] == "below":
            gap = max(2, m // 2)
            pic_h = int(inner_h * 0.72)
            text_h = inner_h - pic_h - gap
            pic = picture_bw(src, inner_w, pic_h, mode, darkness)
            fitted = fit_lines([Line(caption, "bold")], text_h, inner_w)
            content_w = max([pic.width] + [f.width for f in fitted])
            W = canvas.width or max(content_w + 2 * m, canvas.min_width)
            img = Image.new("L", (W, H), WHITE)
            img.paste(pic, ((W - pic.width) // 2, m + (pic_h - pic.height) // 2))
            draw_lines(img, fitted, m, m + pic_h + gap, W - 2 * m, text_h, align="center")
            return img

        if caption:  # picture on the left, caption on the right
            pic = picture_bw(src, int(inner_w * 0.6), inner_h, mode, darkness)
            return code_and_text(canvas, [Line(caption, "bold")], pic)

        pic = picture_bw(src, inner_w, inner_h, mode, darkness)
        W = canvas.width or max(pic.width + 2 * m, canvas.min_width)
        img = Image.new("L", (W, H), WHITE)
        img.paste(pic, ((W - pic.width) // 2, (H - pic.height) // 2))
        return img


BUILTIN_TEMPLATES: list[type[LabelTemplate]] = [
    DeviceLabel,
    SerialLabel,
    CableFlag,
    AdapterLabel,
    StorageLabel,
    FoodLabel,
    WifiLabel,
    TextLabel,
    ImageLabel,
]

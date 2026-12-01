# label-station

Self-hosted label printing station: web app + API for Brother QL, Phomemo and other label printers
(device, cable, pantry, inventory labels).

Plug a label printer into a Raspberry Pi (or any Linux box), open `http://<pi>:8013` on your phone
or desktop, pick a label type, type, print.

## Features

- **Label templates** with live preview:
  Device / IT (hostname, MAC, serial, IP + QR) · Serial / barcode (Code 128 or QR) · Cable flag ·
  Power adapter · Storage box (+ QR) · Food / freezer (made + use-by dates) · Wi-Fi QR · Free text
- **Adapts to the loaded roll** – Brother QL printers report their media; layouts re-flow for
  62 mm, 29 mm, 12 mm continuous rolls and die-cut labels (62×29, 29×90, …)
- **Printer status** in the UI (ready / offline / no labels / cover open)
- **History** with one-tap reprint, edit, search and favourites
- **Prefill links** – e.g. `http://pi:8013/?t=device&hostname=nas-01&mac=aa:bb:cc:dd:ee:ff`
- **REST API + CLI** for scripts, Home Assistant, phone shortcuts
- **Pluggable printer drivers** – Brother QL today; Phomemo (M110 / Q31) planned
- Phone-first responsive UI, light/dark mode, no build step, no cloud

## Quick start (development)

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp config.example.yaml config.yaml        # edit printer/device if needed
.venv/bin/label-station serve             # http://localhost:8013
```

The user running the server needs write access to the printer device (`/dev/usb/lp0`):
`sudo usermod -aG lp $USER` (log out and back in).

> Brother QL-700: make sure the **Editor Lite** LED is off (hold the button until it goes out),
> otherwise the printer shows up as a USB drive instead of a printer.

## CLI

```sh
label-station status                                   # printer state and loaded roll
label-station templates                                # templates and their fields (* = required)
label-station print device hostname=nas-01 mac=dca632010203 serial=SN123
label-station print serial serial=TC52-21345B0123 product="Zebra TC52" --copies 3
label-station print text "text=FRAGILE\nhandle with care"
label-station preview wifi ssid=HomeGuest password=secret -o wifi.png   # render only
```

## API

| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/templates` | templates and their form fields |
| GET  | `/api/printers` | printers, supported media, status |
| GET  | `/api/printers/{id}/status?fresh=true` | live status |
| POST | `/api/preview` | PNG preview (`X-Label-Width-Mm` / `X-Label-Height-Mm` headers) |
| POST | `/api/print` | print |
| GET  | `/api/history?q=&favorites=true` | print history |
| POST | `/api/history/{id}/reprint` | print again |
| POST | `/api/history/{id}/favorite` | `{"favorite": true}` |

Print request body:

```json
{
  "template": "device",
  "data": {"hostname": "nas-01", "mac": "dc:a6:32:01:02:03"},
  "printer": "ql700",        // optional, default printer
  "media": "29",             // optional, default: the loaded roll
  "orientation": "auto",     // auto | banner (along the tape) | across
  "length_mm": null,         // optional fixed length on continuous rolls
  "copies": 1
}
```

```sh
curl -X POST http://pi:8013/api/print -H 'Content-Type: application/json' \
     -d '{"template":"text","data":{"text":"Hello"}}'
```

## Adding a label template

Subclass `LabelTemplate` (see `label_station/templates/builtin.py`), declare `fields`, implement
`render(data, canvas)` returning a PIL image of `canvas.height` pixels (and `canvas.width` when it
is fixed), then `register()` it. The `code_and_text()` helper covers the common "QR + text" layout.

## Adding a printer driver

Subclass `Printer` (`label_station/printers/base.py`): implement `media_list()`, `_read_status()`
and `_print(rasters, media, cut)`, and add it to `DRIVERS` in `label_station/printers/__init__.py`.
Templates are printer independent – they draw on a canvas sized from the driver's media list.

## Roadmap

See [docs/PLAN.md](docs/PLAN.md).

## License

GPL-3.0-only. Uses [brother_ql_next](https://github.com/LunarEclipse363/brother_ql_next) (GPL-3.0).

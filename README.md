# label-station

Self-hosted label printing station: web app + API for Brother QL, Phomemo and other label printers
(device, cable, pantry, inventory labels).

Plug a label printer into a Raspberry Pi (or any Linux box), open `http://labelpi.local` on your
phone or desktop, pick a label type, type, print.

## Screenshots

**Create** – pick a label type, fill in the form, see the label exactly as it will print. The
layout adapts to the loaded roll (here a Brother QL-700 with 62 mm tape, detected automatically).

![Create tab: device label with QR code](docs/screenshots/create.png)

**Image / logo** – upload a logo or icon (PNG, JPEG, SVG…); it is trimmed, scaled to the label and
turned into crisp black and white, with an optional caption.

![Image label: SVG icon with a caption](docs/screenshots/image.png)

**Icon library** – about 1,270 ready-made icons (devices, electrical, food, laundry, health,
buildings, brands…), searchable by name and keyword; pick one instead of uploading a file.

![Icon library](docs/screenshots/icons.png)

| **Batch** – a list or CSV, one label per row; map CSV columns to the label's fields | **On a phone** |
|---|---|
| ![Batch tab: network devices as barcode labels](docs/screenshots/batch.png) | <img src="docs/screenshots/create-phone.png" alt="Create tab on a phone" width="260"> |

**Network** – find devices on your LAN (name, IP, MAC, manufacturer), label one or several at once.

![Network tab](docs/screenshots/network.png)

**Printers** – every printer and its state: ready, needs attention (lid open, no labels),
offline, battery level, loaded labels.

![Printers tab](docs/screenshots/printers.png)

**History** – reprint, edit or star earlier labels.

![History tab](docs/screenshots/history.png)

<sub>Screenshots come from a demo instance with made-up data (`tools/screenshots/`).</sub>

## Features

- **Label templates** with live preview:
  Device / IT (hostname, MAC, serial, IP + QR) · Serial / barcode (Code 128 or QR) · Cable flag ·
  Power adapter · Storage box (+ QR) · Food / freezer (made + use-by dates) · Wi-Fi QR · Free text ·
  Image / logo (upload PNG/JPEG/GIF/WebP/SVG, or pick from the built-in icon library of ~1,270
  icons; logo mode = sharp threshold, photo mode = dithering)
- **Adapts to the loaded roll** – Brother QL printers report their media; layouts re-flow for
  62 mm, 29 mm, 12 mm continuous rolls and die-cut labels (62×29, 29×90, …)
- **Label size**: fit to content, *shortest* (12.7 mm on a QL-700 62 mm roll), or a custom length
- **Network scan**: lists devices on your LAN with name, IP, MAC and manufacturer
  (router DHCP names + mDNS, offline MAC vendor database); tap *Label*, or tick several and print
  them all at once or *Open in Batch* to review and edit them first
- **Batch printing**: paste a list or CSV (header row matched to field names), load a CSV file, or
  generate a numbered sequence (`ASSET-0001 … ASSET-0100`); a column mapping picks which CSV
  column fills each field (e.g. a barcode of the `mac` column); every row is validated before printing
- **Scanner mode**: with a USB/Bluetooth barcode scanner, scanning a code into a field prints at once
- **Print queue**: if a printer is switched off or needs attention (lid open, no labels), the job
  waits and prints as soon as the printer is ready – in order, cancellable, expires after 24 h
- **Printer settings** on the Printers tab:
  - Brother QL-700: auto power-off (never / 10–60 min, stored in the printer, read back to
    confirm); cutting after every label or once at the end of a job
  - Phomemo M110S: auto power-off (stored in the printer, read back), print darkness and speed;
    firmware and serial number shown for the M110S and Q31
- **Printers tab**: every configured printer at a glance – ready / offline / needs attention
  (lid open, no labels), battery level, loaded or configured labels, connection; click the
  status in the header to open it
- **History** with one-tap reprint, edit, search and favourites
- **Prefill links** – e.g. `http://pi:8013/?t=device&hostname=nas-01&mac=aa:bb:cc:dd:ee:ff`;
  tabs are bookmarkable (`#batch`, `#network`, `#history`)
- **REST API + CLI** for scripts, Home Assistant, phone shortcuts
- **Printer drivers** – Brother QL (300 dpi, status + roll detection) and Phomemo M110 / M110S / M120
  (203 dpi, USB); several printers can be configured side by side
- **Login with the Pi's own account** (same password as SSH, checked by PAM) and **HTTPS**
  (self-signed certificate made by the installer; plain http:// redirects)
- Phone-first responsive UI, light/dark mode, no build step, no cloud

## Raspberry Pi install

Tested target: Raspberry Pi 4 with **Raspberry Pi OS Lite (64-bit)**; any Debian-based system works.

1. Flash Raspberry Pi OS Lite (64-bit) with Raspberry Pi Imager; enable SSH and Wi-Fi/Ethernet there.
2. Connect the label printer by USB and switch it on (QL-700: Editor Lite LED **off**).
   Supported: Brother QL series, Phomemo M110 / M110S / M120. The installer detects which one is
   connected and writes a matching config.
3. On the Pi:

```sh
sudo apt install -y git
git clone https://github.com/hackboxguy/label-station.git
cd label-station
sudo ./deploy/install.sh --hostname labelpi
```

Then open **https://labelpi.local** on your phone or computer and log in with your Pi account
(e.g. `pi` and its SSH password). The certificate is self-signed: the browser warns once – accept
it (or import `/etc/label-station/tls/cert.pem` on your devices to make the warning go away).

What the installer sets up:

| | |
|---|---|
| App | `/opt/label-station` (Python venv), runs as system user `labelstation` (group `lp`) |
| Service | `label-station.service` (systemd, starts on boot; HTTPS on 443, port 80 redirects) |
| Login | `/etc/pam.d/label-station` + `label-station-auth.socket`: a root-owned helper checks Pi passwords; the web service itself can't read `/etc/shadow` |
| HTTPS | self-signed certificate in `/etc/label-station/tls/` (`--new-cert` renews it) |
| Config | `/etc/label-station/config.yaml` (kept on upgrades) |
| Data | `/var/lib/label-station` (history database) |
| USB | udev rule `/etc/udev/rules.d/60-label-station.rules`: group `lp` and stable names `/dev/usb/brother-ql`, `/dev/usb/phomemo` |
| mDNS | hostname `labelpi.local`, web app advertised as `_http._tcp` |
| CUPS | Brother QL only: shared queue `QL_700` with the `printer-driver-ptouch` driver (`--no-cups` to skip) |

Options: `--hostname NAME`, `--port N` (default 80), `--model MODEL`, `--no-cups`, `--no-login`
(no login, no HTTPS), `--new-cert`,
`--reconfigure` (regenerate the config for the printers connected now; the old one is backed up).
**Upgrade:** `cd label-station && git pull && sudo ./deploy/install.sh`.

### Printing from other computers (CUPS)

`deploy/setup-cups.sh` (run by the installer; re-run it if the printer was off) shares the printer
over IPP. It shows up automatically on macOS, iOS, Linux and Android (Mopria/IPP) as
"Brother QL-700 label printer"; on Windows add `http://labelpi.local:631/printers/QL_700`.
Pick the paper size that matches the loaded roll (e.g. *62mm* continuous, *29x90mm* die-cut).
CUPS web admin: `https://labelpi.local:631` (log in with your Pi user).

The web app and CUPS share the USB printer: while CUPS prints, the web app shows the printer as
"In use by another print job" and a label printed from the web app waits for the CUPS job.

### Phomemo M110 / M110S notes

- Status shown in the app: switched off (charging), lid open, no labels detected, battery level.
  Printing waits for the printer's "label printed" confirmation.
- The printer can't report which label *size* is loaded: choose it in the web app (*Labels*), or
  set `default_media` (e.g. `"40x30"`, `"50x30"`) in `/etc/label-station/config.yaml` and
  `sudo systemctl restart label-station`.
- If the display says *Chargement* the printer is off and only charging: press its button.
  If labels aren't detected after loading a roll, open and close the lid.
- Print darkness: `density: 1..15` (default 10); `media_type: gaps | continuous | marks`.
- CUPS sharing isn't set up for Phomemo (Debian has no driver for it).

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
label-station print image image=logo.png caption="Workshop"            # files are uploaded for you
```

## API

| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/templates` | templates and their form fields |
| GET  | `/api/printers` | printers, supported media, status |
| GET  | `/api/printers/{id}/status?fresh=true` | live status |
| POST | `/api/preview` | PNG preview (`X-Label-Width-Mm` / `X-Label-Height-Mm` headers) |
| POST | `/api/print` | print |
| POST | `/api/images` | upload a picture as the raw body → `{"id", "width", "height"}` |
| GET  | `/api/images/{id}` | the stored (normalised) picture |
| POST | `/api/batch/parse` | `{"template", "text"}` → rows parsed from a list / CSV, with per-row errors |
| POST | `/api/batch/print` | `{"template", "rows": [{…}, …], "copies"}` → one printer job |
| GET  | `/api/network/devices?refresh=true` | LAN devices (ip, mac, hostname, vendor) |
| GET  | `/api/queue` | jobs waiting for their printer (prints answer `202` + `"queued": true` when a job has to wait) |
| POST | `/api/queue/{id}/cancel` | cancel a waiting job |
| GET  | `/api/printers/{id}/settings` | printer settings: stored in the printer (`auto_power_off`, `auto_off`, info) or by label-station (`cut_mode`, `density`, `speed`; kept in `data_dir/printer-settings.json`) |
| PUT  | `/api/printers/{id}/settings/{key}` | `{"value": 0}` → change it (read back to confirm) |
| GET  | `/api/history?q=&favorites=true` | print history (`state`: printed, failed, queued, printing, cancelled) |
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

With login enabled (the Pi installer's default), scripts send the same user and password with
HTTP Basic auth; `-k` accepts the self-signed certificate (or use `--cacert cert.pem`):

```sh
curl -k -u pi:PASSWORD -X POST https://labelpi.local/api/print -H 'Content-Type: application/json' \
     -d '{"template":"text","data":{"text":"Hello"}}'
```

Failed logins are rate-limited (5 per 10 minutes per client, then a 5-minute pause).

## Updating the screenshots

`tools/screenshots/demo_server.py` runs label-station with simulated printers, fictitious network
devices and a sample history; `capture.mjs` (Node 22+) drives a headless Chromium to take the
pictures:

```sh
.venv/bin/python tools/screenshots/demo_server.py 8099 &
chromium --headless=new --remote-debugging-port=9333 about:blank &   # needs a colour emoji font
node tools/screenshots/capture.mjs http://127.0.0.1:8099 docs/screenshots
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

The icon library in `label_station/static/icons/` comes from
[Tabler Icons](https://tabler.io/icons) (MIT licence, see `LICENSE-tabler-icons.txt` there); it is
generated by `tools/icons/build_icons.py`. Brand icons are trademarks of their owners.

# label-station plan

## Goal

A home "label station": a label printer attached to a Raspberry Pi 4 on the home network, with a
friendly web app (phone and desktop) for quick labels, a REST API for automation, and CUPS so any
computer can also print to it as a normal printer.

Hardware today: Brother QL-700 (USB 04f9:2042), 62 mm continuous roll (DK-22205).
Possible additions: Phomemo M110 (USB/BLE), Phomemo Q31 (BLE); 29 mm (DK-22210) and 12 mm
(DK-22214) Brother rolls for small devices and cable flags.

## Architecture

```
Phone / laptop / scripts ──HTTP──► label-station (FastAPI, :8013) ──► printer driver ──USB/BLE/TCP──► printer
                                    ├─ templates  → draw a design image on a media-sized canvas
                                    ├─ history    → SQLite (reprint, favourites)
                                    └─ static UI  → plain HTML/CSS/JS, no build step
Other computers ──IPP──► CUPS (:631) + printer-driver-ptouch ──USB──► same printer
```

- **Templates** are printer independent. They draw on a `Canvas` (height, optional fixed width,
  dpi) derived from the selected media; the pipeline rotates the design for the print head.
- **Printer drivers** expose `media_list()`, `status()` and `print(rasters, media)`.
  Drivers: `brother_ql` (via brother_ql_next), `virtual` (PNG files). Planned: `phomemo`.
- On continuous rolls, *auto* text direction is "along the tape" for narrow tape (< 50 mm) and
  "across" for wide tape. Cable flags are always along the tape.

## Phases

### Phase 1 – core web app ✅ (v0.1)
- [x] Driver layer: Brother QL (status, roll detection, error reporting) + virtual printer
- [x] Templates: device/IT, serial/barcode, cable flag, power adapter, storage box, food/freezer, Wi-Fi QR, free text
- [x] Live preview, media selection, text direction, fixed length, copies
- [x] History with reprint / edit / favourites / search
- [x] REST API, CLI, prefill links
- [x] Tests (pytest)

### Phase 2 – data input ✅ (v0.2)
- [x] Network scan: UDP sweep → ARP neighbour table; names via router DNS (PTR) + mDNS + system resolver; no root, no extra tools
- [x] MAC vendor lookup (offline OUI database: ieee-data / hwdata / nmap) → pre-fills the model field
- [x] Multi-select devices → batch print device labels
- [x] USB barcode scanner "scanner mode" (scan → print without touching the screen)
- [x] Batch: paste list / CSV (header matching), CSV file upload, numbered sequence generator, per-row validation, one printer job, reprint from history
- [x] "Label size: Shortest" option (minimum cut length of the roll)
- [ ] Phone-camera barcode scanning (needs HTTPS for camera access → see Phase 3 HTTPS item)

### Phase 3 – Raspberry Pi deployment ✅ (needs a test on real Pi hardware)
- [x] `deploy/install.sh` for Raspberry Pi OS Lite / Debian: venv in /opt, system user, systemd service on port 80, udev rule
- [x] `deploy/setup-cups.sh`: CUPS + `printer-driver-ptouch`, shared queue for "File → Print" from other computers
- [x] mDNS: `--hostname labelpi` → `labelpi.local`, avahi `_http._tcp` advertisement
- [x] Installer tested in an arm64 Debian 13 container (install, re-run/upgrade, service user can print)
- [x] Verified on a Pi 4 (Raspberry Pi OS Lite 64-bit, Debian 13) with a Phomemo M110S: install, udev, service, printing
- [x] Verified CUPS sharing with the Brother QL-700 on the Pi (queue `QL_700`, ptouch driver, printed via `lp`)
- [ ] Optional HTTPS (needed for phone-camera barcode scanning) – Caddy with internal CA
- [x] Coexistence with CUPS: its USB backend detaches `usblp` while printing (device node gone for ~3 s).
      label-station now reports "In use by another print job" and a web print waits for the CUPS job

### Phase 4 – inventory and integrations
- [ ] Homebox (self-hosted home inventory) in Docker; print item/location QR labels from it
- [ ] Home Assistant `rest_command` example; iOS/Android shortcut examples
- [x] Phomemo driver: M110 / M110S / M120 over USB (203 dpi, GS v 0 raster); verified on a Pi 4 with an M110S
- [x] Phomemo Q31 over USB (it is a CDC-ACM serial port, 4c4a:4155): D30-style protocol, status, confirmations
- [ ] Q31: the first label after a pause loses its beginning (see notes) – needs the Phomemo app's exact job sequence
- [ ] Phomemo over Bluetooth (M110 BLE / RFCOMM)
- [ ] CUPS queue for Phomemo (phomemo-tools filter) or an IPP front end in label-station

## Notes / decisions
- Phomemo M110S (USB 0483:5740, "Jieli", IEEE 1284 `MDL:M110S`, firmware 2.2.3) via `usblp`.
  Answers only while switched on (off + USB = "Chargement"/charging: device present, silent).
  Queries → replies `1A <type> <value>`: `1F 11 11` paper (0x89 ok / 0x88 none), `1F 11 12` lid
  (0x98 closed / 0x99 open), `1F 11 08` battery %, `1F 11 07` firmware, `1F 11 09` serial;
  `1A 0F 0C` is sent after each printed label. USB GET_PORT_STATUS / DLE EOT unsupported.
- Phomemo Q31 (USB 4c4a:4155 "Jieli", CDC-ACM /dev/ttyACMn, firmware 2.0.3): same 1F 11 xx status
  replies as the M110S. Job that prints: `1F 11 24 00`, `ESC @`, `GS v 0` raster 12 bytes (96 dots,
  12 mm head) wide, `ESC d 0`. Paper advance is ~193 lines/inch (head 203 dpi) → rasters rescaled.
  Measured with ruler labels. 112-dot lines and the M110 command set are rejected (`1A 0B B8`).
  The first command after opening the port is dropped (status queries absorb it).
  Open issue: the first label after a pause loses its first ~16 mm (or all of it); every label
  printed right after another one is correct. Not fixed by ESC @ + wait (prints the same), paced
  sending (worse, and labels came out ~35 mm) or sending the job start separately (nothing printed).
- usblp pitfalls: closing the device cancels unfinished transfers (job silently truncated), and in
  non-blocking mode only one transfer can be pending → wait for POLLOUT before each write/close.
- Short labels: the narrowest Brother QL roll is 12 mm (≈9 mm printable); 62 mm rolls can't be cut
  shorter than ≈12.7 mm. On short labels, layouts merge lines into fewer rows (min ≈2.4 mm line
  height) instead of shrinking text. 5–9 mm labels need other hardware (P-touch 6/9 mm tape, Phomemo).
- License: GPL-3.0-only (brother_ql_next is GPL-3.0-only).
- The QL-700 prints black only (red/black DK-22251 rolls need QL-800+).
- QL-700 "Editor Lite" mode must be off for Linux printing.
- Wi-Fi passwords printed via the Wi-Fi template are stored in the local history database.

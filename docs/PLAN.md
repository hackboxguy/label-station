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

### Phase 2 – data input
- [ ] Network scan: list LAN devices (ARP table, `ip neigh`, optional nmap, mDNS/DHCP leases) → tap to print
- [ ] MAC vendor lookup (offline OUI database) to pre-fill the model field
- [ ] Phone-camera barcode scanning into fields (needs HTTPS for camera access → self-signed / Caddy)
- [ ] USB barcode scanner "scan mode" (scan → print without touching the screen)
- [ ] CSV import / paste a list → batch print (e.g. 20 serial labels), sequential asset numbers

### Phase 3 – Raspberry Pi deployment
- [ ] `install.sh` for Raspberry Pi OS Lite (Bookworm): venv, systemd service, `lp` group / udev rule
- [ ] CUPS + `printer-driver-ptouch`, shared queue for "File → Print" from other computers
- [ ] mDNS name (`labelpi.local`), optional port 80 / HTTPS reverse proxy
- [ ] Coexistence: web app and CUPS share the USB device (one job at a time)

### Phase 4 – inventory and integrations
- [ ] Homebox (self-hosted home inventory) in Docker; print item/location QR labels from it
- [ ] Home Assistant `rest_command` example; iOS/Android shortcut examples
- [ ] Phomemo driver: M110 (USB + BLE, ESC/POS-style raster, 203 dpi), Q31 (BLE, protocol to be verified)

## Notes / decisions
- License: GPL-3.0-only (brother_ql_next is GPL-3.0-only).
- The QL-700 prints black only (red/black DK-22251 rolls need QL-800+).
- QL-700 "Editor Lite" mode must be off for Linux printing.
- Wi-Fi passwords printed via the Wi-Fi template are stored in the local history database.

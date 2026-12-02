# CLAUDE.md – label-station

Self-hosted label printing station: FastAPI backend + plain HTML/CSS/JS web UI (no build step),
REST API and CLI, for USB label printers on a Raspberry Pi (or any Linux box). GPL-3.0-only.
User-facing docs: `README.md`. Roadmap, hardware findings and open items: `docs/PLAN.md`.
Private/deployment details for this checkout (Pi address etc.): `CLAUDE.local.md` (gitignored).

## Status (keep this section current)

- Phases 1–3 done, Phase 4 partly: templates, batch/CSV with column mapping, network scan,
  scanner mode, Printers tab, History with hover/tap previews, Image/logo labels + icon library
  (~1,270 Tabler icons), Brother QL + Phomemo M110S + Phomemo Q31 drivers, Pi installer, CUPS
  sharing for the Brother, web login with the Pi's `pi` account (PAM) + HTTPS (self-signed,
  port 80 redirects to 443), print queue for printers that are off / need attention, QL-700
  auto power-off setting in the Printers tab (`Printer.settings()/change_setting()`), plus
  M110S auto-off / darkness / speed, QL cut mode, Phomemo firmware + serial info. Version in `pyproject.toml` / `label_station/__init__.py`: 0.2.0.
- Deployed on a Raspberry Pi 4 (Pi OS Lite 64-bit, Debian 13) with **all three printers**:
  Brother QL-700 (default, 62 mm continuous roll), Phomemo M110S (40x30 labels),
  Phomemo Q31 (12x40 labels). CUPS queue `QL_700` shares the Brother.
- Open items (details in `docs/PLAN.md`): Q31 first label after a pause loses its start (needs
  the Phomemo app's BLE traffic to fix); HTTPS + phone-camera barcode scanning; Homebox;
  Home Assistant / phone-shortcut examples; Phomemo over Bluetooth / CUPS; backups of
  `/var/lib/label-station` (history.db, images/, session.key).

## Repository map

```
label_station/
  api.py          FastAPI app: /api/* + static UI (UIStaticFiles: Cache-Control no-cache)
  service.py      glue: template + media + printer -> RenderedLabel; print / print_batch; history
  media.py        Media (rolls/die-cut, dots) and Canvas (what templates draw on) + make_canvas()
  render.py       fonts, auto-fitting text (fit_lines/pack_lines), QR, Code128, picture B/W helpers
  templates/      base.py (Field, LabelTemplate, code_and_text layout), builtin.py (all templates)
  printers/       base.py (Printer interface, status cache, lock), brother.py, phomemo.py, virtual.py
  batch.py        CSV/list parsing, header detection, column mapping
  network.py      LAN scan: UDP sweep -> `ip -j neigh`, PTR via router DNS + mDNS, OUI vendors
  images.py       uploaded image store (content-hash ids, normalised greyscale PNG)
  history.py      SQLite print history (kind single|batch, favourites, state printed|failed|queued|printing|cancelled)
  jobqueue.py     background worker: prints queued jobs when their printer is ready (FIFO, 24 h expiry)
  auth.py         login: SocketVerifier (PAM helper), signed session cookie, rate limit, Basic auth
  server.py       uvicorn runner: HTTPS + HTTP->HTTPS redirect thread when `tls:` is configured
  cli.py          serve / status / templates / print / preview
  static/         index.html, app.js, style.css, icons/ (generated – don't edit by hand)
deploy/install.sh, deploy/setup-cups.sh   Pi/Debian installer (idempotent; --reconfigure, --no-login)
deploy/label-station-auth  root PAM helper (stdlib only), run per connection by label-station-auth.socket
tools/screenshots/  demo_server.py (made-up data) + capture.mjs (CDP) -> docs/screenshots/
tools/icons/build_icons.py  regenerates static/icons from a Tabler Icons release (sanitises SVG)
tests/            pytest; conftest has SAMPLES for every template + a sample logo (LOGO_ID)
```

## Core concepts

- **Design vs raster.** Templates draw a readable "design" image on a `Canvas` (height fixed,
  width fixed or `None` = template picks the length). `RenderedLabel.raster()` rotates it so its
  width equals `media.across_dots` (print-head direction) and pads to the minimum length.
- **Media.** `across_dots` = printable dots across the head, `along_dots` = length (None for
  continuous), `dpi` per printer (Brother 300, Phomemo 203). Continuous rolls: orientation
  `banner` (text along the tape; narrow tape, cable flags) or `across` (wide tape); "Label size"
  in the UI = fit / shortest (`min_length_dots`) / custom length.
- **Templates** declare `fields` (types: text, textarea, number, date, select, checkbox, mac,
  image) – the web form and API validation are generated from them. Register new ones in
  `templates/builtin.py` (`BUILTIN_TEMPLATES`). Every template must have an entry in
  `tests/conftest.py::SAMPLES` (a test enforces it) and is then rendered on every media size.
- **Printer drivers** implement `media_list()`, `_read_status()`, `_print(rasters, media, cut)`;
  register in `printers/__init__.py::DRIVERS`. `Printer.status()` caches (5 s) and never blocks
  behind a print (`busy`). `detects_media=True` only for printers that report their roll.
- Output is always pure black/white (`render.binarize`); preview = exactly what prints.

## Printer facts learned the hard way (see docs/PLAN.md "Notes" for byte-level details)

- **Brother QL-700**: status + roll detection over `/dev/usb/lpN`; refuses jobs for a roll that
  isn't loaded (UI greys out other rolls). `brother_ql_next`'s `works_with_model` ignores
  `restricted_to_models` – we filter ourselves. While CUPS prints, usblp is detached and the node
  vanishes: report "In use by another print job" and let web prints wait (`in_use_wait`).
- **usblp pitfalls**: closing the fd cancels unfinished transfers (silently truncated jobs); in
  O_NONBLOCK only one transfer may be pending → wait for POLLOUT before each write and before
  close (`phomemo.UsbLp`).
- **Phomemo M110S** (USB 0483:5740, usblp): answers `1F 11 xx` status queries only when switched
  on ("Chargement" on its display = off/charging). Replies `1A <type> <value>`: 06 paper
  (0x89 ok/0x88 none), 05 lid (0x98/0x99), 04 battery %, 0F 0C = label printed.
- **Phomemo Q31** (USB 4c4a:4155, CDC-ACM `/dev/ttyACMn`, raw tty): D30-style job
  (`1F 11 24 00`, `ESC @`, `GS v 0` 96-dot lines, `ESC d 0`); paper advance ~193 lpi →
  rasters rescaled along the feed (`feed_dpi`), `offset_dots=1`; drops the first command after
  opening the port; first label after a pause loses its start (open issue).
- Stable device names come from the udev rule written by `install.sh`:
  `/dev/usb/brother-ql`, `/dev/usb/phomemo`, `/dev/phomemo-q31` (group `lp`).

## Print queue

- `LabelService._submit()`: printer not ready (`availability()`: offline, lid open, no labels…)
  or other jobs already waiting for it -> stored as history row with `state='queued'` (API 202,
  `queued: true`) instead of failing. Validation errors / wrong roll still fail immediately.
- `JobQueue` (thread started by the app lifespan; tests call `run_once()` directly) re-renders
  queued jobs from their stored template/data/layout via `print_stored()` when the printer is
  ready; claims rows with `history.update(only_if_state=...)` so cancelled jobs never print; a row
  left in `printing` by a crash becomes `failed` (never printed twice).
- None of the printers can be woken over USB (QL-700 drops off USB when it auto-powers off;
  Phomemos ignore data while off), hence the queue. QL-700 auto power-off is readable/settable
  with the undocumented `ESC i U 'A'` command (read `1B 69 55 41 01` -> byte 30 = value in 10-min
  units, `00` = never; write `1B 69 55 41 00 <n>`) – source: marc.schuetze.io (2026). Exposed
  in the UI/API, limited to 0–60 min (Brother's tool's range), always read back after writing.
  Pi's QL-700 read 60 min on 2026-12-02. Don't probe other ESC i U letters (can reset settings).

## Printer settings

- `Printer.settings()` returns items `{id, label, value, options | readonly, help, local?}`;
  printer-stored ones first (read live, under the printer lock), then label-station's own
  `LOCAL_SETTINGS` (applied to every job, saved by the service in `data_dir/printer-settings.json`,
  still editable while the printer is off). UI: dropdowns on the Printers tab cards.
- Phomemo auto-off: read `1F 11 0E` -> `1A 09 n`; write `ESC @` + `1B 4E 07 n` (from the M08F
  protocol reference; verified store + read-back on the M110S 2026-12-02, units assumed 5 min,
  0 = never on M08F). Q31: read-only (write not verified). Firmware `1F 11 07` -> `1A 07 a b c`,
  serial `1F 11 09` -> `1A 08` + 15 ASCII. Display language: unknown command (needs app BLE capture).
- QL cut mode "end": `add_cut_every(n)` with n = labels in the job (BrotherQLRaster subclass).

## Login / HTTPS design

- Config `auth:` (enabled, users, session_days, socket) and `tls:` (cert, key, https_port).
  Off unless configured – the dev box runs without login; the Pi installer adds both blocks.
- The web service (user `labelstation`, NoNewPrivileges, ProtectSystem=strict) never reads
  /etc/shadow: it sends "user\npassword\n" to `/run/label-station-auth.sock` (root:labelstation
  0660); systemd starts `label-station-auth@.service` (root, PrivateNetwork) per connection, which
  runs PAM service `label-station` (= common-auth + common-account) and answers OK/FAIL.
- Middleware in `api.py`: session cookie `ls_session` (HMAC, secret in data_dir/session.key) or
  HTTP Basic; public: `/login.html`, `/style.css`, `/api/login`, `/api/logout`, `/api/health`.
  Pages redirect to the login page, `/api/*` answers 401. Tests use `create_app(cfg, verifier=StaticVerifier(...))`.

## Commands

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q -W ignore::DeprecationWarning       # full suite (~220 tests, ~18 s)
.venv/bin/label-station serve --port 8013                # dev server (config.yaml or defaults)
.venv/bin/label-station status | templates | print … | preview … -o x.png
shellcheck deploy/*.sh                                   # after editing the installer
node --check label_station/static/app.js                 # after editing the UI
```

Pi: `cd ~/label-station && git pull && sudo ./deploy/install.sh` (keeps
`/etc/label-station/config.yaml`; `--reconfigure` regenerates it for the printers connected now,
backing up the old one). Logs: `journalctl -u label-station -f`.

## Conventions and working agreements

- **Ask before every `git push`** and before printing on real printers unless the user said so
  for that task. Commit messages end with the Co-Authored-By line; keep commits focused.
- Run the full test suite before committing; add tests with every feature/fix (hardware is
  simulated: `virtual` printer, FakeM110 pty in `tests/test_phomemo.py`, monkeypatched sysfs).
- Verify UI changes in a real (headless) browser: chromium `--remote-debugging-port` + small CDP
  scripts (see `tools/screenshots/capture.mjs`). Check phone width (390 px) too.
- Screenshots for the public repo come only from `tools/screenshots/demo_server.py` (made-up
  data) – never from the real network/history. Regenerate them after visible UI changes.
- UI: no framework/build step; small, readable functions in `app.js`; build DOM with `el()`
  (never innerHTML with data). Keep the API backwards compatible (scripts may use it).
- Hardware behaviour must be measured, not guessed: probe with small scripts, ask the user to
  photograph test prints (photos land in `../tmp-docs/`), record findings in `docs/PLAN.md`.
- Third-party code/assets must be GPL-3.0-compatible and credited (README "License").

## Gotchas in this environment

- `pkill -f pattern` also matches the shell running it → use `pgrep -f "[x]yz"`-style patterns
  or kill by PID; exit code 144 from a backgrounded server = it was stopped on purpose.
- Headless Chromium here has no emoji font (screenshots show boxes) and reports `hover: none`:
  start it with `XDG_DATA_HOME=<dir with fonts/NotoColorEmoji.ttf>`; hover behaviour is keyed on
  `pointerType === "mouse"` so CDP mouse events work.
- A fresh browser profile per screenshot run (localStorage remembers the selected printer).

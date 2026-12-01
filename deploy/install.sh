#!/usr/bin/env bash
# label-station installer for Raspberry Pi OS (Lite) / Debian.
#
#   git clone https://github.com/hackboxguy/label-station.git
#   cd label-station
#   sudo ./deploy/install.sh [--hostname labelpi] [--port 80] [--no-cups]
#
# Re-run after `git pull` to upgrade. Existing /etc/label-station/config.yaml is kept.
set -euo pipefail

PORT=80
NEW_HOSTNAME=""
WITH_CUPS=1
MODEL=""
RECONFIGURE=0

APP_USER=labelstation
PREFIX=/opt/label-station
CONF_DIR=/etc/label-station
DATA_DIR=/var/lib/label-station
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
    cat <<EOF
Usage: sudo $0 [options]
  --hostname NAME   set the Pi's hostname (reachable as NAME.local), e.g. labelpi
  --port N          web app port (default: 80)
  --model MODEL     printer model for a new config, e.g. QL-700 or M110
                    (default: auto-detect connected printers, else QL-700)
  --no-cups         don't install/configure CUPS printer sharing (Brother QL only)
  --reconfigure     rewrite the config for the printers connected now (old one is backed up)
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --hostname) NEW_HOSTNAME="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --model) MODEL="$2"; shift 2 ;;
        --no-cups) WITH_CUPS=0; shift ;;
        --reconfigure) RECONFIGURE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $1" >&2; usage; exit 2 ;;
    esac
done

[[ $EUID -eq 0 ]] || { echo "Please run as root (sudo $0)" >&2; exit 1; }
command -v apt-get >/dev/null || { echo "This installer supports Debian / Raspberry Pi OS only" >&2; exit 1; }
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "--port must be a number" >&2; exit 2; }

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
have_systemd() { [[ -d /run/systemd/system ]]; }

# Connected USB label printers, one model per line (from the IEEE 1284 device id, e.g.
# "MFG:Brother;CMD:PT-CBP;MDL:QL-700;" or "MFG: ;CMD:XPP,XL;MDL:M110S;")
detect_models() {
    local f id
    for f in /sys/class/usbmisc/lp*/device/ieee1284_id; do
        [[ -r "$f" ]] || continue
        id="$(cat "$f")"
        if [[ "$id" =~ MDL:([^;]+) ]]; then echo "${BASH_REMATCH[1]}"; fi
    done
    # Phomemo Q30/Q31 show up as a USB serial port (Jieli 4c4a:4155), not as a USB printer
    local d
    for d in /sys/bus/usb/devices/*; do
        if [[ -f "$d/idVendor" && "$(cat "$d/idVendor"):$(cat "$d/idProduct")" == "4c4a:4155" ]]; then
            echo Q31
        fi
    done
}

printer_kind() {
    case "$1" in
        QL-*) echo brother ;;
        M110|M110S|M120) echo phomemo ;;
        Q30|Q30S|Q31|D30) echo phomemo-q ;;
        *) echo unknown ;;
    esac
}

# config.yaml entry for one printer model
printer_entry() {
    local model="$1"
    case "$(printer_kind "$model")" in
        brother)
            cat <<EOF
  - id: ${model,,}
    name: Brother $model
    driver: brother_ql
    model: $model
    device: file:///dev/usb/brother-ql
    default_media: "62"

EOF
            ;;
        phomemo)
            cat <<EOF
  - id: ${model,,}
    name: Phomemo $model
    driver: phomemo
    model: $model
    device: file:///dev/usb/phomemo
    default_media: "40x30"      # set to the labels you use (e.g. 50x30, 30x20)
    density: 10                 # 1 (light) .. 15 (dark)

EOF
            ;;
        phomemo-q)
            cat <<EOF
  - id: ${model,,}
    name: Phomemo $model
    driver: phomemo
    model: $model
    device: file:///dev/phomemo-q31
    default_media: "12x40"      # set to the labels you use (e.g. 12x30, 15x40, 12 = continuous)

EOF
            ;;
    esac
}

# ---------------------------------------------------------------------------------------
step "Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
    python3 python3-venv python3-pip fonts-dejavu-core avahi-daemon ca-certificates curl ieee-data iproute2 >/dev/null

step "Creating service user '$APP_USER'"
if ! id "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi
usermod -aG lp "$APP_USER"
install -d -o "$APP_USER" -g "$APP_USER" -m 0750 "$DATA_DIR"
install -d -m 0755 "$CONF_DIR" "$PREFIX"

step "Installing label-station into $PREFIX"
if [[ ! -x "$PREFIX/venv/bin/python" ]]; then
    python3 -m venv "$PREFIX/venv"
fi
"$PREFIX/venv/bin/pip" install --quiet --upgrade pip
# build from a copy so root never writes into the (user-owned) git checkout
BUILD_DIR="$(mktemp -d)"
trap 'rm -rf "$BUILD_DIR"' EXIT
tar -C "$REPO_DIR" --exclude=.git --exclude=.venv --exclude=data -cf - . | tar -C "$BUILD_DIR" -xf -
"$PREFIX/venv/bin/pip" install --quiet --upgrade "$BUILD_DIR"
"$PREFIX/venv/bin/label-station" --help >/dev/null

step "Configuration"
if [[ $RECONFIGURE -eq 1 && -f "$CONF_DIR/config.yaml" ]]; then
    BACKUP="$CONF_DIR/config.yaml.$(date +%Y%m%d-%H%M%S).bak"
    mv "$CONF_DIR/config.yaml" "$BACKUP"
    echo "Backed up the old config to $BACKUP"
fi
if [[ -f "$CONF_DIR/config.yaml" ]]; then
    echo "Keeping existing $CONF_DIR/config.yaml (use --reconfigure to add newly connected printers)"
else
    if [[ -n "$MODEL" ]]; then
        MODELS=("$MODEL")
    else
        mapfile -t MODELS < <(detect_models)
    fi
    SUPPORTED=()
    for m in "${MODELS[@]}"; do
        if [[ "$(printer_kind "$m")" == unknown ]]; then
            echo "Skipping unsupported printer model: $m"
        else
            SUPPORTED+=("$m")
        fi
    done
    [[ ${#SUPPORTED[@]} -gt 0 ]] || { echo "No supported printer detected, configuring a Brother QL-700"; SUPPORTED=(QL-700); }
    FIRST="${SUPPORTED[0]}"
    {
    cat <<EOF
# label-station configuration (see config.example.yaml in the repository)
server:
  host: 0.0.0.0
  port: $PORT

data_dir: $DATA_DIR

default_printer: ${FIRST,,}

printers:
EOF
    for m in "${SUPPORTED[@]}"; do printer_entry "$m"; done
    cat <<EOF
  - id: virtual
    name: Virtual printer (PNG files)
    driver: virtual
    emulate: $FIRST
EOF
    } >"$CONF_DIR/config.yaml"
    echo "Wrote $CONF_DIR/config.yaml (printers: ${SUPPORTED[*]})"
fi
chmod 0644 "$CONF_DIR/config.yaml"

step "USB permissions (udev)"
install -d /etc/udev/rules.d
cat >/etc/udev/rules.d/60-label-station.rules <<'EOF'
# Label printers usable by members of group "lp" (label-station service, CUPS), with stable
# names that don't depend on plug-in order (/dev/usb/lp0, lp1, ... can swap between boots).
# Brother QL series: kernel printer device and raw USB (for usb:// / pyusb access)
SUBSYSTEM=="usbmisc", KERNEL=="lp*", ATTRS{ieee1284_id}=="*MDL:QL-*", GROUP="lp", MODE="0660", SYMLINK+="usb/brother-ql"
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="04f9", GROUP="lp", MODE="0660"
# Phomemo M110 / M110S / M120
SUBSYSTEM=="usbmisc", KERNEL=="lp*", ATTRS{ieee1284_id}=="*MDL:M1[12]0*", GROUP="lp", MODE="0660", SYMLINK+="usb/phomemo"
# Phomemo Q30 / Q31 (USB serial); keep ModemManager from probing it
SUBSYSTEM=="tty", ATTRS{idVendor}=="4c4a", ATTRS{idProduct}=="4155", GROUP="lp", MODE="0660", SYMLINK+="phomemo-q31", ENV{ID_MM_DEVICE_IGNORE}="1"
EOF
if command -v udevadm >/dev/null && have_systemd; then
    udevadm control --reload-rules && udevadm trigger --subsystem-match=usbmisc --subsystem-match=usb --subsystem-match=tty || true
fi

step "systemd service"
install -d /etc/systemd/system
cat >/etc/systemd/system/label-station.service <<EOF
[Unit]
Description=label-station label printing web app
After=network-online.target
Wants=network-online.target

[Service]
User=$APP_USER
Group=$APP_USER
SupplementaryGroups=lp
WorkingDirectory=$DATA_DIR
ExecStart=$PREFIX/venv/bin/label-station --config $CONF_DIR/config.yaml serve
Restart=on-failure
RestartSec=3
Environment=PYTHONUNBUFFERED=1
# allow binding to port 80 without running as root
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$DATA_DIR

[Install]
WantedBy=multi-user.target
EOF

step "mDNS (avahi)"
if [[ -n "$NEW_HOSTNAME" ]]; then
    OLD_HOSTNAME="$(hostname)"
    if [[ "$OLD_HOSTNAME" != "$NEW_HOSTNAME" ]]; then
        if have_systemd; then hostnamectl set-hostname "$NEW_HOSTNAME"; else echo "$NEW_HOSTNAME" >/etc/hostname; fi
        if grep -q '^127\.0\.1\.1' /etc/hosts; then
            sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$NEW_HOSTNAME/" /etc/hosts
        else
            printf '127.0.1.1\t%s\n' "$NEW_HOSTNAME" >>/etc/hosts
        fi
        echo "Hostname changed: $OLD_HOSTNAME -> $NEW_HOSTNAME"
    fi
fi
install -d /etc/avahi/services
cat >/etc/avahi/services/label-station.service <<EOF
<?xml version="1.0" standalone='no'?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">Label Station on %h</name>
  <service>
    <type>_http._tcp</type>
    <port>$PORT</port>
  </service>
</service-group>
EOF

if have_systemd; then
    systemctl daemon-reload
    systemctl enable --quiet avahi-daemon
    systemctl restart avahi-daemon
    systemctl enable --quiet label-station
    systemctl restart label-station
else
    echo "systemd is not running: skipped starting services"
fi

if [[ $WITH_CUPS -eq 1 ]]; then
    step "CUPS printer sharing"
    if grep -q "driver: brother_ql" "$CONF_DIR/config.yaml"; then
        "$REPO_DIR/deploy/setup-cups.sh" || echo "CUPS setup did not finish; re-run: sudo $REPO_DIR/deploy/setup-cups.sh"
    else
        echo "Skipped: CUPS sharing is automated for Brother QL printers only (Debian has no Phomemo driver)."
    fi
fi

# ---------------------------------------------------------------------------------------
HOST="${NEW_HOSTNAME:-$(hostname)}"
URL="http://$HOST.local"
[[ "$PORT" != 80 ]] && URL="$URL:$PORT"
if have_systemd; then
    for _ in $(seq 1 30); do
        curl -fs "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break
        sleep 1
    done
    if curl -fs "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
        step "label-station is running"
    else
        step "label-station did not start; check: journalctl -u label-station -e"
    fi
fi
cat <<EOF

  Web app:   $URL   (or http://$(hostname -I 2>/dev/null | awk '{print $1}')${PORT/#/:})
  Config:    $CONF_DIR/config.yaml   (then: sudo systemctl restart label-station)
  Logs:      journalctl -u label-station -f
  CLI:       sudo -u $APP_USER $PREFIX/venv/bin/label-station -c $CONF_DIR/config.yaml status

EOF

#!/usr/bin/env bash
# Share the USB Brother QL printer through CUPS (IPP), so any computer can "File -> Print" to it.
# The printer must be switched on and connected.
#
#   sudo ./deploy/setup-cups.sh [--queue NAME] [--media 62mm] [--admin-user USER]
set -euo pipefail

QUEUE=""
MEDIA="62mm"
ADMIN_USER="${SUDO_USER:-}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --queue) QUEUE="$2"; shift 2 ;;
        --media) MEDIA="$2"; shift 2 ;;
        --admin-user) ADMIN_USER="$2"; shift 2 ;;
        -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

[[ $EUID -eq 0 ]] || { echo "Please run as root (sudo $0)" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive
if ! dpkg -s cups printer-driver-ptouch >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends cups printer-driver-ptouch >/dev/null
fi

if [[ -d /run/systemd/system ]]; then
    systemctl enable --quiet cups
    systemctl start cups
fi

# Remote web admin (https://<pi>:631) for members of lpadmin, and printer sharing on the LAN.
cupsctl --remote-admin --remote-any --share-printers
if [[ -n "$ADMIN_USER" && "$ADMIN_USER" != root ]]; then
    usermod -aG lpadmin "$ADMIN_USER"
    echo "User '$ADMIN_USER' can administer CUPS at https://$(hostname).local:631"
fi

# Find the printer. CUPS lists USB printers as usb://Brother/QL-700?serial=...
# cupsctl restarts the scheduler, so give it a few seconds before asking.
URI=""
for _ in $(seq 1 10); do
    URI="$(lpinfo --include-schemes usb -v 2>/dev/null | awk '$2 ~ /^usb:\/\/Brother\/QL/ {print $2; exit}' || true)"
    [[ -n "$URI" ]] && break
    sleep 2
done
if [[ -z "$URI" ]]; then
    echo "No Brother QL printer found on USB. Switch it on (Editor Lite LED off) and re-run: sudo $0" >&2
    exit 1
fi
MODEL="$(sed -E 's#^usb://Brother/([^?]+).*#\1#; s#%20#-#g' <<<"$URI")"   # e.g. QL-700
QUEUE="${QUEUE:-${MODEL//-/_}}"                                          # e.g. QL_700

PPD="$(lpinfo -m 2>/dev/null | awk -v m="Brother-$MODEL-ptouch" 'index($1, m) {print $1; exit}' || true)"
if [[ -z "$PPD" ]]; then
    echo "No ptouch driver found for $MODEL (lpinfo -m | grep -i ptouch)" >&2
    exit 1
fi

echo "Printer: $URI"
echo "Driver:  $PPD"
# lpadmin warns that "printer drivers are deprecated" (CUPS 2.5+); the ptouch driver still works.
if ! out="$(lpadmin -p "$QUEUE" -E -v "$URI" -m "$PPD" \
        -D "Brother $MODEL label printer" -L "label-station ($(hostname))" \
        -o printer-is-shared=true -o PageSize="$MEDIA" -o PrintQuality=High 2>&1)"; then
    echo "$out" >&2
    exit 1
fi
grep -v -i deprecated <<<"$out" || true
cupsenable "$QUEUE"
cupsaccept "$QUEUE"

echo
echo "CUPS queue '$QUEUE' is shared on the network (IPP, advertised via Bonjour/mDNS):"
echo "  ipp://$(hostname).local:631/printers/$QUEUE"
echo "Default media: $MEDIA  (change with: lpadmin -p $QUEUE -o PageSize=29mm)"

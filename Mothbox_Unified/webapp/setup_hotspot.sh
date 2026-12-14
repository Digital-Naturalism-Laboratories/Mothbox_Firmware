#!/bin/bash
# setup_hotspot.sh -- one-time image setup for the Mothbox hotspot (AccessPopup).
#
# Run on a Mothbox (or the image master) as root, once:   sudo bash setup_hotspot.sh
# It is safe to run again: each step checks first and only changes what is needed.
#
# Two changes outside this repository, both needed by the phone-config web app
# (Mothbox_Unified/webapp/README.md):
#
#  1. A hotspot name for each box.  /usr/bin/accesspopup hard-codes the name
#     ('mothboxwifi'), so every box in a workshop would show the same network.
#     The line becomes: use the name Scheduler.py writes to
#     /var/lib/mothbox/state/hotspot_ssid.txt ("mothbox-<box name>"), else 'mothboxwifi'.
#     (Scheduler.py also changes the saved profile directly, so this only matters
#     when accesspopup has to create the profile again.)
#
#  2. Hotspot DNS that points every name at the box, so a phone's "is there
#     internet?" check reaches the box's web app (see web_portal in
#     mothbox_settings.csv). The hotspot has no internet, so nothing is lost.
#     NetworkManager's hotspot runs dnsmasq with every file in
#     /etc/NetworkManager/dnsmasq-shared.d/.
set -u

# (The MB_* overrides are for trying this on a copy; leave them unset on a real box.)
SCRIPT=${MB_ACCESSPOPUP:-/usr/bin/accesspopup}
DNSDIR=${MB_DNSDIR:-/etc/NetworkManager/dnsmasq-shared.d}
DNSFILE=$DNSDIR/mothbox-portal.conf
SSIDFILE=/var/lib/mothbox/state/hotspot_ssid.txt

ok()   { echo "  OK    $*"; }
did()  { echo "  DONE  $*"; }
warn() { echo "  WARN  $*"; }

[ -n "${MB_ACCESSPOPUP:-}" ] || [ "$(id -u)" = 0 ] || { echo "run as root: sudo bash $0"; exit 1; }

echo "1. per-box hotspot name"
if [ ! -f "$SCRIPT" ]; then
  warn "$SCRIPT not found -- AccessPopup is not installed, nothing to patch"
elif grep -q "hotspot_ssid.txt" "$SCRIPT"; then
  ok "$SCRIPT already reads $SSIDFILE"
elif grep -q "^ap_ssid='mothboxwifi'" "$SCRIPT"; then
  [ -f "$SCRIPT.orig" ] || cp "$SCRIPT" "$SCRIPT.orig"
  sed -i "s|^ap_ssid='mothboxwifi'.*|ap_ssid=\"\$(cat $SSIDFILE 2>/dev/null)\"; [ -n \"\$ap_ssid\" ] \|\| ap_ssid='mothboxwifi'|" "$SCRIPT"
  if grep -q "hotspot_ssid.txt" "$SCRIPT"; then did "patched $SCRIPT (original kept as $SCRIPT.orig)"; else warn "patch did not apply -- edit the ap_ssid line by hand"; fi
else
  warn "the ap_ssid line in $SCRIPT is not the expected one -- edit it by hand to read $SSIDFILE"
fi
if [ -f "$SCRIPT" ]; then
  bash -n "$SCRIPT" 2>/dev/null && ok "$SCRIPT still parses" || warn "$SCRIPT does not parse -- restore $SCRIPT.orig"
fi

echo "2. hotspot DNS for the captive portal"
IP=$(grep -oP "^ap_ip='\K[0-9.]+" "$SCRIPT" 2>/dev/null)
IP=${IP:-192.168.50.5}
WANT="address=/#/$IP"
if [ -f "$DNSFILE" ] && grep -qx "$WANT" "$DNSFILE"; then
  ok "$DNSFILE already points every name at $IP"
else
  mkdir -p "$DNSDIR" && printf '# Mothbox: answer every name with the box itself (phones'"'"' internet checks, captive portal)\n%s\n' "$WANT" > "$DNSFILE" \
    && did "wrote $DNSFILE ($WANT)" || warn "could not write $DNSFILE"
fi
# A broken file in that folder would stop the hotspot handing out addresses, so check it with dnsmasq itself
# (not possible when working on a card mounted on another computer: dnsmasq is only checked if it is installed).
if [ -f "$DNSFILE" ] && command -v dnsmasq >/dev/null 2>&1; then
  if dnsmasq --test --conf-file="$DNSFILE" >/dev/null 2>&1; then ok "dnsmasq accepts $DNSFILE"
  else warn "dnsmasq rejected $DNSFILE -- removing it so the hotspot keeps working"; rm -f "$DNSFILE"; fi
fi

echo
echo "To apply now without rebooting:  sudo nmcli connection down AccessPopup; sudo nmcli connection up AccessPopup"
echo "(the hotspot only comes up when no saved wifi network is in range)"

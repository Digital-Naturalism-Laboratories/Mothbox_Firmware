#!/bin/bash
# setup_hotspot.sh -- one-time image setup for the Mothbox hotspot (AccessPopup).
#
# Run on a Mothbox (or the image master) as root, once:   sudo bash setup_hotspot.sh
# It is safe to run again: each step checks first and only changes what is needed.
#
# Changes outside this repository, both needed by the phone-config web app
# (Mothbox_Unified/webapp/README.md):
#
#  1. A hotspot name for each box.  /usr/bin/accesspopup hard-codes the name
#     ('mothboxwifi'), so every box in a workshop would show the same network.
#     The line becomes: use the name Scheduler.py writes to
#     /var/lib/mothbox/state/hotspot_ssid.txt ("mothbox-<box name>"), else 'mothboxwifi'.
#     (Scheduler.py also changes the saved profile directly, so this only matters
#     when accesspopup has to create the profile again.)
#
#  2. The hotspot address.  accesspopup hard-codes 192.168.50.5 (gateway 192.168.50.254); the
#     box is easier to find at 10.0.0.1. Both values are replaced in the script, so a profile it
#     has to recreate gets the new address. (Scheduler.py also changes the saved profile at every boot.)
#
#  3. Cleanup only: an earlier test build added a hotspot DNS file that answered every
#     name with the box (a "captive portal" for phones' internet checks). That idea was
#     dropped -- the hotspot now has no special handling -- so this removes the file if
#     an image master still has it.
set -u

# (The MB_* overrides are for trying this on a copy; leave them unset on a real box.)
SCRIPT=${MB_ACCESSPOPUP:-/usr/bin/accesspopup}
DNSDIR=${MB_DNSDIR:-/etc/NetworkManager/dnsmasq-shared.d}
DNSFILE=$DNSDIR/mothbox-portal.conf     # only ever written by the dropped captive-portal test build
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

echo "2. hotspot address 10.0.0.1"
if [ ! -f "$SCRIPT" ]; then
  warn "$SCRIPT not found -- nothing to patch"
elif grep -q "192\.168\.50\." "$SCRIPT"; then
  [ -f "$SCRIPT.orig" ] || cp "$SCRIPT" "$SCRIPT.orig"
  sed -i -e 's/192\.168\.50\.254/10.0.0.254/g' -e 's/192\.168\.50\.5/10.0.0.1/g' "$SCRIPT"
  if grep -q "192\.168\.50\." "$SCRIPT"; then warn "some 192.168.50.x address is still in $SCRIPT -- edit it by hand"
  elif bash -n "$SCRIPT" 2>/dev/null; then did "patched $SCRIPT to 10.0.0.1"; else warn "$SCRIPT does not parse -- restore $SCRIPT.orig"; fi
else
  ok "$SCRIPT has no 192.168.50.x address left"
fi

echo "3. old captive-portal DNS file (removed if present)"
if [ -f "$DNSFILE" ]; then
  rm -f "$DNSFILE" && did "removed $DNSFILE" || warn "could not remove $DNSFILE"
else
  ok "no $DNSFILE"
fi

echo
echo "To apply now without rebooting:  sudo nmcli connection down AccessPopup; sudo nmcli connection up AccessPopup"
echo "(the hotspot only comes up when no saved wifi network is in range)"

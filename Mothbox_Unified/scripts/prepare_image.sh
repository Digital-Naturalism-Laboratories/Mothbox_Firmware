#!/bin/bash
# prepare_image.sh -- clean a master Mothbox before its SD card is cloned into
# an image (zzzz_NewImageChecklist.txt steps 4 and 5a-5d, plus checks 8 and 9).
#
#     sudo bash /home/pi/Desktop/Mothbox/scripts/prepare_image.sh
#
# Then: sudo shutdown -h now, and clone the card.
#
# It deletes ONLY the exact folders and file patterns listed below, asks before
# doing anything, and reports -- never deletes -- anything unexpected on the
# boot partition. User accounts and passwords (pi / luna) are not touched.

MB=/home/pi/Desktop/Mothbox
FAT=/boot/firmware/mothbox_custom
STATE=/var/lib/mothbox/state

ok()   { echo "  OK   $*"; }
warn() { echo "  WARN $*"; }
hdr()  { echo; echo "=== $* ==="; }

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo:  sudo bash $0"
  exit 1
fi

count() { [ -d "$1" ] && find "$1" -type f | wc -l || echo 0; }
echo "This prepares THIS box's card to become the image for every other box. It will:"
echo "  - delete all photos:    $(count $MB/photos) in photos/, $(count $MB/photos_backedup) in photos_backedup/, $(count $MB/photos_test) test photos"
echo "  - delete all logs:      $(count $MB/logs) files in logs/"
echo "  - wipe per-box state:   $STATE/*.txt + clock_battery_log.csv (name, GPS, calibration, schedule, coin cell)"
echo "  - keep the ssh host keys, so every box from this image has the same one"
echo "  - reset the saved hotspot's name to the default 'mothboxwifi' (each box renames its own at boot)"
echo "  - tidy the boot partition and the apt / journal caches"
read -r -p "Type yes to continue: " answer
[ "$answer" = "yes" ] || { echo "Stopped -- nothing was changed."; exit 1; }

hdr "Photos and logs (step 5)"
for d in photos photos_backedup photos_test logs; do
  if [ -d "$MB/$d" ]; then
    rm -rf "${MB:?}/$d"
  fi
  mkdir -p "$MB/$d"
  chown pi:pi "$MB/$d"
  ok "$d/ emptied"
done

hdr "Per-box state (5a)"
rm -f "$STATE"/*.txt "$STATE"/*.tmp "$STATE"/clock_battery_log.csv
rm -rf "$STATE/thumbs" "$STATE/web_backup"           # photo thumbnails and saved-settings backups of the master
ok "$STATE is empty -- it regenerates on first boot (incl. this box's coin cell history)"

hdr "Test leftovers and caches (5b)"
rm -rf "$MB/__pycache__" "$MB/tests/__pycache__" "$MB/scripts/__pycache__" "$MB/webapp/__pycache__" "$MB/webapp/tests/__pycache__" "$MB/tools/__pycache__" "$MB/tools/mock_out"
rm -f /home/pi/thermtest.log /home/pi/fat_*.txt /home/pi/settings_backup.csv
[ -d /media/usbtest ] && ! mountpoint -q /media/usbtest && rmdir /media/usbtest 2>/dev/null
ok "python caches, display mock output and test files removed"

hdr "Per-box identity (5c)"
# The ssh host keys are KEPT on purpose: every box from this image shares one,
# so a laptop that has connected to one mothbox.local connects to any other
# without the "REMOTE HOST IDENTIFICATION HAS CHANGED" wall. Per-box keys only
# guard against an impostor box on the same network, which isn't a worry here.
# Make sure nothing regenerates them on a flashed box's first boot.
if systemctl is-enabled regenerate_ssh_host_keys.service >/dev/null 2>&1; then
  systemctl disable regenerate_ssh_host_keys.service >/dev/null 2>&1
  ok "regenerate_ssh_host_keys.service disabled (it would give each box new keys)"
fi
if ls /etc/ssh/ssh_host_*_key >/dev/null 2>&1; then
  ok "ssh host keys kept -- every box from this image shares them"
else
  warn "no ssh host keys found -- run: sudo ssh-keygen -A   (or nobody can ssh in)"
fi
rm -f /home/pi/.bash_history /root/.bash_history
ok "shell history cleared"
if sshd -T 2>/dev/null | grep -qi "^passwordauthentication yes"; then
  ok "ssh password login is on (pi / luna works)"
else
  warn "ssh password login looks OFF -- check PasswordAuthentication in /etc/ssh/sshd_config"
fi
echo "  INFO saved wifi networks are kept on purpose (shared field networks):"
nmcli -t -f NAME,TYPE connection show 2>/dev/null | grep -i wireless | sed 's/^/         /'
# Broken or stray files in system-connections ship to every box (Nov 2026: an empty
# AccessPopup.nmconnection and an editor leftover were found on the 6.1.2 master).
# Reported, never deleted -- check each one and remove it by hand.
for f in /etc/NetworkManager/system-connections/*; do
  [ -f "$f" ] || continue
  case "$f" in
    *.nmconnection) [ -s "$f" ] || warn "empty connection file (NetworkManager ignores it): sudo rm '$f'" ;;
    *) warn "not a connection file (editor/temp leftover?): $f" ;;
  esac
done
AP=$(nmcli -g 802-11-wireless.ssid connection show AccessPopup 2>/dev/null | tr -d '\r\n')
if [ -n "$AP" ]; then
  # Open on purpose: the e-ink's QR code says "no password". (The 6.2.1 image shipped with one by mistake.)
  if [ -n "$(nmcli -g 802-11-wireless-security.key-mgmt connection show AccessPopup 2>/dev/null)" ]; then
    nmcli connection modify AccessPopup remove 802-11-wireless-security 2>/dev/null
    if [ -n "$(nmcli -g 802-11-wireless-security.key-mgmt connection show AccessPopup 2>/dev/null)" ]; then
      warn "THE HOTSPOT STILL HAS A PASSWORD and it could not be removed -- do not clone this card yet"
    else
      ok "the hotspot had a password -- removed, anyone can join it"
    fi
  else
    ok "the hotspot has no password"
  fi
else
  warn "no working AccessPopup hotspot profile -- boxes away from known wifi will have no hotspot"
fi
# Each box names its own hotspot (webapp/README.md). That is an image change made by webapp/setup_hotspot.sh.
# The saved hotspot profile carries THIS master's hotspot name (mothbox-<master name>). Put the default back so
# a freshly flashed box does not advertise the master's name for its first minute; Scheduler.py renames it
# to the box's own name at every boot. (hotspot_ssid.txt itself is wiped with the other state/*.txt.)
if [ -n "$AP" ]; then
  CUR=$(nmcli -g 802-11-wireless.ssid connection show AccessPopup 2>/dev/null | tr -d '\r\n')
  if [ "$CUR" != "mothboxwifi" ]; then
    nmcli connection modify AccessPopup 802-11-wireless.ssid mothboxwifi 2>/dev/null \
      && ok "saved hotspot name reset from '$CUR' to the default 'mothboxwifi'" \
      || warn "could not reset the hotspot name (it is '$CUR'): sudo nmcli connection modify AccessPopup 802-11-wireless.ssid mothboxwifi"
  fi
fi
if grep -q "hotspot_ssid.txt" /usr/bin/accesspopup 2>/dev/null; then
  ok "accesspopup reads the per-box hotspot name"
else
  warn "every box would share one hotspot name -- run: sudo bash /home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh"
fi
if grep -q 'nmcli device wifi hotspot .*remove 802-11-wireless-security.*connection up' /usr/bin/accesspopup 2>/dev/null; then
  ok "accesspopup creates the hotspot without a password"
else
  warn "accesspopup would put the password back on the hotspot -- run: sudo bash /home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh"
fi
if [ -f /etc/NetworkManager/dnsmasq-shared.d/mothbox-portal.conf ]; then
  warn "old captive-portal DNS file present -- remove it: sudo bash /home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh"
fi

hdr "Boot partition (5d)"
EXPECTED="camera_settings.csv
camera_settings_editor.html
mothbox_settings.csv
mothbox_settings_editor.html
reference_boot_config.txt
system/controls/README.txt
system/controls/defaults/default_camera.txt
system/controls/safetygb.txt
system/controls/softwareversion.txt
system/version_and_legal.txt
timezone_list.txt"
# Known junk: macOS droppings, editor temp files, files older firmware wrote
# here before 6.0.2 moved them to $STATE, and three files retired in 6.0.2.
find "$FAT" -type f \( -name '.DS_Store' -o -name '._*' -o -name '*.tmp' \) -print -delete | sed 's/^/  removed /'
for f in system/controls/onlyflash.txt system/controls/defaults/default_backup_controls.txt \
         system/controls/defaults/default_settings.csv; do
  [ -f "$FAT/$f" ] && rm -f "$FAT/$f" && echo "  removed $FAT/$f (retired file)"
done
for f in "$FAT"/system/controls/*.txt; do
  case "$(basename "$f")" in
    README.txt|safetygb.txt|softwareversion.txt) ;;
    *) [ -f "$f" ] && rm -f "$f" && echo "  removed $f (generated control file, lives in $STATE now)" ;;
  esac
done
ACTUAL=$(cd "$FAT" && find . -type f | sed 's|^\./||' | sort)
EXTRA=$(comm -13 <(echo "$EXPECTED" | sort) <(echo "$ACTUAL"))
MISSING=$(comm -23 <(echo "$EXPECTED" | sort) <(echo "$ACTUAL"))
[ -n "$EXTRA" ]   && warn "unexpected files (left alone -- check them):" && echo "$EXTRA" | sed "s|^|         $FAT/|"
[ -n "$MISSING" ] && warn "missing files (re-rsync mothbox_custom_Unified):" && echo "$MISSING" | sed 's/^/         /'
[ -z "$EXTRA$MISSING" ] && ok "exactly the $(echo "$EXPECTED" | wc -l) shipped files"

hdr "Caches (4)"
journalctl --vacuum-size=50M >/dev/null 2>&1 && ok "journal trimmed to 50 MB"
apt-get clean && ok "apt cache cleared"

hdr "Default schedule (8)"
grep -E "^(weekday|hour|minute|runtime|photo_interval)," "$FAT/mothbox_settings.csv" | cut -d, -f1,2 | sed 's/^/  /'

hdr "Cloud upload"
# A box used to test the cloud upload has a server login in its settings. Every box
# flashed from this image would ship with it (plain text on the boot partition).
CLOUD_ON=$(grep -E "^cloud_upload," "$FAT/mothbox_settings.csv" | cut -d, -f2 | tr -d ' \r')
CLOUD_SECRETS=$(grep -E "^cloud_(url|user|password|api_key|api_secret)," "$FAT/mothbox_settings.csv" \
                | awk -F, '{gsub(/[ \r]/, "", $2); if ($2 != "") print $1}')
[ -f "$FAT/rclone.conf" ] && CLOUD_SECRETS="$CLOUD_SECRETS rclone.conf"
if [ -n "$CLOUD_SECRETS" ]; then
  warn "cloud login still in the settings (would ship to every box): $(echo $CLOUD_SECRETS)"
  warn "  re-rsync mothbox_custom_Unified to restore the empty defaults"
else
  ok "no cloud login in the settings (cloud_upload = ${CLOUD_ON:-<missing>})"
fi
rm -f "$STATE/cloud_confirmed.txt" "$STATE/cloud_status.json" "$STATE/rclone.conf"
ok "cloud upload ledger, status and the box's rclone.conf copy cleared"

hdr "Web app PIN and phone check (webapp/README.md)"
# A PIN set while testing would ship to every box, and a box's owner could not tell why the settings page asks for one.
WPIN=$(grep -E "^web_pin," "$FAT/mothbox_settings.csv" | tail -1 | cut -d, -f2 | tr -d ' \r')
if [ -n "$WPIN" ]; then
  warn "a web app PIN is set in the settings (would ship to every box). Clear the web_pin value, or re-rsync mothbox_custom_Unified"
else
  ok "no web app PIN in the settings (the default: off)"
fi
WCFG=$(grep -iE "^web_config," "$FAT/mothbox_settings.csv" | tail -1 | cut -d, -f2 | tr -d ' \r' | tr '[:lower:]' '[:upper:]')
case "${WCFG:-DEBUG}" in
  DEBUG) ok "WEB_CONFIG = ${WCFG:-DEBUG (not in the file: the default)}: the web app runs in Debug mode only" ;;
  OFF) warn "WEB_CONFIG = OFF ships to every box: no web app at all (fine if intended)" ;;
  DEBUG_HIPOWER) warn "WEB_CONFIG = DEBUG_HIPOWER ships to every box: the web app also runs in HI POWER, on whatever network a box joins" ;;
  *) warn "WEB_CONFIG = $WCFG is not OFF, DEBUG or DEBUG_HIPOWER -- boxes will treat it as DEBUG" ;;
esac

hdr "Low battery shutoff"
if grep -qiE "^bat_shutoff, *(true|1|yes|on) *," "$FAT/mothbox_settings.csv"; then
  warn "bat_shutoff is ON and would ship to every box -- it should be False (re-rsync mothbox_custom_Unified)"
else
  ok "off (the default)"
fi

hdr "Clock coin cell"
CELL=$(grep -E "^rtc_battery," "$FAT/mothbox_settings.csv" | cut -d, -f2 | tr -d ' \r')
echo "  rtc_battery = ${CELL:-<missing>}  (every box flashed from this image starts with this)"
if grep -qE "^[[:space:]]*dtparam=rtc_bbat_vchg" /boot/firmware/config.txt; then
  warn "config.txt still charges the coin cell at every boot (dtparam=rtc_bbat_vchg)."
  warn "Remove it -- the firmware turns charging on only for rtc_battery=rechargeable:"
  warn "  sudo sed -i 's/^dtparam=rtc_bbat_vchg=/#dtparam=rtc_bbat_vchg=/' /boot/firmware/config.txt"
else
  ok "config.txt does not charge the coin cell by itself"
fi

hdr "Network time"
# Testing the web app's Clock page means switching network time off (timedatectl set-ntp false), and that
# setting survives a reboot. Scheduler.py turns it back on at boot (autoSystemTime=True), but the image
# should not depend on that.
if [ "$(timedatectl show -p NTP --value 2>/dev/null)" = "yes" ]; then
  ok "network time is on"
else
  timedatectl set-ntp true 2>/dev/null && ok "network time was off (a clock test?) -- switched back on" \
    || warn "network time is off and could not be switched on: sudo timedatectl set-ntp true"
fi

hdr "config.txt and the rest (9)"
bash "$MB/scripts/setup_new_image.sh"

echo
echo "Done. Now:  sudo shutdown -h now   -- then clone the card."

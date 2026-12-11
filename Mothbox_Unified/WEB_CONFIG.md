# Settings from a phone (web config app)

Connect to the Mothbox from a phone or laptop and edit its two settings files in
a browser, without taking the SD card out.

## Using it

1. Put the box in **Debug**, **Party** or **HI POWER** mode. These are the modes
   that turn the wifi radio on (`configure_wifi_for_mode` in `Scheduler.py`). In
   **Active** mode the radio is off, so there is nothing to connect to.
2. Join the box's network (see "Which network?" below). The footer of the e-ink
   display shows `NetworkName 192.168.1.5`: that is the address to open.
3. Open `http://<that address>/`. The home page links to the **Mothbox settings**
   and **Camera settings** editors. Save writes straight to the box.
4. Camera settings are read again for the next photo. Mothbox settings are read
   when the box next starts up.

## Which network? (decision, Dec 2026)

The Pi has one wifi radio, so it is either a **client** of a wifi network or a
**hotspot** (the `AccessPopup` NetworkManager profile in the image), not both.

**Decision: wifi client first, hotspot as the fallback.** If a known network is
in range the box joins it; only if none is does the hotspot come up. The web app
listens on every interface (`wlan0`, and `eth0` if a cable is plugged in), so it
works whichever way the box is connected. The e-ink footer shows whichever
address the box actually has (wired first, then wifi/hotspot).

Why: the box needs the internet when it can get it (network time, HI POWER cloud
upload), and a box in the field with no known network falls back to the hotspot
anyway, which is where phone editing matters most.

What it costs: a person standing next to a box that is already on a known network
cannot use the hotspot. They reach the box over that network instead, at the
address on the display (or `mothbox.local`, where mDNS works). Some networks
block device-to-device traffic ("client isolation") and then this fails.

**This is meant to be revisited after testing with users.** Nothing in the code
depends on which role `wlan0` has -- `net_info.py` reads what NetworkManager
reports. To change the priority you only change the NetworkManager side:

- *Hotspot first:* give the `AccessPopup` profile a higher
  `connection.autoconnect-priority` than the saved networks, or have
  `configure_wifi_for_mode()` bring the hotspot up explicitly in Debug.
- *By mode* (e.g. hotspot in Debug/Party, client in HI POWER): do the same in
  `configure_wifi_for_mode()`.
- *A `wifi_priority` setting* (`client` / `hotspot` / `auto`) in
  `mothbox_settings.csv`, read in the same place.
- *A time window or button* for the hotspot, or a second USB wifi radio, were also
  considered and not built.

> **Not verified from this repo:** the hotspot itself (AccessPopup and its boot
> service) lives in the OS image. The "client first" behaviour is what AccessPopup
> is designed to do; confirm on a real box with
> `nmcli connection show AccessPopup` and `systemctl list-units | grep -i access`.

## Other decisions

- **No web login.** Access is controlled by the hotspot / network password.
  Because the settings file holds plaintext secrets (`wifipass`, `cloud_password`,
  `cloud_api_key`, `cloud_api_secret`), the server **hides them**: GET shows
  `********`, and saving a file that still has `********` keeps the stored value.
  Anyone on the network can still *change* settings. A PIN could be added later.
- **Started by `Scheduler.py`**, detached, in Debug, Party and HI POWER only. No
  systemd unit and no image change. It ends when the box powers off or reboots.
- **Python standard library only** (`web_config.py`): the box is offline in the
  field, so there is nothing to install.
- **E-ink:** only the footer row changed (network text replaces the GPS text while
  the web app is running). Every other row is in use. A QR code will need its own
  screen (`render_network()`, not built yet).

## How saving is kept safe

The settings live on the FAT boot partition, where rewriting files during power
cuts corrupted boxes in Oct 2026 (see `mothbox_paths.py`). So the server writes
**only when someone presses Save**, and then:

1. refuses the file if the header is not `SETTING,VALUE,DETAILS`, the file is empty
   or over 256 KB, a camera value that `TakePhoto` casts to a number is not one
   (otherwise `TakePhoto` would "repair" the file by restoring defaults), or the
   timezone is not in `timezone_list.txt`;
2. copies the old file to `/var/lib/mothbox/state/web_backup/<name>.prev` (one deep);
3. writes `<file>.tmp`, `fsync`, `os.replace`, then `os.sync()`.

Only these paths are served: `/`, the two editor pages and the two CSVs.

**Known limitation:** `Scheduler.py` also rewrites `mothbox_settings.csv` itself
(wifi provisioning, `autoSystemTime`). A save at that same moment could lose one of
the two updates. The replace is atomic, so the file is never half-written.

## Files

| File | Role |
|---|---|
| `web_config.py` | the web server |
| `net_info.py` | finds the box's addresses (display footer, home page); `--watch` refreshes the display when the address changes |
| `Scheduler.py` | `start_web_config()`, `wait_for_address()` before the boot display |
| `UpdateDisplay.py`, `display_render.py` | footer text |
| `../mothbox_custom_Unified/*_editor.html` | the editors; saving over http shows the server's reason when it refuses a file |
| `tests/test_web_config.py`, `tests/test_net_info.py` | tests |

Logs: `/home/pi/Desktop/Mothbox/logs/web_config_log.txt`. By hand on a dev machine:
`python3 web_config.py --port 8080 --dir ../mothbox_custom_Unified --state-dir /tmp/mbstate`.

## Later

Box status screen, photo browser, QR code on the e-ink display, optional PIN,
optional `wifi_priority` setting.

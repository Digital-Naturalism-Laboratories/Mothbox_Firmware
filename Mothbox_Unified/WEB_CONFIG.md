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
5. Optional: open **Web app PIN** on the home page to protect it (see below).

**On the hotspot** (what the image ships with): the network is called
**`mothboxwifi`**, it is **open (no password)**, and the box is at
**`http://192.168.50.5/`**. (`AccessPopup` is only the internal profile name.)

**No hotspot while a saved network is in range.** The box joins any saved wifi it
can see (the image ships several), and only raises the hotspot when it finds none.
If you do not see `mothboxwifi`, look at the e-ink footer: it shows the network the
box is on and its address. To test the hotspot, go out of range of saved networks,
or on the box run `sudo accesspopup -a` (force the hotspot; `sudo accesspopup`
returns to normal). The hotspot appears at the next 2-minute check, so allow up to 2
minutes after boot. In **Active** mode the radio is off, so there is none.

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

- **Access: an optional PIN, off by default.** The hotspot is an *open* network (the
  `accesspopup` script strips its password) and the box also joins shared wifi, so
  without a PIN anyone who can reach the box can change its settings. Open
  **Web app PIN** on the home page to set one (4-8 digits, so a phone's number pad
  works); change it or turn it off (leave the new PIN blank) on the same page.
  - With a PIN set, every page asks for it first. A sign-in lasts 12 hours, is held in
    the server's memory (a restart signs everyone out), and uses an HttpOnly,
    SameSite=Strict cookie. **5 wrong PINs lock all sign-ins for a minute.**
  - Changing the PIN asks for the current one and signs every other phone out.
  - It is stored as the `web_pin` row of `mothbox_settings.csv` (plain text, like the
    other secrets). **Forgotten PIN: put the SD card in a computer and clear that
    value.** It takes effect immediately, no restart.
  - The settings editor never shows or changes it: saving a settings file always keeps
    the stored PIN (even from "Stock settings").
  - Not protected: the connection itself is plain http. Anyone who can sniff the
    network traffic could read a PIN or settings as they are sent. The PIN stops
    casual access, not a determined attacker on the same network.
- **Secrets are hidden.** The settings file holds plaintext secrets (`wifipass`,
  `cloud_password`, `cloud_api_key`, `cloud_api_secret`, `web_pin`), so GET shows
  `********`, and saving a file that still has `********` keeps the stored value.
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

## Known behaviour to watch on real phones

- **A phone can be dropped briefly on the hotspot.** While the hotspot is up and the box
  has saved networks, AccessPopup scans for them every 2 minutes (`iw ... scan ap-force`),
  which can interrupt connected clients. The editors now say so ("Lost the connection --
  nothing was saved") and keep your changes on the page instead of downloading a file.
- **The hotspot has no internet.** Phones may ask to switch networks or drop the
  connection; keep it. Captive-portal pop-ups are not handled.
- If a known network comes into range the box leaves the hotspot for it (and the address changes).
  The display footer updates.

## Testing on phones (checklist)

1. Out of range of saved wifi (or `sudo accesspopup -a`), Debug mode: `mothboxwifi` appears.
2. Join it, open `http://192.168.50.5/` (the footer shows the address too).
3. Open both editors, change a value, Save: the status line says it saved. Reload to confirm.
4. Set a PIN on the **Web app PIN** page. Open the home page from a second phone: it asks for the PIN.
5. Try a wrong PIN five times: sign-ins pause for a minute.
6. Turn wifi off and on on the phone mid-edit, Save: expect the "lost the connection" message.
7. Clear `web_pin` on the SD card (or leave the PIN blank on the PIN page) to turn it off again.

## Later

Box status screen, photo browser, QR code on the e-ink display (the open hotspot name
and address are fixed, so a QR code can carry both), optional `wifi_priority` setting,
a password on the hotspot itself (the `accesspopup` script removes it by design).

# Settings from a phone (web config app)

Connect to the Mothbox from a phone or laptop and edit its two settings files in
a browser, without taking the SD card out.

## For the image maintainer (what to do when this is merged)

**Two things live outside this repository and must be done on the image master, once.** Everything else is
ordinary firmware (Python standard library only: no new packages, no systemd units, no firewall changes).

| Outside-the-repo change | Why | Done by |
|---|---|---|
| `/usr/bin/accesspopup`: the `ap_ssid=` line reads `/var/lib/mothbox/state/hotspot_ssid.txt` | every box names its own hotspot `mothbox-<box name>` (workshops) | `webapp/setup_hotspot.sh` |
| `/etc/NetworkManager/dnsmasq-shared.d/mothbox-portal.conf` (`address=/#/192.168.50.5`) | phones' "is there internet?" check reaches the box, so Android does not flip Chrome to mobile data | `webapp/setup_hotspot.sh` |

**Steps, in order** (also step 11 of `zzzz_NewImageChecklist.txt`):

1. **Deploy as usual** (README, "Deploying to a box"). New firmware files: the whole `webapp/` folder (server, page data, `setup_hotspot.sh`, this README, tests) and
   `net_info.py` (shared with the e-ink display, so it stays at the top level). The
   `mothbox_custom` folder gets the two updated `*_editor.html` files and two new rows in `mothbox_settings.csv`
   (`web_pin` blank = no PIN, `web_portal` = `redirect`). A box already in the field whose settings file lacks those rows
   needs nothing: the defaults are the same (the PIN page adds its row when someone sets a PIN).
2. **On the master, once:** `sudo bash /home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh`, then reboot. It is safe to run
   again, keeps the original as `/usr/bin/accesspopup.orig`, and checks the DNS file with `dnsmasq --test`.
   **Run it again if AccessPopup is ever reinstalled or upgraded** (the installer overwrites the patched line).
3. **Check:** `bash /home/pi/Desktop/Mothbox/scripts/setup_new_image.sh` (section 6 must show no WARN or FAIL), then a phone
   test (below). From a laptop on the hotspot, `nslookup example.com 192.168.50.5` should answer `192.168.50.5`.
4. **Prepare the image** with `scripts/prepare_image.sh` as before. It now also resets the saved hotspot name to
   `mothboxwifi`, warns if a `web_pin` was left set, and (like all per-box state) wipes `hotspot_ssid.txt`.
5. **Release:** bump the version files (checklist step 2), and turn the README "Unreleased" changelog heading into the
   version number.
6. **After flashing a box:** its hotspot shows the default `mothboxwifi` for the first minute, then renames itself to
   `mothbox-<name on the e-ink display>`. With several boxes powered on, each must show its own.

**If something is wrong**

| Symptom | Likely cause and fix |
|---|---|
| No hotspot at all | A saved wifi network is in range (the box joins it instead; the footer shows which). Go out of range, or `sudo accesspopup -a`. Radio is off in Active mode. |
| Hotspot works but phones say "no internet" and Chrome shows `ERR_NETWORK_CHANGED` | The DNS file is missing (`setup_new_image.sh` warns), or `web_portal` is `off`. |
| Hotspot appears but phones get no address | The DNS file may be rejected: `sudo rm /etc/NetworkManager/dnsmasq-shared.d/mothbox-portal.conf`, restart the hotspot, and tell the developers. |
| Every box has the same hotspot name | `accesspopup` is not patched: run `setup_hotspot.sh`. |
| A browser hangs, then "unable to connect" (Android 17) | Phone permission, see "A browser hangs" below. Not a box fault. |

**Decisions left open for the maintainer** (all can be changed without touching the image):

- `web_portal` ships as `redirect`. `internet` also worked on the one phone tested; compare on more phones before
  changing the default (pros and cons are in the "Hotspot name per box" section).
- The hotspot is **open** (no WPA password): the `accesspopup` script removes the password on purpose. The optional PIN
  protects the web app, not the network. A WPA hotspot would need that script changed and the display/QR code to show a password.
- The PIN is plain text on the boot partition and travels over plain http. It stops casual access only.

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

**On the hotspot:** the network is called **`mothbox-<box name>`** (the box name is the
one on the e-ink display, e.g. `mothbox-nastyMara`, so many boxes at a workshop can be
told apart), it is **open (no password)**, and the box is at **`http://192.168.50.5/`**.
(`AccessPopup` is only the internal profile name.) A box with no name yet, or an image
without the one-time setup below, shows the old shared name `mothboxwifi`.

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

Everything for the web app is in `Mothbox_Unified/webapp/`, except `net_info.py` (the e-ink display uses it too)
and the small hooks listed below.

| File | Role |
|---|---|
| `webapp/web_config.py` | the web server and its pages (home, PIN, status, photos, logs); the file `Scheduler.py` launches |
| `webapp/box_status.py` | the Status page's data: the e-ink screen's facts (same files, same `display_render` formatting) plus uptime, CPU temperature, last photo; slow reads cached |
| `webapp/photo_browser.py` | the Photos pages' data: nights from `photos/` and `photos_backedup/`, cached thumbnails (200 px) and previews (1600 px) in `/var/lib/mothbox/state/thumbs/` |
| `webapp/log_browser.py` | the Logs pages' data: lists `/home/pi/Desktop/Mothbox/logs/` (whatever files are there) and reads only the end of one (default 100 KB, "show earlier" up to 3.2 MB); whole files are downloaded in chunks. Logs are not scrubbed, so the PIN is what protects them |
| `webapp/take_test_photo.py` | the Test photo page's job: runs the normal `TakePhoto.py` as its own process, **Debug mode only**, one at a time; see "Test photo" below |
| `webapp/setup_hotspot.sh` | one-time image setup: per-box hotspot name, hotspot DNS for the captive portal |
| `webapp/tests/` | `test_web_config.py`, `test_box_status.py`, `test_photo_browser.py`, `test_log_browser.py`, `test_take_test_photo.py` (run each with `python3 webapp/tests/<name>.py`) |
| `net_info.py` | finds the box's addresses (display footer, home page); names the hotspot after the box; `--watch` refreshes the display when the address changes. Tested by `tests/test_net_info.py` |
| `Scheduler.py` | `start_web_config()`, `wait_for_address()` before the boot display |
| `UpdateDisplay.py`, `display_render.py` | footer text |
| `../mothbox_custom_Unified/*_editor.html` | the editors; saving over http shows the server's reason when it refuses a file |

Logs: `/home/pi/Desktop/Mothbox/logs/web_config_log.txt`. By hand on a dev machine:
`python3 webapp/web_config.py --port 8080 --dir ../mothbox_custom_Unified --state-dir /tmp/mbstate`.

## Test photo (decision, Dec 2026)

The Test photo page takes one photo with the normal `TakePhoto.py` and shows it, with a link to the full size in
the Photos pages. **`TakePhoto.py` is not changed.** That works because the page is **Debug mode only**:

- In Debug, cron is off (`DebugMode.py`), so nothing else starts `TakePhoto.py`, and the session state `debug`
  is already accepted by it. Its own single-instance lock is the second safety net. Party mode writes the same
  session state but loops the lights, so the page checks `mode.txt` (must be `DEBUG`), not just the state. In every
  other mode the page explains that and shows no button.
- **The lights come on first (found on a real box, Dec 2026).** Run alone from the dark Debug state, `TakePhoto.py`
  switches the 12 V rail, the UV and the flash on from cold while the camera starts, and the Pi lost power about
  a second later (SSH dropped at "!!! Autofocusing !!!", or at the first pseudo-global step, right where the rail
  is switched on). Powered by a TalentCell 12 V battery (PB120B1); Active sessions on the same battery are fine.
  Tested by hand: `Attract_On.py`, wait 3 s, `TakePhoto.py` worked; `TakePhoto.py` alone failed, and so did
  raising only the rail first (`Flash_On.py`, 1 s, `Flash_Off.py`). So the job runs `Attract_On.py`, waits
  `PRIME_WAIT_S` (3 s), and only then starts `TakePhoto.py`: the state an Active session is in when its photos
  happen (cron's `Attract_On.py` runs first). The cause is not proven (a start-up surge tripping the battery's
  protection is the guess), so if a different supply still browns out, the fix belongs in `mothbox_hw.py`
  (switch the rail, UV and flash on one after another, before the camera opens).
- **Priming does not remove the risk, it only moves it (later finding).** Repeating the hand test, `Attract_On.py`
  alone (camera idle) browned the Pi out in 2 of 3 runs, before it printed "Attract Lights On", and in the third run
  everything worked. So the intermittent power cut comes from switching the lights on (`attract_on()` raises the
  12 V rail, then drives all five UV channels in one `pinctrl` call), not from the camera. Active sessions use the
  same call at their start. Not fixed here (it is shared hardware code): candidates are a staged switch-on in
  `mothbox_hw.attract_on()` (rail first, then the channels one at a time with short pauses) and a supply with more
  headroom for the start-up surge. To compare, repeat each variant several times (every failure is a reboot).
- `TakePhoto.py` skips a photo that is "not due" (`photo_interval` above 1 and a recent `last_photo_time.txt`).
  The page sets that stamp to 0 for the run and **puts it back afterwards** (or removes it if there was none).
- **Every test photo re-calibrates** (focus and exposure), so users can adjust the box or target in the field and check
  again. The page writes `lastcalibration=0` to `lastcalibration.txt` before launching `TakePhoto.py`, which then sees
  a calibration as overdue. It is written as 0, not deleted, because `TakePhoto.py` falls back to the old copy on the
  boot partition when the state file is missing. If `TakePhoto.py` calibrated, its fresh time is kept; otherwise the old
  value is put back. If `AutoCalibration` is 0 in `camera_settings.csv` the file is not touched, and the page says the
  saved focus is kept.
- `TakePhoto.py` leaves the Mothbeams (UV) on after a photo (it turns only the flash off). Debug mode keeps the
  lights dark, so `Attract_Off.py` and `Flash_Off.py` run when the job ends, whatever the outcome.
- A photo can take minutes (the first one after boot calibrates the camera, and the script restarts itself), so the
  button starts a job and the page refreshes every 3 s (no JavaScript, so it also works in a phone's sign-in sheet).
  The job is stopped after 300 s. Its output is kept in `logs/TestPhoto_log.txt` (visible in the Logs pages).
- The result is the image files that appeared in `photos/`. `TakePhoto.py` exits quietly when it skips a photo
  (no space, camera busy), so no new file means a failure, shown with the reason or the end of the log.

Not done on purpose: test photos in HI POWER between windows or while Active. They would need `TakePhoto.py`
and `session.py` changes (the `--test` flag tried on the branch `notworking-takephoto-screen`).
If setting the stamp to 0 ever proves unreliable on a real box, the fallback is a one-line change in `TakePhoto.py`.

## Hotspot name per box, and the phone's "no internet" check

Two things in the OS image cannot be changed from this repo, so
**`webapp/setup_hotspot.sh` is run once on the image master** (`sudo bash
/home/pi/Desktop/Mothbox/webapp/setup_hotspot.sh`; safe to repeat;
`scripts/prepare_image.sh` warns if it was never run):

1. **Per-box hotspot name.** `Scheduler.py` writes `mothbox-<box name>` to
   `/var/lib/mothbox/state/hotspot_ssid.txt` and changes the saved hotspot profile
   (`net_info.apply_hotspot_name`; accents and symbols dropped, 32 characters at most).
   The script makes `/usr/bin/accesspopup` read that file, so a profile it has to recreate
   keeps the name too. Rename the box and the hotspot is renamed at the next boot (a hotspot
   that is up restarts once).
2. **Hotspot DNS that points every name at the box**
   (`/etc/NetworkManager/dnsmasq-shared.d/mothbox-portal.conf`). Without it a phone's
   "is there internet?" check never reaches the box.

**Why:** Android tests each wifi network for internet. The hotspot has none, so Android says
"no internet" and, with mobile data on, may move Chrome to mobile data in the middle of a page
(`ERR_NETWORK_CHANGED`). Confirmed on a real phone: it works with mobile data off.

**What the box does about it** (the `web_portal` setting in `mothbox_settings.csv`, shown under
"Other settings" in the editor):

| `web_portal` | Answer to the phone's check | Result |
|---|---|---|
| `redirect` (default) | "sign in to network", pointing at the app | Android shows **Sign in to network**; tapping it opens the app. The network then counts as usable. |
| `internet` | "yes, there is internet" | The phone just stays connected and Chrome works as normal. Experimental: Android also checks over https, which the box cannot answer, so some versions may show "limited connection". |
| `off` | nothing special | The old behaviour: turn mobile data off on the phone. |

Phones' checks are answered before the PIN, so there is no sign-in loop. Try `redirect`
first; if the sign-in sheet is awkward, try `internet`.

**Without any of this**, the phone-side workarounds still work: turn mobile data off while
using the box, or answer "Stay connected" to the no-internet prompt (Android remembers it
per network name, so with a different name per box the prompt comes once per box).

## Known behaviour to watch on real phones

- **A phone can be dropped briefly on the hotspot.** While the hotspot is up and the box
  has saved networks, AccessPopup scans for them every 2 minutes (`iw ... scan ap-force`),
  which can interrupt connected clients. The editors now say so ("Lost the connection --
  nothing was saved") and keep your changes on the page instead of downloading a file.
- **The hotspot has no internet.** Phones may ask to switch networks or drop the
  connection; keep it. See the captive-portal section above for the fix.
- If a known network comes into range the box leaves the hotspot for it (and the address changes).
  The display footer updates.

## A browser hangs, then "unable to connect" (Android 17)

Android 17 blocks connections to local addresses (like the box's `192.168.50.5`) by default for apps
that target Android 17, until the user grants a **Nearby devices / Local network** permission
(`ACCESS_LOCAL_NETWORK`; [Android docs](https://developer.android.com/privacy-and-security/local-network-permission)).
A blocked connection simply times out, which looks exactly like the box not answering, and the
box's log shows nothing from that browser. Apps that target older Android versions are not affected, so
one browser can work while another on the same phone fails. Firefox for Android added the permission in
version 155 ([Mozilla bug 2044968](https://bugzilla.mozilla.org/show_bug.cgi?id=2044968)); it also has its own
site setting, "Local network devices"
([Mozilla help](https://support.mozilla.org/en-US/kb/control-personal-device-local-network-permissions-firefox-android)).

Check: Android Settings > Apps > the browser > Permissions > **Nearby devices** (Allow), and in Firefox
Settings > Site settings > Local network devices. A control test that does not involve the Mothbox: open the
router's admin page (e.g. `http://192.168.1.1/`) in the same browser on home wifi; if that hangs too, it is the
phone, not the box. (Status: found while testing an Android 17 phone with Firefox 162, where Chrome
worked and Firefox hung; whether this permission is the cause there was still being confirmed.)

## Testing on phones (checklist)

0. Once per image: `sudo bash webapp/setup_hotspot.sh`, reboot.
1. Out of range of saved wifi (or `sudo accesspopup -a`), Debug mode: `mothbox-<name>` appears
   (the name on the e-ink display). With two boxes on at once, each shows its own.
2. Join it, with mobile data ON. Android should offer **Sign in to network** (`web_portal` =
   `redirect`); tap it and the app opens. Then try the same in Chrome at `http://192.168.50.5/`.
3. Open both editors, change a value, Save: the status line says it saved. Reload to confirm.
4. Set a PIN on the **Web app PIN** page. Open the home page from a second phone: it asks for the PIN.
5. Try a wrong PIN five times: sign-ins pause for a minute.
6. Turn wifi off and on on the phone mid-edit, Save: expect the "lost the connection" message.
7. Open **Box status**: it should match the e-ink screen (mode, next wake, battery, storage, alerts). Unplug the camera and wait for the refresh: a red CAMERA DISCONNECTED bar appears.
8. Open **Photos**: nights are listed newest first; open one, thumbnails appear as you scroll; tap one for the preview, then **Download full size** and check the file arrives on the phone.
9. Open **Logs**: the files are listed, most recently written first; open `Scheduler_log.txt` (newest lines at the bottom), use **Show earlier lines**, and **Download** one to the phone.
10. In **Debug mode** open **Test photo**, read the warning and press the button. The UV should come on a few seconds first, then the flash fires, and everything goes off again, the page shows the photo, and **Open it to see or download the full size** works. Press the button twice quickly: the second press must not start another. Every test photo re-focuses first, so note how long it takes; with `AutoCalibration` set to 0 in the camera settings it must skip that and the page must say so. With `photo_interval` above 1 and a photo taken a moment ago it must still take the photo, and `last_photo_time.txt` must have its old value afterwards. In Active, HI POWER or Party the page must say it only works in Debug mode.
11. Clear `web_pin` on the SD card (or leave the PIN blank on the PIN page) to turn it off again.

## Later

Test photo outside Debug mode (see above), QR code on the e-ink display (the open hotspot name
and address are fixed, so a QR code can carry both), optional `wifi_priority` setting,
a password on the hotspot itself (the `accesspopup` script removes it by design).

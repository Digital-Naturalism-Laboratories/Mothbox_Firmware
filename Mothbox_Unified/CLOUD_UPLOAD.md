# Cloud upload

A Mothbox can upload its new photos to a server as a second backup, next to the USB drive. It uses [rclone](https://rclone.org), so any service rclone supports works: a Hetzner Storage Box, any SFTP/FTP/WebDAV server, S3 and S3-compatible storage, Google Drive, Dropbox, OneDrive, Nextcloud and more. The box does not need to be reachable from outside; no VPN, Tailscale or SSH keys.

The code is `Cloud_Backup.py`. `Backup_Files.py` starts it in the background.

## What happens to the photos

The cloud follows the same rule as the USB backup:

1. **New photos stay in `photos/`** until every backup that is switched on has them:
   - the USB drive, when one is plugged in;
   - the server, when cloud upload is on.

   An upload counts only once rclone has **checked** that the file arrived.
2. **Then they move to `photos_backedup/`**, which keeps them as long as possible.
3. **When the SD card runs low** (`safetygb`), the oldest nights in `photos_backedup/` are deleted to keep the box going. Everything there is confirmed on the USB drive or the server. `photos/` is never deleted from.
4. **If the SD card is low while a backup lags behind**, one confirmed copy is enough for a photo to move. That covers no internet for days, or a full USB drive. The box keeps running rather than filling up.

A box **without a USB drive** can therefore run on cloud upload alone: the server is its backup, and `photos_backedup/` is cleared as the card fills.

**To clear photos sooner,** set `cloud_delete_after_upload` to `True`. A photo is then deleted from `photos/` instead of moving to `photos_backedup/`, by the same rule: the server is confirmed to have it, and so does the USB drive when one is plugged in. Without a USB drive, the server then has the only copy, so test the upload first. Photos already in `photos_backedup/` are left alone until the card runs low.

## When it uploads

Two settings decide: `cloud_upload` says in which modes, and `cloud_when` says how often.

| `cloud_upload` | Uploads in | WiFi | Sleeps between windows |
|---|---|---|---|
| `off` (default) | no mode | | |
| `hi_power` | HI POWER only | on | no |
| `active_wired` | Active **with a network cable**, and also HI POWER | off in Active | yes, in Active |

| `cloud_when` | Uploads |
|---|---|
| `each_photo` | each photo, right after it is taken |
| `batch_anytime` | what is waiting, every `cloud_interval` minutes, also during capture windows |
| `batch_after_window` (default) | what is waiting, when a window ends, then every `cloud_interval` minutes until the next one opens |

**`active_wired` does not work with `batch_after_window`,** because in Active the box powers off after the window. The box then uses `each_photo` instead, and the log says so. The settings editor doesn't offer the pair.

The original values still work: `True` means `hi_power` and `False` means `off`; `anytime` means `batch_anytime` and `between_windows` means `batch_after_window`.

**Which to choose:**
- **Solar or battery, on a wired network:** `active_wired`. Add `each_photo` for a live view.
- **Mains power, on WiFi:** `hi_power` with `batch_after_window`. It keeps uploads away from the camera's memory on a 1 GB Pi, and uploads by day when there is solar power. If the schedule never leaves a gap, use `batch_anytime`.

HI POWER is the HI switch on a Pro, or `hi_power_always` set to `True`. That turns HI POWER on whenever the Active switch is on, which is how a Mothbox DIY (no HI switch) gets it. The box never sleeps, so it uses much more battery.

### Each photo
- **`TakePhoto.py` starts the upload** when it has saved a photo. `cloud_interval` is not used.
- **Offline, photos wait** in `photos/`, also while the box is off. The next photo tries again, and cron does every 5 minutes, so the box catches up by itself.
- **Newest first:** it sends the newest 4 photos together, looks again, and so on. During a backlog, a new photo only waits for the few already on their way.
- **The logs and `status_<name>.json`** go up once an hour and, in Active, at the end of each window.

### In batches
- **`cloud_interval` minutes** (default 60) must have passed since the last try.
- **In HI POWER** a batch is one long upload. With `batch_after_window`, one still running when a window opens is stopped and carries on next time.
- **In Active** a batch goes newest first, 4 at a time, because the box may power off partway.

### In Active, with either
- **Before the box powers off** it uploads for up to 4 more minutes, with the lights off. The rest carries on in the next window.
- **With no cable plugged in,** it does nothing, so no power is wasted.

### On a 1 GB Pi
The camera needs most of the memory. While a window is open, photos go one at a time. With `each_photo`, and with batches in Active, the upload also waits for a photo in progress before it starts one. On every box, if memory does run out, Linux stops the upload and not the camera; the photo is uploaded later.

The box needs internet: a network cable, or in HI POWER a WiFi network it knows (`wifissid`/`wifipass`) or a phone hotspot.

## Settings (mothbox_settings.csv, or the settings editor)

| Setting | What it is |
|---|---|
| `cloud_upload` | In which modes: `off`, `hi_power` or `active_wired`. |
| `cloud_when` | How often: `each_photo`, `batch_anytime` or `batch_after_window`. |
| `cloud_interval` | Batches only: minutes between tries, 10–1440. |
| `cloud_delete_after_upload` | `True`: delete photos from the SD card once they are safely uploaded. |
| `hi_power_always` | `True`: Active runs as HI POWER. |
| `cloud_service` | `sftp`, `ftps`, `ftp`, `webdav`, `s3`, or `rclone_conf`. |
| `cloud_url` | The server:<br>• sftp, ftps, ftp: the host name; a port can go on the end, as in `host:23`.<br>• webdav: the full `https://` address.<br>• s3: the endpoint, blank for AWS. |
| `cloud_bucket` | The folder on the server.<br>• s3: `bucket/folder`.<br>• rclone_conf: optionally `remote:folder`. |
| `cloud_user`, `cloud_password` | Login for sftp, ftps, ftp and webdav. |
| `cloud_api_key`, `cloud_api_secret`, `cloud_region` | S3 only. |
| `cloud_bwlimit` | Optional speed limit, e.g. `2M` (MB/s). |

On the server, the layout matches the USB drive:
- `<folder>/photos_backup_<name>/<night>/…`
- `<folder>/logs_<name>/`
- `<folder>/status_<name>.json`: last upload, photos still waiting, free space, software version. It is updated on every batch in HI POWER, and otherwise hourly, so you can see from home that a box is alive.

**Anyone holding the SD card can read these settings, password included.** For storage like a Hetzner Storage Box, give each box (or project) its own sub-account restricted to one folder, so a stolen box can't reach your other data. Prefer SFTP or FTPS: plain FTP sends the password and photos unencrypted.

## Recipe: Hetzner Storage Box

1. **In Hetzner's console,** create a **sub-account** for the box or project:
   - restrict it to one folder;
   - turn on SSH support (for SFTP) or external reachability;
   - note its user name (`uXXXXX-subN`), its password, and the host name Hetzner shows for it.
2. **In the settings editor:**
   - **Where to upload** and **When to upload:** see [above](#when-it-uploads).
   - **How to connect:** SFTP.
   - **Server:** that host name.
   - **User name and password:** the sub-account's.
   - **Folder:** optional; it is relative to the sub-account's folder.
3. **Test it** with the box on WiFi (Debug mode is fine):
   ```
   python3 /home/pi/Desktop/Mothbox/Cloud_Backup.py --test
   ```
   It writes `mothbox_test_<name>.txt` to the folder and says `TEST OK`.
4. **Run it.** For `hi_power`, turn the HI switch on (Pro), or set "HI POWER always on" (DIY). For `active_wired`, plug in a network cable and use Active. The upload log is `logs/Cloud_log.txt`.

Hetzner also offers FTPS (`ftps`) and WebDAV (`webdav`, address `https://uXXXXX-subN.your-storagebox.de`). Plain FTP works too, but it is unencrypted.

## Recipe: Hetzner Object Storage (S3)

1. **In Hetzner's console,** create the bucket, and an access key and secret. **A key can reach every bucket in its Hetzner project** unless a bucket policy stops it, and it is plain text on the SD card. So give the boxes a project of their own.
2. **In the settings editor:**
   - **Where to upload** and **When to upload:** see [above](#when-it-uploads).
   - **How to connect:** S3.
   - **Endpoint:** the bucket's location, e.g. `https://fsn1.your-objectstorage.com`.
   - **Region:** the same location, e.g. `fsn1`.
   - **Bucket and folder:** `bucket/folder`. The bucket must exist.
   - **Access key and secret:** the ones from step 1.
3. **Test it** with `--test`, as above.

S3 refuses uploads from a box whose clock is more than about 15 minutes off. Online, the box corrects its clock from the network.

## Recipe: Google Drive, Dropbox, OneDrive, anything else (rclone.conf)

These services log in through a browser, which the box can't do. Make the login on your computer instead:

1. **Install rclone on your computer** and run `rclone config`. Make a remote for the service, e.g. one named `gdrive`.
2. **Copy the config file to the SD card.** `rclone config file` shows where it is. Copy that `rclone.conf` next to `mothbox_settings.csv`.
3. **Set the connection:** How to connect = `rclone_conf`. Folder = `moths` (uses the first remote in the file) or `gdrive:moths` (names it).
4. **Test** with `--test` as above.

The box keeps its own copy of `rclone.conf` in `/var/lib/mothbox/state/`, because rclone rewrites the file when it refreshes a login. That write must not happen on the boot partition. A newer `rclone.conf` on the card replaces the box's copy.

## Installing rclone

`setup_new_image.sh` warns if rclone is missing. Without rclone the box carries on as before, and the log says cloud upload is skipped. To add it, with internet:

```
sudo apt install -y rclone
```

Put it in the next golden image so new boxes have it.

## What has and hasn't been tested

- **Not yet tested on a real box: `active_wired`, `each_photo`, `cloud_delete_after_upload`, and S3.** They pass the tests below, which use a stand-in server on a computer. Before relying on them, run a whole window on a real box, **above all on a 1 GB Pi**, and see that every photo is taken (`dmesg` shows no `TakePhoto.py` killed).
- **Tested:** `tests/test_cloud_backup.py` covers:
  - the photo rule;
  - reading the settings;
  - building the rclone connection;
  - the ledger of confirmed photos;
  - moving photos, deleting them and freeing space;
  - every pair of `cloud_upload` and `cloud_when`;
  - uploading in rounds: newest first, catching up, stopping before power-off, and 1 GB Pis.
- **Tested:** the Scheduler dry run covers `hi_power_always` on a box with no HI switch: it never powers off, and only the Active switch ends it.
- **Tested on a real Pi and Hetzner, Nov 30 2026** (6.1.4, a Pro in HI POWER, SFTP to a sub-account on port 22):
  - `--test` wrote the test file;
  - a 10-minute window: photos stayed in `photos/` after the USB backup, the upload started when the window ended, all 7 were confirmed and moved to `photos_backedup/`;
  - `status_<name>.json` and `logs_<name>/` appeared on the server;
- **Hetzner SFTP checks sizes only.** rclone can't run a checksum on Hetzner over SFTP, on port 22 or 23 (tested both). It logs `ERROR : No common hash found` -- harmless -- and confirms each photo by name and size. Both ports work for uploading.

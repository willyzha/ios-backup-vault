# iphone-backup-worker

Automated encrypted iPhone/iPad backup, zero-stored-password native Messages viewer, Restic snapshot time-travel, and guided USB restoration worker designed for Unraid (`ditto`).

## Features

- **Zero-stored-password security model**: iOS backup passwords are **never** stored on disk and unencrypted `imessage-archive/` folders are no longer generated automatically during backups. On startup, the server removes any legacy `/config/secrets/*.pass` files (always preserving `restic.pass`) and legacy `<device>/imessage-archive*` directories.
- **Encrypted restorable iOS backups** via `pymobiledevice3 backup2` over job-scoped Wi-Fi RemotePairing tunnels (torn down cleanly after every job so Unraid S3 sleep/resume leaves no stale sockets).
- **Native Messages Viewer & Search** (Web UI **Messages** tab): unlocks `latest` or sparse Restic snapshots into an ephemeral `0700` session (30-min idle auto-lock + manual Lock), decodes `attributedBody`, resolves contacts from `AddressBook.sqlitedb`, lazily decrypts attachments in RAM with on-the-fly HEIC→JPEG transcoding, and offers an on-demand **Export HTML (.zip)** download.
- **Restic Snapshot Time-Travel & Guided USB Restore** (Web UI **Restore** tab): deduplicated local snapshots (`--keep-daily 7 --keep-weekly 4 --keep-monthly 12 --keep-yearly 3`), full Restic staging under `<device>/restores/<short_id>/<udid>/` for Finder/Apple Devices over SMB, and guided USB restore (**Full** or iMazing-style selective **Messages / Contacts / Call History** with default-ON pre-restore safety backup).
- **Sleep inhibition handoff** via `/var/run/sleep.wake.manager/inhibit` (`<unix_ts> iphone-backup`), preserving foreign inhibit tags and clearing on completion so `unraid-sleep-wake-manager` can sleep `ditto` normally.

---

## 1. Unraid SMB Share Setup

Create a share on Unraid (for example `/mnt/user/backups`) with a `iphone` subdirectory (`/mnt/user/backups/iphone`):

- **Access mode**: **SMB-only** browsing (set **Export: Yes**, **Security: Private** or **Secure** with read-only or trusted-user SMB credentials).
- **Parity / Storage**: **Local Unraid array parity only**. Keep `/config/secrets/restic.pass` local to Unraid.
- **Permissions**: The container applies `PUID=99` (`nobody`) and `PGID=100` (`users`) to `/mnt/user/backups/iphone/<device>` after each backup or snapshot staging run so Finder / Apple Devices can access staged `restores/<short_id>/<udid>/` folders cleanly over SMB.

---

## 2. Unraid Docker XML Installation

1. Download or copy `iphone-backup-worker.xml` to your Unraid flash template directory:
   ```text
   /boot/config/plugins/dockerMan/templates-user/my-iphone-backup-worker.xml
   ```
2. In the Unraid WebUI, go to **Docker -> Add Container -> Select a template -> `iphone-backup-worker`**.
3. Verify the container settings:
   - **Repository**: `ghcr.io/willyzha/iphone-backup-worker:latest`
   - **Network Type**: `Host` (`--network=host`, required for mDNS/Wi-Fi RemotePairing discovery)
   - **Privileged**: `ON` (`--privileged`, required for USB passthrough during onboarding and RemotePairing TUN creation)
   - **Appdata (`/config`)**: `/mnt/user/appdata/iphone-backup-worker`
   - **Backups (`/mnt/user/backups/iphone`)**: `/mnt/user/backups/iphone`
   - **Sleep Inhibit (`/var/run/sleep.wake.manager`)**: `/var/run/sleep.wake.manager`
   - **`WORKER_AUTH_TOKEN`**: generate a strong random secret (e.g., `openssl rand -hex 32`) — must match `WORKER_AUTH_TOKEN` on the Raspberry Pi coordinator
   - **`DEVICES`**: comma-separated `name=UDID@IP` entries (for example `willy-iphone=00000000-0000000000000000@192.168.1.50`), or configure `/config/devices.json` after pairing
4. Apply and start the container, then verify health:
   ```bash
   curl -fsS http://127.0.0.1:9872/health
   ```

---

## 3. OpenWrt Static DHCP Lease (`kir-router`)

Each iOS device needs a stable LAN IP so the HA coordinator can detect presence and dispatch jobs.

On the iPhone/iPad, go to **Settings -> Wi-Fi -> (i) next to your home SSID** and set **Private Wi-Fi Address** to **Fixed** (or **Off**) so its MAC address does not rotate.

Add a static lease entry to `openwrt/hosts/kir-router/dhcp.nix` (and the corresponding MAC to `openwrt/secrets.env`, keeping real MACs out of git):

In `openwrt/hosts/kir-router/dhcp.nix`:
```nix
  (uci.mkHost {
    name = "willy-iphone";
    dns = 1;
    mac = "@MAC_WILLY_IPHONE@";
    ip = "192.168.1.50";
  })
```

In `openwrt/secrets.env` (gitignored):
```ini
MAC_WILLY_IPHONE=XX:XX:XX:XX:XX:XX
```

Deploy `kir-router` separately with your OpenWrt deploy workflow after filling in the real MAC address.

---

## 4. USB Onboarding Sequence (Per Device)

Perform this once per iPhone/iPad while physically connected to Unraid via USB:

1. **Connect and trust**: Plug the iOS device into Unraid over USB, unlock the screen, and tap **Trust This Computer** when prompted.
2. **Pair lockdown + Wi-Fi + iOS 17+ RemotePairing**:
   ```bash
   docker exec -it iphone-backup-worker iphone-backup pair --name willy-iphone --ip 192.168.1.50
   ```
   This pairs USB lockdown (`/config/lockdown`), enables Wi-Fi lockdown sync, creates the iOS 17+ RemotePairing identity (`/config/home/.pymobiledevice3/remote_<udid>.plist`), and records the device in `/config/devices.json`.
   If using the `DEVICES` env var in Unraid Docker instead of `devices.json`, update `DEVICES` with the detected UDID.
3. **Initialize the `restic` repository passphrase (`0600`)** (once per Unraid worker; save this passphrase in your password manager):
   ```bash
   docker exec -it iphone-backup-worker bash -c 'umask 077 && read -r -s -p "Restic password: " p && printf "\n" && printf "%s\n" "$p" > /config/secrets/restic.pass'
   ```
4. **Enable encrypted backups on the device** (zero-stored-password — password is **not** saved on disk):
   ```bash
   docker exec -it iphone-backup-worker iphone-backup enable-encryption --name willy-iphone
   ```
   Follow the prompt to enter a backup encryption password (and unlock the iPhone if prompted), and store that password safely in your password manager.
5. **Run the initial full encrypted backup + restic snapshot over USB**:
   ```bash
   docker exec -it iphone-backup-worker iphone-backup usb-backup --name willy-iphone
   ```
6. **Verify outputs**:
   - Open the Web UI **Messages** tab, enter your iOS backup password to unlock ephemerally, and confirm conversations, search, and attachments (with HEIC→JPEG transcoding) load cleanly.
   - Verify the restic snapshot:
     ```bash
     docker exec -it iphone-backup-worker restic -r /mnt/user/backups/iphone/willy-iphone/restic-repo --password-file /config/secrets/restic.pass snapshots
     ```

---

## 5. Safe iCloud Messages Disable Checklist

Only disable **Messages in iCloud** on an iPhone/iPad **after** verifying that local encrypted backups are complete, viewable, and restorable:

- [ ] Initial `iphone-backup usb-backup --name <device>` succeeded cleanly.
- [ ] Unlocked the **Messages** tab in the Web UI and verified recent threads, historical conversations, and photo/video attachments.
- [ ] Verified `restic -r /mnt/user/backups/iphone/<device>/restic-repo --password-file /config/secrets/restic.pass check` passes with zero errors.
- [ ] Confirmed at least one automated Wi-Fi backup run succeeded via the Raspberry Pi coordinator (unlocking the phone when prompted, or triggering via `POST /trigger?device=<device>&force=true`).
- [ ] Tested staging or sparse-unlocking a snapshot from `restic-repo` to confirm `/config/secrets/restic.pass` works.
- [ ] Stored copies of `/config/secrets/restic.pass` and your iOS backup encryption password in your password manager.
- [ ] On the iPhone/iPad: **Settings -> [Your Name] -> iCloud -> Saved to iCloud -> Messages** -> turn off **Use on this iPhone** -> choose **Disable and Download Messages** so full message history remains locally on the device.

---

## 6. CLI & HTTP API Reference

### CLI (`iphone-backup`)
- `iphone-backup serve [--host 0.0.0.0] [--port 9872]`
- `iphone-backup pair --name <device> [--ip <ip>]`
- `iphone-backup enable-encryption --name <device>`
- `iphone-backup usb-backup --name <device>`
- `iphone-backup export-only --name <device> [--output-dir <dir>] [--with-restic]` (prompts interactively for the iOS backup password)
- `iphone-backup change-restic-password [--prompt-current]` (safely rotates the restic password across all repos and updates `0600 /config/secrets/restic.pass`)

### Local Web UI (`http://<unraid-ip>:9872/`)
Open `http://192.168.1.10:9872/` in a browser (5 tabs: **Dashboard**, **Messages**, **Restore**, **Pair & Setup**, **Settings**). By default the container runs with `BYPASS_LOCAL_AUTH=true`, so requests from private LAN/loopback subnets (e.g. `192.168.1.0/24`) open the Web UI directly with no worker token prompt. Set `BYPASS_LOCAL_AUTH=false` to require `WORKER_AUTH_TOKEN` on every Web UI and API request. From the UI you can:
- Monitor live backup/staging/restore progress, logs, and history on **Dashboard**.
- Unlock `latest` or sparse Restic snapshots ephemerally in **Messages** (30-min idle auto-lock, contact resolution, search, HEIC→JPEG inline photos, video/audio playback, on-demand **Export HTML (.zip)**).
- Stage full Restic snapshots for Finder / Apple Devices over SMB or run a guided USB restore (**Full** or iMazing-style selective **Messages / Contacts / Call History**) in **Restore**.
- Scan USB-connected iPhones/iPads, pair + enable Wi-Fi RemotePairing, and enable encryption in **Pair & Setup**.
- Edit static LAN IPs, remove devices from the registry (keeping backup files on disk), configure or rotate `/config/secrets/restic.pass` (re-keying all existing repos safely via **Change Password**), and copy `kir-pi` / `dhcp.nix` snippets in **Settings**.

### HTTP API (`0.0.0.0:9872`)
- `GET /` (unauthenticated static UI shell; zero secrets embedded)
- `GET /health` (unauthenticated) -> `200 {"status": "ok"}`
- `GET /status` (`Authorization: Bearer <WORKER_AUTH_TOKEN>`) -> worker & job state
- `GET /api/devices` (Bearer) -> non-secret device readiness (`encryption_enabled`) & backup size summary
- `GET /api/usb-devices` (Bearer) -> attached USB/usbmux iOS devices
- `POST /api/restic-password` (Bearer, `{"password": "...", "overwrite": false}`) -> saves `0600` restic password
- `POST /api/restic-password/rotate` (Bearer, `{"new_password": "...", "current_password": null}`) -> safely rotates key across all initialized repos and updates `0600` `restic.pass`
- `POST /api/pair` (Bearer, `{"name": "...", "ip": "...", "udid": "..."}`) -> USB pair + Wi-Fi enable + hot-reload
- `POST /api/enable-encryption` (Bearer, `{"name": "...", "password": "..."}`) -> enables encryption over USB without storing password
- `POST /api/devices/update-ip` (Bearer, `{"name": "...", "ip": "..."}`) -> updates device LAN IP
- `DELETE /api/devices/<name>` (Bearer) -> unregisters device (preserves backup files)
- `POST /backup` (Bearer, `{"device": "...", "usb_mode": false}`) -> `202` / `404` / `409`
- `POST /cancel` (Bearer) -> `202` / `200`
- `POST /api/messages/unlock` (Bearer, `{"device": "...", "snapshot_id": "latest", "password": "..."}`) -> ephemeral `session_id`
- `POST /api/messages/lock` (Bearer, `X-Messages-Session`) -> wipes temp decrypted DB immediately
- `GET /api/messages/chats` / `GET /api/messages/chats/<id>` / `GET /api/messages/search` (Bearer + `X-Messages-Session`)
- `GET /api/messages/attachments/<id>` (Bearer + `X-Messages-Session` or `?session=`, optional `&download=1`, supports HTTP `Range`)
- `POST /api/messages/export-zip` (Bearer + `X-Messages-Session`) -> streams zipped HTML export & deletes temp dir immediately
- `GET /api/devices/<name>/snapshots` / `GET /api/devices/<name>/restores` (Bearer)
- `POST /api/devices/<name>/restores/stage` (`{"snapshot_id": "..."}`) / `DELETE /api/devices/<name>/restores/<stage_id>` (Bearer)
- `POST /api/restore` (Bearer, `{"device": "...", "confirm_device": "...", "snapshot_id": "latest", "mode": "full", "password": "...", "safety_backup": true}`) -> `202` / `400` / `409`

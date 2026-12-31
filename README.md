<p align="center">
  <img src="assets/icon.png" alt="iOS Backup Vault" width="112" height="112">
</p>

# iOS Backup Vault

Self-hosted, zero-stored-password encrypted iPhone/iPad backup, ephemeral native **Messages** viewer, **Restic** snapshot time-travel, and guided USB restoration vault for **Docker, Linux, NAS, and Unraid** (`ghcr.io/willyzha/ios-backup-vault:latest`).

> **Migrating from `iphone-backup-worker`?** The Python package (`iphone_backup_worker`) and the `iphone-backup` CLI command remain supported as backwards-compatible aliases, and your existing `/config` and `/mnt/user/backups/iphone` data paths work unchanged.

---

## Feature Comparison

| Capability | **iOS Backup Vault** | `razeencheng/iosbackup` | **iMazing** | **iCloud** |
| :--- | :---: | :---: | :---: | :---: |
| **Zero-stored-password security** (iOS backup password never saved on disk) | ✅ Yes | ❌ Password saved/env | ⚠️ Keychain / local | ☁️ Apple-managed |
| **Wi-Fi RemotePairing (iOS 17+)** over job-scoped tunnels | ✅ Yes | ⚠️ Legacy lockdown | ✅ Yes | ✅ Cloud |
| **Ephemeral Messages viewer & search** (`0700` auto-lock + HEIC→JPEG) | ✅ Built-in Web UI | ⚠️ Unencrypted file browser only | ✅ Desktop app | ❌ No archive view |
| **Deduplicated Restic snapshot time-travel** | ✅ Built-in | ❌ No | ⚠️ Time Machine / disk | ❌ Latest only |
| **Guided USB Full & Selective Restore** (Messages / Contacts / Call History) | ✅ Built-in Web UI | ⚠️ Experimental (disabled by default) | ✅ Desktop app | ⚠️ Full restore only |
| **Automated Scheduler + Battery / Charging Guard** | ✅ Built-in (opt-in) | ✅ Built-in | ✅ Wi-Fi schedule | ✅ Charging + Wi-Fi |
| **Webhook Notifications** (Discord, Telegram, Ntfy, Generic JSON) | ✅ Built-in | ✅ Built-in | ⚠️ Email / desktop | ❌ No |
| **Self-hosted Docker / Linux / NAS / Unraid** | ✅ Host Docker + Web UI | ✅ Docker | ❌ macOS / Windows only | ❌ Proprietary cloud |
| **License & Cost** | **MIT (Free)** | AGPL-3.0 (Free) | Paid per-device | Monthly subscription |

---

## Core Capabilities

- **Zero-stored-password security model**: iOS backup encryption passwords are **never** written to disk, and unencrypted `imessage-archive/` folders are not left behind after backups. On startup, the server cleans up any legacy `/config/secrets/*.pass` files (always preserving `/config/secrets/restic.pass`) and legacy `<device>/imessage-archive*` directories.
- **Job-scoped encrypted iOS backups**: Uses `pymobiledevice3 backup2` over USB or Wi-Fi RemotePairing tunnels (torn down cleanly after every job so NAS/server sleep-resume leaves no stale sockets).
- **Native Messages Viewer & Search** (**Messages** tab): Unlocks `latest` or sparse Restic snapshots into an ephemeral `0700` session (30-min idle auto-lock + manual Lock), decodes `attributedBody`, resolves contacts from `AddressBook.sqlitedb`, lazily decrypts attachments in RAM with on-the-fly HEIC→JPEG transcoding, and streams an on-demand **Export HTML (.zip)**.
- **Restic Snapshot Time-Travel & Guided USB Restore** (**Restore** tab): Deduplicated local snapshots (`--keep-daily 7 --keep-weekly 4 --keep-monthly 12 --keep-yearly 3`), full snapshot staging under `<device>/restores/<short_id>/<udid>/` for Finder / Apple Devices over SMB, and guided USB restore (**Full** or selective **Messages / Contacts / Call History** with default-ON pre-restore safety backup).
- **Built-in Automated Scheduler & Battery/Charging Guard** (**Settings** tab): Disabled by default so it never conflicts with external orchestrators; supports global or per-device interval + time window, single-flight job locking, and pre-backup battery/charging checks via `com.apple.mobile.battery` (gracefully skipping scheduled Wi-Fi runs when battery is low or not charging).
- **Built-in Webhook / Notification Dispatcher** (**Settings** tab): Supports **Discord**, **Telegram**, **Ntfy**, and **Generic JSON** webhooks (HMAC-SHA256 optional) for `success`, `failure`, `pairing_expired`, and `overdue` events, with `0600` `/config/settings.json` secret storage, redacted API responses, and a **Send Test Notification** button.

---

## 1. Quick Start (Docker Compose — Linux / NAS)

A generic [`docker-compose.yml`](docker-compose.yml) is included at the repository root:

```yaml
services:
  ios-backup-vault:
    image: ghcr.io/willyzha/ios-backup-vault:latest
    container_name: ios-backup-vault
    network_mode: host
    privileged: true
    restart: unless-stopped
    environment:
      WORKER_PORT: "9872"
      BYPASS_LOCAL_AUTH: "true"
      PUID: "1000"
      PGID: "1000"
      TZ: "America/Los_Angeles"
      # WORKER_AUTH_TOKEN: "change-me-if-exposing-or-disabling-lan-bypass"
    volumes:
      - ./config:/config
      - ./backups:/mnt/user/backups/iphone
      - /dev/bus/usb:/dev/bus/usb
      - /run/udev:/run/udev:ro
```

Start the container and verify health:

```bash
docker compose up -d
curl -fsS http://127.0.0.1:9872/health
```

Open `http://<host-ip>:9872/` in your browser to access the 5-tab Web UI (**Dashboard**, **Messages**, **Restore**, **Pair & Setup**, **Settings**).

> **Note on network & privileges**: `network_mode: host` is required for mDNS/Bonjour discovery during Wi-Fi RemotePairing, and `privileged: true` + `/dev/bus/usb` enables USB device pairing/restore and RemotePairing TUN interfaces.

---

## 2. Unraid Installation (`ios-backup-vault.xml`)

1. Copy [`ios-backup-vault.xml`](ios-backup-vault.xml) to your Unraid flash template directory:
   ```text
   /boot/config/plugins/dockerMan/templates-user/my-ios-backup-vault.xml
   ```
2. In Unraid WebUI, go to **Docker -> Add Container -> Select a template -> `ios-backup-vault`**.
3. Verify the container settings:
   - **Repository**: `ghcr.io/willyzha/ios-backup-vault:latest`
   - **Network Type**: `Host` (`--network=host`)
   - **Privileged**: `ON`
   - **Appdata (`/config`)**: `/mnt/user/appdata/ios-backup-vault` *(existing `iphone-backup-worker` users can point `/config` to their existing appdata directory)*
   - **Backups (`/mnt/user/backups/iphone`)**: `/mnt/user/backups/iphone`
   - **Sleep Inhibit (`/var/run/sleep.wake.manager`)**: optional mount for `unraid-sleep-wake-manager` (`PUID=99`, `PGID=100` for Unraid `nobody:users`)
   - **`WORKER_AUTH_TOKEN`**: optional strong random secret (`openssl rand -hex 32`) when `BYPASS_LOCAL_AUTH=false` or when using an external coordinator
4. Apply and start the container, then verify:
   ```bash
   curl -fsS http://127.0.0.1:9872/health
   ```

---

## 3. USB Onboarding Sequence (Per Device)

You can complete onboarding either directly in the Web UI (**Pair & Setup** + **Settings** tabs) or from the CLI while the iPhone/iPad is connected via USB:

1. **Connect and trust**: Plug the iOS device in via USB, unlock the screen, and tap **Trust This Computer**.
2. **Pair lockdown + Wi-Fi + iOS 17+ RemotePairing**:
   ```bash
   docker exec -it ios-backup-vault ios-backup-vault pair --name my-iphone --ip 192.168.1.50
   ```
   *(Assign a static DHCP reservation on your router and set **Settings -> Wi-Fi -> Private Wi-Fi Address** to **Fixed** or **Off** on the iPhone so its LAN IP stays stable.)*
3. **Initialize the `restic` repository passphrase (`0600`)** (or configure it in **Settings**):
   ```bash
   docker exec -it ios-backup-vault bash -c 'umask 077 && read -r -s -p "Restic password: " p && printf "\n" && printf "%s\n" "$p" > /config/secrets/restic.pass'
   ```
4. **Enable encrypted backups on the device** (zero-stored-password — password is **not** saved on disk):
   ```bash
   docker exec -it ios-backup-vault ios-backup-vault enable-encryption --name my-iphone
   ```
5. **Run the initial full encrypted backup + restic snapshot over USB**:
   ```bash
   docker exec -it ios-backup-vault ios-backup-vault usb-backup --name my-iphone
   ```
6. **Verify outputs**:
   - Open the Web UI **Messages** tab, enter your iOS backup password to unlock ephemerally, and confirm threads, search, and HEIC→JPEG attachments load cleanly.
   - Verify the restic snapshot:
     ```bash
     docker exec -it ios-backup-vault restic -r /mnt/user/backups/iphone/my-iphone/restic-repo --password-file /config/secrets/restic.pass snapshots
     ```

---

## 4. Built-in Scheduler, Battery Guard & Notifications

All scheduling and alerting features are configured in the Web UI **Settings** tab (persisted atomically in `0600 /config/settings.json`):

### Automated Scheduler & Battery/Charging Guard
- **Disabled by default** (`scheduler.enabled = false`) so standalone deployments opt in explicitly and external orchestrators never conflict.
- **Interval & Time Window**: Configure global interval (hours), active `HH:MM`–`HH:MM` window, IANA timezone (e.g., `America/Los_Angeles`), passcode wait timeout, and optional per-device overrides.
- **Pre-Backup Battery & Charging Guard**: Queries `com.apple.mobile.battery` over usbmux/RemotePairing before scheduled Wi-Fi runs. Configure minimum battery percentage (`min_battery_percent`) and/or **Require Charging / External Power** (`require_charging`). If conditions aren't met (or the device is unreachable), the scheduled run is skipped cleanly with a cooldown and recorded in scheduler status—while manual **Back Up Now** (`POST /backup`) runs immediately.
- **Single-Flight & Sleep-Inhibit Safe**: Scheduled backups share `/config/.job.lock` and `/var/run/sleep.wake.manager/inhibit` (`iphone-backup`) with manual and API-triggered jobs.

### Webhook / Notification Dispatcher
- **Supported Providers**: **Discord** (rich embeds), **Telegram** (Bot API), **Ntfy** (with optional Bearer token), and **Generic JSON** webhook (with optional `X-Webhook-Signature: sha256=...` HMAC).
- **Event Types**: `success`, `failure`, `pairing_expired` (with re-pair command hint), and `overdue` (24-hour throttled alert when a device exceeds `overdue_days` without a backup).
- **Secret-Safe Handling**: Webhook URLs and bot tokens are saved in `0600 /config/settings.json`, masked in `GET /api/settings` responses, and redacted from logs and error messages. Use **Send Test Notification** in Settings to verify delivery before enabling automated runs.

---

## 5. Safe iCloud Messages Disable Checklist

Only disable **Messages in iCloud** on an iPhone/iPad **after** verifying that local encrypted backups are complete, viewable, and restorable:

- [ ] Initial `ios-backup-vault usb-backup --name <device>` succeeded cleanly.
- [ ] Unlocked the **Messages** tab in the Web UI and verified recent threads, historical conversations, and photo/video attachments.
- [ ] Verified `restic -r /mnt/user/backups/iphone/<device>/restic-repo --password-file /config/secrets/restic.pass check` passes with zero errors.
- [ ] Confirmed at least one automated Wi-Fi backup run succeeded.
- [ ] Tested staging or sparse-unlocking a snapshot from `restic-repo` to confirm `/config/secrets/restic.pass` works.
- [ ] Stored copies of `/config/secrets/restic.pass` and your iOS backup encryption password in your password manager.
- [ ] On the iPhone/iPad: **Settings -> [Your Name] -> iCloud -> Saved to iCloud -> Messages** -> turn off **Use on this iPhone** -> choose **Disable and Download Messages** so full message history remains locally on the device.

---

## 6. Homelab Snippets (Optional — Unraid / Pi HA Coordinator / OpenWrt)

Standalone users running the built-in scheduler do not need any of the setup below. Expand the sections below if you run Unraid (`ditto`), an external Raspberry Pi HA coordinator (`rpi-nix-configs`), or declarative OpenWrt static DHCP (`kir-router`).

<details>
<summary><b>Unraid SMB Share &amp; Sleep-Wake-Manager Notes (<code>ditto</code>)</b></summary>

Create an Unraid share (e.g. `/mnt/user/backups`) with an `iphone` subdirectory (`/mnt/user/backups/iphone`):
- **Access mode**: **SMB-only** browsing (**Export: Yes**, **Security: Private** or **Secure**).
- **Parity / Storage**: Local Unraid array parity only. Keep `/config/secrets/restic.pass` local to Unraid.
- **Permissions**: The container applies `PUID=99` (`nobody`) and `PGID=100` (`users`) to `/mnt/user/backups/iphone/<device>` after each backup or snapshot staging run so Finder / Apple Devices can access staged `restores/<short_id>/<udid>/` folders cleanly over SMB.
- **Sleep Inhibition**: Mount `/var/run/sleep.wake.manager:/var/run/sleep.wake.manager`. While jobs run, the worker writes `<unix_ts> iphone-backup` to `/var/run/sleep.wake.manager/inhibit`, preserving foreign tags and clearing on completion so `unraid-sleep-wake-manager` can sleep the server normally.

</details>

<details>
<summary><b>OpenWrt Static DHCP Lease (<code>kir-router</code>)</b></summary>

Each iOS device needs a stable LAN IP for reliable Wi-Fi discovery. On the iPhone/iPad, set **Settings -> Wi-Fi -> (i) -> Private Wi-Fi Address** to **Fixed** (or **Off**).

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

</details>

<details>
<summary><b>External Raspberry Pi HA Coordinator (<code>rpi-nix-configs</code>)</b></summary>

If using the external Keepalived-HA Raspberry Pi coordinator (`iphone-backup-coordinator`), keep the built-in scheduler disabled (`scheduler.enabled = false`) and run `sudo rpi-set-iphone-backup` on the Pi nodes to point at `http://<unraid-ip>:9872` with matching `WORKER_AUTH_TOKEN`.

</details>

---

## 7. CLI & HTTP API Reference

### CLI (`ios-backup-vault`, alias `iphone-backup`)
- `ios-backup-vault serve [--host 0.0.0.0] [--port 9872]`
- `ios-backup-vault pair --name <device> [--ip <ip>]`
- `ios-backup-vault enable-encryption --name <device>`
- `ios-backup-vault usb-backup --name <device>`
- `ios-backup-vault export-only --name <device> [--output-dir <dir>] [--with-restic]` (prompts interactively for the iOS backup password)
- `ios-backup-vault change-restic-password [--prompt-current]` (safely rotates the restic password across all repos and updates `0600 /config/secrets/restic.pass`)

### HTTP API (`0.0.0.0:9872`)
By default `BYPASS_LOCAL_AUTH=true` allows passwordless Web UI and API access from private LAN/loopback/Tailscale CGNAT subnets; set `BYPASS_LOCAL_AUTH=false` to require `Authorization: Bearer <WORKER_AUTH_TOKEN>` on every protected route.

- **Unauthenticated static & health routes**:
  - `GET /` — static Web UI shell (zero embedded secrets)
  - `GET /health` -> `200 {"status": "ok"}`
  - `GET /favicon.ico`, `GET /favicon.svg`, `GET /apple-touch-icon.png`, `GET /assets/icon.png` -> bundled icon assets (`Cache-Control: public, max-age=86400`)
- **Worker & Device Management**:
  - `GET /status` -> worker state, active/last job, and history
  - `GET /api/devices` -> non-secret device readiness (`encryption_enabled`) & backup size summary
  - `GET /api/usb-devices` -> attached USB/usbmux iOS devices
  - `POST /api/restic-password` (`{"password": "...", "overwrite": false}`) -> saves `0600` restic password
  - `POST /api/restic-password/rotate` (`{"new_password": "...", "current_password": null}`) -> rotates key across all initialized repos and updates `0600` `restic.pass`
  - `POST /api/pair` (`{"name": "...", "ip": "...", "udid": "..."}`) -> USB pair + Wi-Fi enable + hot-reload
  - `POST /api/enable-encryption` (`{"name": "...", "password": "..."}`) -> enables encryption over USB without storing password
  - `POST /api/devices/update-ip` (`{"name": "...", "ip": "..."}`) -> updates device LAN IP
  - `DELETE /api/devices/<name>` -> unregisters device (preserves backup files)
  - `POST /backup` (`{"device": "...", "usb_mode": false}`) -> `202` / `404` / `409`
  - `POST /cancel` -> `202` / `200`
- **Scheduler & Notifications Settings**:
  - `GET /api/settings` -> redacted settings (`scheduler` + `notifications`) and live `scheduler_status`
  - `POST /api/settings` / `PUT /api/settings` -> validates timezone/URLs/bounds, merges preserved secrets, saves `0600 /config/settings.json`, reloads scheduler
  - `POST /api/notifications/test` -> dispatches a test alert using saved or draft notification settings
- **Ephemeral Messages & Restore**:
  - `POST /api/messages/unlock` (`{"device": "...", "snapshot_id": "latest", "password": "..."}`) -> ephemeral `session_id`
  - `POST /api/messages/lock` (`X-Messages-Session`) -> wipes temp decrypted DB immediately
  - `GET /api/messages/chats` / `GET /api/messages/chats/<id>` / `GET /api/messages/search` (`X-Messages-Session`)
  - `GET /api/messages/attachments/<id>` (`X-Messages-Session` or `?session=`, optional `&download=1`, supports HTTP `Range`)
  - `POST /api/messages/export-zip` (`X-Messages-Session`) -> streams zipped HTML export & deletes temp dir immediately
  - `GET /api/devices/<name>/snapshots` / `GET /api/devices/<name>/restores`
  - `POST /api/devices/<name>/restores/stage` (`{"snapshot_id": "..."}`) / `DELETE /api/devices/<name>/restores/<stage_id>`
  - `POST /api/restore` (`{"device": "...", "confirm_device": "...", "snapshot_id": "latest", "mode": "full", "password": "...", "safety_backup": true}`) -> `202` / `400` / `409`

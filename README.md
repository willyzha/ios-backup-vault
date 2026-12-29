# iphone-backup-worker

Automated encrypted iPhone/iPad backup, browsable iMessage HTML archive (`imessage-exporter`), and deduplicated `restic` snapshot worker designed for Unraid (`ditto`).

## Features

- **Encrypted restorable iOS backups** via `pymobiledevice3 backup2` over job-scoped Wi-Fi RemotePairing tunnels (torn down cleanly after every job so Unraid S3 sleep/resume leaves no stale sockets).
- **Browsable iMessage archive** via `imessage-exporter` (`HTML` + attachments) with atomic directory swap and `PUID=99`/`PGID=100` ownership for Unraid SMB browsing.
- **Deduplicated local snapshots** via `restic` (`--keep-daily 7 --keep-weekly 4 --keep-monthly 12 --keep-yearly 3`).
- **Sleep inhibition handoff** via `/var/run/sleep.wake.manager/inhibit` (`<unix_ts> iphone-backup`), preserving foreign inhibit tags and clearing on completion so `unraid-sleep-wake-manager` can sleep `ditto` normally.
- **Zero plaintext secrets in CLI arguments or env vars**: backup passwords live in `0600 /config/secrets/<device>.pass` and are fed to `imessage-exporter` via PTY/stdin.

---

## 1. Unraid SMB Share Setup

Create a share on Unraid (for example `/mnt/user/backups`) with a `iphone` subdirectory (`/mnt/user/backups/iphone`):

- **Access mode**: **SMB-only** browsing (set **Export: Yes**, **Security: Private** or **Secure** with read-only or trusted-user SMB credentials).
- **Parity / Storage**: **Local Unraid array parity only**. Do not configure automatic off-site cloud sync of the unencrypted `imessage-archive` directory; keep backups and `/config/secrets/*.pass` local to Unraid.
- **Permissions**: The container applies `PUID=99` (`nobody`) and `PGID=100` (`users`) to `/mnt/user/backups/iphone/<device>` after each run so SMB clients can browse `imessage-archive/index.html` cleanly.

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
4. **Enable encrypted backups on the device** (saves `0600 /config/secrets/<device>.pass`):
   ```bash
   docker exec -it iphone-backup-worker iphone-backup enable-encryption --name willy-iphone
   ```
   Follow the prompt to enter a backup encryption password (and unlock the iPhone if prompted).
5. **Run the initial full backup + iMessage export + restic snapshot over USB**:
   ```bash
   docker exec -it iphone-backup-worker iphone-backup usb-backup --name willy-iphone
   ```
6. **Verify outputs**:
   - Open `\\ditto\backups\iphone\willy-iphone\imessage-archive\index.html` over SMB to confirm your conversations and attachments render properly.
   - Verify the restic snapshot:
     ```bash
     docker exec -it iphone-backup-worker restic -r /mnt/user/backups/iphone/willy-iphone/restic-repo --password-file /config/secrets/restic.pass snapshots
     ```

---

## 5. Safe iCloud Messages Disable Checklist

Only disable **Messages in iCloud** on an iPhone/iPad **after** verifying that local encrypted backups and `imessage-exporter` archives are complete and restorable:

- [ ] Initial `iphone-backup usb-backup --name <device>` succeeded cleanly.
- [ ] Opened `\\ditto\backups\iphone\<device>\imessage-archive\index.html` via SMB and verified recent threads, historical conversations, and photo/video attachments.
- [ ] Verified `restic -r /mnt/user/backups/iphone/<device>/restic-repo --password-file /config/secrets/restic.pass check` passes with zero errors.
- [ ] Confirmed at least one automated Wi-Fi backup run succeeded via the Raspberry Pi coordinator (unlocking the phone when prompted, or triggering via `POST /trigger?device=<device>&force=true`).
- [ ] Tested restoring a sample file or directory from `restic-repo` into a temporary path to confirm `/config/secrets/restic.pass` works.
- [ ] Stored copies of `/config/secrets/restic.pass` and `/config/secrets/<device>.pass` in your password manager.
- [ ] On the iPhone/iPad: **Settings -> [Your Name] -> iCloud -> Saved to iCloud -> Messages** -> turn off **Use on this iPhone** -> choose **Disable and Download Messages** so full message history remains locally on the device.

---

## 6. CLI & HTTP API Reference

### CLI (`iphone-backup`)
- `iphone-backup serve [--host 0.0.0.0] [--port 9872]`
- `iphone-backup pair --name <device> [--ip <ip>]`
- `iphone-backup enable-encryption --name <device>`
- `iphone-backup usb-backup --name <device>`
- `iphone-backup export-only --name <device> [--with-restic]`

### Local Web UI (`http://<unraid-ip>:9872/`)
Open `http://192.168.1.10:9872/` in a browser. By default the container runs with `BYPASS_LOCAL_AUTH=true`, so requests from private LAN/loopback subnets (e.g. `192.168.1.0/24`) open the Web UI directly with no password prompt. Set `BYPASS_LOCAL_AUTH=false` to require `WORKER_AUTH_TOKEN` on every Web UI and API request (stored only in `sessionStorage` and sent via `Authorization: Bearer`). From the UI you can:
- Set the one-time `restic` repository passphrase (`0600 /config/secrets/restic.pass`).
- Scan USB-connected iPhones/iPads and pair + enable Wi-Fi RemotePairing (`/api/usb-devices`, `/api/pair`).
- Save per-device encryption passwords and enable encrypted backups (`/api/enable-encryption`).
- Edit static LAN IPs, trigger **USB Backup**, **Wi-Fi Backup**, or **Export HTML**, remove devices from the registry (keeping backup files on disk), and copy ready-made `kir-pi` / `dhcp.nix` snippets.

### HTTP API (`0.0.0.0:9872`)
- `GET /` (unauthenticated static UI shell; zero secrets embedded)
- `GET /health` (unauthenticated) -> `200 {"status": "ok"}`
- `GET /status` (`Authorization: Bearer <WORKER_AUTH_TOKEN>`) -> worker & job state
- `GET /api/devices` (Bearer) -> non-secret device readiness & backup size summary
- `GET /api/usb-devices` (Bearer) -> attached USB/usbmux iOS devices
- `POST /api/restic-password` (Bearer, `{"password": "...", "overwrite": false}`) -> saves `0600` restic password
- `POST /api/pair` (Bearer, `{"name": "...", "ip": "...", "udid": "..."}`) -> USB pair + Wi-Fi enable + hot-reload
- `POST /api/enable-encryption` (Bearer, `{"name": "...", "password": "...", "overwrite": false}`) -> saves `0600` backup password + enables encryption
- `POST /api/devices/update-ip` (Bearer, `{"name": "...", "ip": "..."}`) -> updates device LAN IP
- `DELETE /api/devices/<name>` (Bearer) -> unregisters device (preserves backup files)
- `POST /backup` (`Authorization: Bearer <WORKER_AUTH_TOKEN>`, JSON `{"device": "...", "usb_mode": false, "export_only": false, "with_restic": false}`) -> `202` / `404` / `409`
- `POST /cancel` (`Authorization: Bearer <WORKER_AUTH_TOKEN>`) -> `202` / `200`

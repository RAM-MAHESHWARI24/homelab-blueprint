# System Host Daemons, Power Management & Cron Services ⚙️🖥️

> Host-level orchestration, ACPI S3 power automation, background maintenance cron jobs, Linux kernel networking profiles, and systemd daemon units for the **Homelab Blueprint** server node.

---

## 📑 Table of Contents
1. [Overview & Architecture](#-overview--architecture)
2. [Component Directory Structure](#-component-directory-structure)
3. [Systemd Service Units (`system/systemd/`)](#-systemd-service-units-systemsystemd)
4. [Module Host Files (moved)](#-module-host-files-moved)
5. [Host Networking & File Sharing (`system/networking/`)](#-host-networking--file-sharing-systemnetworking)
6. [Cross-References & Documentation Links](#-cross-references--documentation-links)

---

## 🧭 Overview & Architecture

While application workloads (Jellyfin, qBittorrent, Immich, Radarr) run inside isolated Docker containers, **host-level responsibilities** require native Linux kernel access:
* **ACPI S3 Suspend & RTC Wakeup:** Lowers server power consumption to ~1.2W during idle nighttime windows and awakens automatically at 06:00 AM via hardware CMOS RTC alarms.
* **Control Hub Daemon (`control-hub.service`):** Native systemd service running the Flask telemetry sampler and configuration REST API outside container networking namespaces.
* **Maintenance:** Smart TV fleet ADB provisioning. Container images are pinned and updated through Dependabot pull requests (no Watchtower).
* **Kernel & File Sharing Configuration:** Tailscale UDP optimization (`99-tailscale.conf`) and LAN shares for the media and photo folders (`homelab-shares.conf.example`).

---

## 🔐 Root Helper: `helpers/homelab-backup-remote`

Installed to `/usr/local/sbin/homelab-backup-remote` with the photo backup, and allowed for the
`homelab` service account by one sudoers line. It lets the Control Hub list, test and switch the
rclone remote of both backups without the dashboard touching root-owned files:

```bash
sudo homelab-backup-remote list                  # remotes in root's rclone config, current one
sudo homelab-backup-remote test gdrive:homelab/  # answers? free space? which folders exist?
sudo homelab-backup-remote set gdrive:homelab/   # test, then rewrite GDRIVE_REMOTE everywhere
```

`set` rewrites `GDRIVE_REMOTE=` in `/etc/cron.d/immich-backup`, `/etc/cron.d/media-backup`,
`/etc/homelab/control-hub.env` and `homelab.env`, and `gdrive_remote` in
`/etc/homelab/config.json`, keeping each file's owner and mode. The remote is validated strictly
(`name:` or `name:folder/`, no leading `-`, no `..`, no absolute path) and must exist in root's
rclone config; it is passed to rclone as a single argument, never through a shell. Output is JSON.

### `helpers/homelab-update`

Installed to `/usr/local/sbin/homelab-update` with the Control Hub and allowed via one sudoers
drop-in entry (`/usr/local/sbin/homelab-update *`). It lets the Control Hub apply safe pinned
container updates with automatic config backup + healthcheck + rollback, and self-update the
blueprint checkout on release tags (Stable channel) or on develop commits whose checks passed (Develop channel):

```bash
sudo homelab-update status                          # install dir, git clean/ref state, branch, HEAD, GitHub repo
sudo homelab-update app qbittorrent 5.3.1_v2.1.3-ls490   # backup config, update pin override, pull/up, rollback on failure
sudo homelab-update self-update --tag v2.2.0        # fetch release tag in /opt/homelab-blueprint & re-apply setup
sudo homelab-update self-update --channel develop --commit <40-char sha>   # a green develop commit
```

The develop channel checks, as root, that the commit is on `origin/develop`, is not older than the running
checkout, and that every GitHub Actions check run on it finished without failing (it reads the public
checks API; set `GITHUB_TOKEN` for a private repository). A checkout on the `develop` branch is
fast-forwarded; a detached one moves to the commit. Leaving a named branch (for example a release tag
picked while on `develop`, or develop picked while on a feature branch) is refused unless
`--allow-branch-switch` is given, which the Control Hub only sends after asking. If the requirements
install or setup re-apply fails, the old commit and branch are put back.

App version overrides are stored atomically in `/etc/homelab/<project>.pins.yml` so the blueprint Git
checkout stays clean during updates and re-running the installer preserves pinned app upgrades.

### `helpers/homelab-storage-ops`

Installed to `/usr/local/sbin/homelab-storage-ops` with the Control Hub (`NOPASSWD: /usr/local/sbin/homelab-storage-ops *`). It reads configured paths strictly from `/etc/homelab/control-hub.env` (never accepts arbitrary paths) so the Control Hub can inspect physical drive SMART health (`lsblk` + `smartctl -H -A -j`), count rotated qBittorrent logs / excess old local dumps, and clean only allow-listed `qbit_logs` or excess `old_dumps`. It also reports the media recycle bin (`<HDD_DATA>/media/.recycle`, or `MEDIA_RECYCLE_DIR`) title by title, and `clean recycle_verified` deletes only the titles whose every video has a replacement in the library (a folder of the same name, the same `SxxEyy` for episodes). It never follows symlinks, and it counts a file that is still hard-linked from a seeding torrent as freeing nothing.

### `helpers/homelab-config-apply`

Installed to `/usr/local/sbin/homelab-config-apply` with the Control Hub (`NOPASSWD: /usr/local/sbin/homelab-config-apply *`). Validates configuration edits from stdin JSON, computes redacted diffs (`preview`), snapshots `/etc/homelab/config.json.bak` (`0600`) and re-renders `.env` files (`apply`), restores the previous snapshot (`undo`), or emits secret-free portable config (`export`). Install metadata is tracked in `/var/lib/homelab/installed.json`.

* It finds the checkout from `HOMELAB_BLUEPRINT_ROOT`, then the install manifest's `install_dir`. The installed copy in `/usr/local/sbin` cannot use its own path for this.
* The release preferences (`media_second_language`, `media_default_profile`, `media_codecs`, `media_seeding`, `media_stuck_downloads`) are checked together with the Setup Wizard's own rules (`setup/installer/release_prefs.py`).
* Before re-rendering, it copies any `media_*` choice missing from `config.json` from the current `mediaserver.env`. An install upgraded from before the Release preferences step keeps its language and profile choices this way.

### `helpers/homelab-media-profiles`

Installed to `/usr/local/sbin/homelab-media-profiles` with the media module's profile pack, and allowed for the `homelab` user with exactly two sudoers lines (`check`, `apply`). It runs `apps/mediaserver/scripts/wire_arr.py profiles check|apply --status-file /var/lib/homelab/media-profiles/status.json`. It takes the cron job's lock, and every path comes from `config.json` and the install manifest. Output is one JSON line; the logs are `check.log` and `apply.log` beside the status file. The Control Hub's **Check now** and **Re-apply** buttons use it.

## 📂 Component Directory Structure

```
system/
├── systemd/
│   ├── control-hub.service               # Systemd daemon for Control Hub Flask runtime (unprivileged)
│   ├── homelab-storage-sizes.service     # Root oneshot unit that measures folder sizes accurately (0644 JSON)
│   ├── homelab-storage-sizes.timer       # Hourly timer for homelab-storage-sizes.service
│   └── homelab-sudoers.example           # Least-privilege sudoers whitelist (/etc/sudoers.d/)
├── networking/
│   ├── 99-tailscale.conf                 # Sysctl kernel tuning (UDP buffers, IP forwarding)
│   └── homelab-shares.conf.example       # Samba share definitions (Media + Photos), included from smb.conf
├── power/
│   └── 99-homelab-poweroff.conf          # UPower drop-in for laptop hosts (CriticalPowerAction=PowerOff)
```

---

## 🔧 Systemd Service Units (`system/systemd/`)

### Control Hub Daemon (`control-hub.service`)

Runs the Control Hub web dashboard and telemetry daemon on port `7575`.

* **Service Definition:** `system/systemd/control-hub.service`
* **Security Model (Least Privilege):** Executes as unprivileged service user `User=homelab` with `SupplementaryGroups=docker` (instead of `root`), restricting daemon privileges.
* **Restart Policy:** `Restart=always` with 5-second backoff.
* **Resource Bounds:**
  ```ini
  CPUQuota=20%
  MemoryMax=100M
  ```
  Strict resource caps ensure telemetry polling never starves container workloads or runs away with host memory.

#### Installation & Security Setup:
```bash
# 1. Create unprivileged service user if not present
sudo useradd -r -s /usr/sbin/nologin -G docker homelab 2>/dev/null || true

# 2. Deploy least-privilege sudoers whitelist
sudo cp system/systemd/homelab-sudoers.example /etc/sudoers.d/homelab-blueprint
sudo chmod 0440 /etc/sudoers.d/homelab-blueprint

# 3. Link and enable systemd service
sudo cp system/systemd/control-hub.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now control-hub.service

# Inspect status and live logs
sudo systemctl status control-hub.service
sudo journalctl -u control-hub.service -f -n 50
```

---

## 📦 Module Host Files (moved)

Host scripts and cron templates now live with the module they belong to, so each module's published repo carries them. The installer renders the cron templates (`{{INSTALL_DIR}}`, `{{STATE_DIR}}` and similar placeholders) and installs them to `/etc/cron.d/`.

| File | Module folder | Installed as | Schedule |
| :--- | :--- | :--- | :--- |
| `server-suspend.sh` | `apps/control-hub/host/` | `/usr/local/sbin/server-suspend.sh` | Run by the cron below |
| `server-suspend.conf.example` | `apps/control-hub/host/` | `/etc/server-suspend.conf` | Sleep and wake times |
| `cron/server-suspend` | `apps/control-hub/host/` | `/etc/cron.d/server-suspend` | 00:00, checks whether the server can sleep |
| `cron/immich-ml` | `apps/immich-face-xmp-exporter/host/` | `/etc/cron.d/immich-ml` | Starts the photo ML container at 06:05, stops it at 10:00 |
| `cron/immich-backup` | `apps/immich-face-xmp-exporter/host/` | `/etc/cron.d/immich-backup` | 22:00, database dump, XMP export and rclone mirror |
| `cron/tv-autoupdater` | `apps/tv-autoupdater/host/` | `/etc/cron.d/tv-autoupdater` | Every 15 minutes from 06:00 to 23:45 |
| `post-wake-arr.sh` | `apps/mediaserver/host/` | `/etc/server-suspend.d/50-mediaserver.sh` | After every resume |

The suspend script's checks and post-wake hooks are described in the [Power Management & RTC Wake Guide](../docs/POWER_MANAGEMENT_RTCWAKE.md) and [ADR-0003](../docs/adr/0003-acpi-s3-sleep-guard-power-automation.md).

---

## 🌐 Host Networking & File Sharing (`system/networking/`)

### Kernel Network Tuning (`99-tailscale.conf`)
Enables UDP send/receive buffer optimizations and IPv4/IPv6 packet forwarding for Tailscale subnet routing:
```ini
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
net.core.rmem_max = 2500000
net.core.wmem_max = 2500000
```

Deploy with:
```bash
sudo cp system/networking/99-tailscale.conf /etc/sysctl.d/
sudo sysctl --system
```

### Samba Shares (`homelab-shares.conf.example`)
Share definitions only; the distribution's `[global]` section is left alone. The installer renders the
placeholders, writes `/etc/samba/homelab-shares.conf` and appends `include = /etc/samba/homelab-shares.conf`
to `smb.conf`:
1. `[Media]`: read/write access to the media root (`DATA_DIR`) for the host user.
2. `[Photos]`: read/write access to the photo library (`MEMORIES_DIR`) with macOS `vfs_fruit` extras.

* **Detailed Runbook:** [Networking: Tailscale & Samba](../docs/NETWORKING_TAILSCALE_SAMBA.md)

### Laptop Battery Power Policy (`system/power/99-homelab-poweroff.conf`)
Installed automatically to `/etc/UPower/UPower.conf.d/99-homelab-poweroff.conf` on hosts that expose a `Battery` under `/sys/class/power_supply/`. Sets `CriticalPowerAction=PowerOff` so a drained battery shuts the server down cleanly instead of failing `HybridSleep` (when swap < RAM) and falling back to an unrecoverable deep suspend. See [Power Management & RTC Wake Guide](../docs/POWER_MANAGEMENT_RTCWAKE.md#6-laptop-host-battery-policy-upower).

---

## 🔗 Cross-References & Documentation Links

* 📖 **[Master Documentation Portal](../docs/README.md)**
* ⚡ **[Power Management & RTC Wake Guide](../docs/POWER_MANAGEMENT_RTCWAKE.md)**
* 🌐 **[Networking & Samba Configuration](../docs/NETWORKING_TAILSCALE_SAMBA.md)**
* 🖥️ **[Control Hub Architecture](../apps/control-hub/README.md)**
* 🧪 **[Testing & Automated Verification](../testing/README.md)**


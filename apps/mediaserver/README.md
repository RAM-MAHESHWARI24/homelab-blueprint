# Mediaserver Blueprint 🎬

> Production-tested media ingest & streaming pipeline tailored for low-power hardware, instant atomic hardlinks, ISP DPI SNI bypass, and release profiles it applies itself.

[![Docker Compose](https://img.shields.io/badge/Docker-Compose%20v2-blue.svg)](https://docs.docker.com/compose/)
[![Atomic Hardlinks](https://img.shields.io/badge/Hardlinks-Instant%200%20I%2FO-success.svg)](#atomic-hardlinks)
[![TMDB Patch](https://img.shields.io/badge/TMDB-DPI%20SNI%20Bypass-orange.svg)](#tmdb-dpi-sni-interceptor)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

> This repository is a read-only mirror of a folder in [homelab-blueprint](https://github.com/RAM-MAHESHWARI24/homelab-blueprint), published on every release. Please open issues and pull requests there.

## 🏗️ Architecture Stack

* **Streaming:** Jellyfin (Direct Play optimized for clients, <1.5% CPU on Haswell i3)
* **Discovery & Requests:** Seerr (Jellyseerr/Overseerr) with TMDB DPI SNI Interceptor
* **Ingest Automation:** Sonarr (TV), Radarr (Movies), Bazarr (Subtitles), Prowlarr (Indexers)
* **Downloader:** qBittorrent
* **Cloudflare Solver:** Byparr (FlareSolverr fork)
* **Release profiles:** a profile pack in [`profiles/`](profiles/README.md), applied by `wire_arr.py profiles apply`: `1080p Compact` (the best 1080p) and `1080p Family` (requires a second audio language such as Hindi)

---

## ⚡ Instant Atomic Hardlinks (0 Disk I/O)

In typical setups, Sonarr/Radarr copy multi-gigabyte media files from torrent folders to media libraries, doubling disk usage and locking mechanical HDDs with heavy I/O.

This blueprint uses a **single ext4 mount**:
```yaml
volumes:
  - /mnt/hdd/data:/data
```
Directory structure inside `/data`:
```
/data/
├── torrents/
│   ├── movies/
│   └── tv/
└── media/
    ├── movies/
    └── tv/
```
Because torrents and media share the exact same root mount, moves and hardlinks take **0.001 seconds**, use **0 extra bytes**, and produce **0 disk I/O**.

---

## 🛡️ TMDB DPI SNI Interceptor (`tmdb-interceptor.js`)

Indian and regional ISPs (Jio, Airtel, ACT) enforce Deep Packet Inspection TLS handshakes resets (`ECONNRESET`) on `api.themoviedb.org`, breaking Seerr movie posters and search.

This blueprint injects `config/seerr/tmdb-interceptor.js` via:
* Set `SEERR_NODE_OPTIONS=--dns-result-order=ipv4first` (the default) so Seerr never fails with IPv6 `ENETUNREACH` on IPv4-only Docker bridges. When an ISP resets TLS to `api.themoviedb.org`, enable `ENABLE_TMDB_BYPASS=true` and append `--require /app/config/tmdb-interceptor.js`:
```yaml
environment:
  - NODE_OPTIONS=--dns-result-order=ipv4first --require /app/config/tmdb-interceptor.js
```
It transparently patches Node.js `https.request`, `http.request`, and `globalThis.fetch` to rewrite requests to `api.tmdb.org`, resolving the issue with zero code changes to Seerr itself.

---

## 🤖 Smart Title-Verified Auto-Import (`scripts/auto_import.py`)

When an open indexer attaches the right IMDb/TMDB ID but a release uploader mangles the title (for example prepending a franchise prefix like `007 James Bond Quantum of Solace 2008 1080p -Ozlem`), Radarr/Sonarr holds the finished torrent at `Manual Import required` (`matched to movie by ID`).

This module hardens against that in two layers:
* **Grab prevention ([`scripts/wire_arr.py`](scripts/wire_arr.py)):** configures qBittorrent excluded payload extensions (`*.exe`, `*.bat`, `*.scr`, etc.), and lowers default Prowlarr priority of unmoderated public trackers (`The Pirate Bay` → `45`) when cleaner indexers exist. Known filename-mangling uploaders (`Ozlem`) are rejected by the profile pack's `Junk · Banned uploaders` format (see [Release profiles](#-release-profiles)).
* **Safe auto-resolver ([`scripts/auto_import.py`](scripts/auto_import.py)):** polls Radarr/Sonarr queues every 3 minutes via [`host/cron/mediaserver-autoimport`](host/cron/mediaserver-autoimport), verifies single-file non-sample integrity, rejects non-safe blocks, and only triggers `ManualImport` when the target movie/series normalized title matches inside the downloaded file or folder name:
```bash
python3 scripts/auto_import.py --config-dir ./config --once --dry-run
```

---

## 🩺 Download Doctor (`scripts/download_doctor.py`)

Radarr and Sonarr wait forever for a torrent that will never finish. The Doctor checks every 10 minutes ([`host/cron/mediaserver-download-doctor`](host/cron/mediaserver-download-doctor)) and replaces downloads stuck on metadata, dead swarms and endless stalls **through the app's queue** (remove, blocklist, search again), so the app grabs its next-best release. Patience counts awake time only; seeding, private, `keep`-tagged and hand-added torrents are never touched; a circuit breaker, rate limits and a per-title cap keep it safe, and the first 7 days are watch-only. A daily sweep asks the apps to search 10 titles below their profile's upgrade line (oversized first), and a monthly job prunes old blocklist entries. Oversized TV seasons (over 30 MB per minute) are replaced by smaller packs or episodes one title at a time, with the old files deleted only after a verified import, and a weekly report lists space that could be reclaimed. The same import path takes a release you chose yourself (a dashboard's `better_copy` request in `overrides.d`, for a film or a season, bigger or smaller), and can first remove it from the blocklist for a retry.

```bash
python3 scripts/download_doctor.py --job stuck,sweep --config-dir ./config --env-file .env --state-dir /tmp/doctor-test --dry-run --json
```

`MEDIA_STUCK_DOWNLOADS=off` switches it off. The full guide: [Download Doctor](https://github.com/RAM-MAHESHWARI24/homelab-blueprint/blob/main/docs/DOWNLOAD_DOCTOR.md).

---

## 🚀 Quickstart

### 1. Requirements
* Docker & Docker Compose v2+
* Storage mounted at `/mnt/hdd/data` (or your chosen path)

### 2. Install on its own

```bash
git clone https://github.com/RAM-MAHESHWARI24/homelab-mediaserver.git
cd homelab-mediaserver
./install.sh --data-dir /mnt/hdd/data     # add --byparr for the Byparr proxy
```

`install.sh` creates `.env` with generated passwords, builds the data tree (`torrents/` and `media/` on one filesystem so imports are hardlinks), seeds qBittorrent, starts the stack, waits until every container is healthy, and wires the apps together with [`scripts/wire_arr.py`](scripts/wire_arr.py). It prints the credentials at the end. Re-running it is safe.

It adds no indexers. Pick them in Prowlarr; which indexers you use, and whether they are legal where you live, is up to you.

### 3. Inside homelab-blueprint
The [homelab-blueprint](https://github.com/RAM-MAHESHWARI24/homelab-blueprint) installer does the same from its browser wizard, and its Control Hub adds an indexer picker over Prowlarr's own list.

---

## 🎚️ Release profiles

Radarr and Sonarr compare quality position first and custom-format score second, long before seeders. The profile pack in [`profiles/`](profiles/README.md) puts every acceptable quality in one group (1080p; the Family profile adds 720p) and lets scores decide: 1080p, your second audio language, HEVC, a compact size band and the source; junk, theatre recordings, banned uploaders and codecs your TVs can't play are rejected. It also sets size limits, a soft-subtitle whitelist (`ESub`), the recycle bin, Prowlarr Full Sync and minimum seeders, and qBittorrent's "seed while it helps" limits.

`install.sh` applies it. Your choices are `MEDIA_*` keys in `.env`:

```bash
MEDIA_SECOND_LANGUAGE=Hindi           # empty = none; names in profiles/languages.json
MEDIA_DEFAULT_PROFILE=compact         # or family (1080p Family, needs a language)
MEDIA_CODECS=hevc                     # add av1, dv if your players decode them
MEDIA_SEEDING=while-it-helps          # or off
```

```bash
python3 scripts/wire_arr.py profiles apply   --config-dir ./config --env-file .env   # idempotent
python3 scripts/wire_arr.py profiles check   --config-dir ./config --env-file .env   # drift and manual steps; exit 1 when out of sync
python3 scripts/wire_arr.py profiles migrate --config-dir ./config --env-file .env --dry-run   # older setups
```

Only formats with the pack's prefixes (`Lang ·`, `Res ·`, `Junk ·`, ...) and the profiles `1080p Compact` and `1080p Family` are changed; your own formats and profiles are left alone. The full guide (ranking, every format and score, moving from Recyclarr, a "why isn't it downloading?" checklist): [release profiles and dual audio](https://github.com/RAM-MAHESHWARI24/homelab-blueprint/blob/main/docs/MEDIA_RELEASE_PROFILES.md). Watching on Android TVs from the Samba share: [playing over SMB with Nova](https://github.com/RAM-MAHESHWARI24/homelab-blueprint/blob/main/docs/SMB_PLAYBACK_WITH_NOVA.md).

Inside the blueprint, [`host/cron/mediaserver-profiles`](host/cron/mediaserver-profiles) runs `profiles check --status-file ...` every 30 minutes. The Control Hub's Release Profiles card shows the result (drift Re-apply fixes, and manual steps such as an app without a login) and can re-apply the pack, change the choices and move single titles to `1080p Family`.

**Using Recyclarr instead:** set `MEDIA_PROFILES=off` so the pack leaves profiles alone, and never run both against the same profiles. Recyclarr cannot define custom formats, so the language formats are not available that way.

---

## 💾 Settings Backup (`scripts/media_config_backup.py`)

Rebuilding Sonarr, Radarr, Prowlarr, Bazarr, Seerr and Jellyfin by hand after a disk failure
takes a day. The settings backup saves what cannot be downloaded again:

* every app's configuration and database (series and movie lists, quality profiles, indexers,
  Jellyfin users, libraries and watch history), qBittorrent's settings and torrent list;
* **not** logs, caches, transcodes, cover art (`MediaCover`) or Jellyfin's downloaded metadata
  images, which come back by themselves (set `INCLUDE_JELLYFIN_METADATA=1` to keep those too).

Databases are copied with SQLite's online backup API, so the apps keep running. A typical
install compresses to about 20 MB (`media_config_YYYYMMDD_HHMMSS.tar.zst`).

Each run: pre-flight (folder, rclone, the remote answers, `Media_Backup/` still exists after a
first good run, free space) → snapshot → archive → `rclone copy` to `<remote>Media_Backup/` and a
check that it arrived → retention: 3 archives locally; on the remote the newest 14 plus the first
of each of the last 12 months. Only `media_config_*` archives are ever deleted.

Progress and the last 30 runs are written to `status.json` next to the archives
(default `/var/lib/homelab/media-backups`). The Control Hub's backup card shows them, offers
**Back up now**, and alerts when a run fails or no good run happened for 26 hours.

Inside homelab-blueprint it is installed with the photo backup (same rclone remote) and runs
daily at 21:30 from `/etc/cron.d/media-backup`. On its own:

```bash
sudo GDRIVE_REMOTE=gdrive: MEDIA_APPDATA=/srv/homelab/appdata/mediaserver \
     python3 scripts/media_config_backup.py
```

**Restore:** stop the stack (`docker compose down`), unpack the archive over the settings folder
as root (`tar -I zstd -xpf media_config_....tar.zst -C /srv/homelab/appdata/mediaserver`, which
keeps the owner), start the stack again.

## 🖥️ Live Monitoring & Management
Once launched, the entire media pipeline is monitored in real-time by [Control Hub](https://github.com/RAM-MAHESHWARI24/control-hub):
* **Live Downloads:** qBittorrent ingest speeds, queue progress, and 1-click pause.
* **Port Matrix:** Real-time port connectivity prober for Jellyfin (8096), Seerr (5055), Sonarr (8989), Radarr (7878), Prowlarr (9696), and Bazarr (6767).
* **Container Logs:** recent logs for each container, read inline from the Service Matrix.

---

## 📄 License
MIT License. Part of [homelab-blueprint](https://github.com/RAM-MAHESHWARI24/homelab-blueprint).

# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [2.4.2] - 2027-01-02

### Fixed
- **Laptop hosts: clean shutdown on critical battery instead of `HybridSleep` → stuck `suspend`.** Added [system/power/99-homelab-poweroff.conf](system/power/99-homelab-poweroff.conf) (`CriticalPowerAction=PowerOff`) and `Deployment.step_power_policy()` in [setup/installer/deployer.py](setup/installer/deployer.py), which automatically installs the drop-in to `/etc/UPower/UPower.conf.d/` (`0644`), records it in the install manifest, and runs `systemctl try-restart upower.service` on hosts that expose a `Battery` under `/sys/class/power_supply/` (no-op on desktops/VMs without a battery, safe in `dry_run`).
  - **What happened:** During a mains power outage on a laptop server (Dell Inspiron 3542, ~15% battery health), Ethernet lost carrier (`r8152: carrier off`) and dropped its DHCPv6 lease. ~40 minutes later, when the battery reached `2%`, Ubuntu's default `UPower` policy (`CriticalPowerAction=HybridSleep`) triggered `hybrid-sleep`. Because swap (`4.0 GiB`) was smaller than RAM (`7.2 GiB`), hibernation failed (`PM: Image saving failed: -28` / `No space left on device`) and `systemd-sleep` fell back to deep `suspend`, leaving the server unresponsive until a manual reboot.
  - **How this avoids it:** Setting `CriticalPowerAction=PowerOff` ensures the host shuts down cleanly when the battery is critically low instead of entering a broken `HybridSleep` → `suspend` fallback, so the next boot starts fresh with clean filesystems and DHCP.

### Documentation
- Added **Laptop Host Battery Policy (UPower)** to [Power Management & RTC Wake Guide](docs/POWER_MANAGEMENT_RTCWAKE.md) and indexed `system/power/99-homelab-poweroff.conf` in [system/README.md](system/README.md), including manual install commands, `HandleLidSwitch=ignore`, and BIOS AC Recovery notes.

## [2.4.1] - 2026-12-25

Documentation release: only the reported version number changes in the code.

### Documentation
- [Networking: Tailscale & Samba](docs/NETWORKING_TAILSCALE_SAMBA.md): how to try a direct connection behind carrier-grade NAT by moving Tailscale to UDP port `3478`, with an automatic undo. Added a [case study](docs/TAILSCALE_CGNAT_EXCITEL_CASE_STUDY.md) of the Excitel and Airtel connection it was found on, including the measurements, what did not work and what is unproven.
- Corrected the BBR measurements in the same guide after a second round: BBR made seeking faster over a relay, but did not reliably raise throughput.

## [2.4.0] - 2026-12-25

### Added
- **Control Hub: unlinked media detector & alert (`unlinked_media`).** `homelab-storage-ops scan` and `apps/control-hub/core/unlinked_media.py` cross-check `/mnt/hdd/data/media/{movies,tv}` against Radarr and Sonarr to detect folder rename drift (`Folder Rename Drift`), untracked title drops, unimported bonus videos/samples (`Extra / Untracked Videos`), loose videos, and `.deletedByTMM/` leftovers. Surfaced via `GET /api/media/unlinked`, `/api/storage/overview` (`unlinked`), a new **Unlinked Media & Library Hygiene** panel under **System → Storage Breakdown**, and the `unlinked_media` alert rule.
- **Release profile pack: enforce pure offline XML Kodi/Nova metadata (`Kodi (XBMC) / Emby`).** Added `metadata` rules in `apps/mediaserver/profiles/settings.json` and `wire_arr.py` so Radarr and Sonarr write standalone XML `.nfo` files (`movieMetadataURL`, `seriesMetadataUrl`, and `seriesMetadataEpisodeGuide` off—preventing Kodi Combination-NFO internet scraping and trailing-URL XML parse errors in Nova Video Player) alongside local posters, fanart, season posters, and episode thumbnails. Also enforces `createEmptySeriesFolders: true` and `deleteEmptyFolders: false` in Sonarr so newly added shows immediately receive `tvshow.nfo` and series artwork.
- **Download Doctor: auto-discard orphaned `"Not a Custom Format upgrade"` queue holds.** `download_doctor.py --job stuck` now removes completed lower-scored duplicates sitting at `importPending` / `importBlocked` (`"Not a Custom Format upgrade"`) for more than 6 awake hours when no active `CompactJob` owns them and no other file in the download is still waiting to be imported (`removeFromClient=true&blocklist=false&skipRedownload=true`), without counting against the 3-strike `needs_attention` cap.

### Changed
- **Release profile pack: raised Sonarr 1080p maximum size limits (`90 / 85 / 75 / 75` MB/min).** Keeps `preferred` compact targets (`22 / 18 / 15 / 15` MB/min) unchanged so compact HEVC releases win whenever available, while allowing 3.5–4.5 GB/hr release-day 1080p H.264 streaming WEB-DLs to grab immediately and be shrunk later by `Download Doctor --job compact`.
- **Samba share template (`system/networking/homelab-shares.conf.example`): zero-copy `sendfile` & async I/O.** Enabled `use sendfile = yes`, `aio read size = 1`, and `aio write size = 1` on `[Media]` and `[Photos]` for lower copying overhead on the server. It does not speed up playback that is limited by the network.

### Fixed
- **Download Doctor compact replacement (`compact_replace.py`): Sonarr v4 `manualimport` `&seriesId=` bug.** Passing `seriesId` alongside `downloadId` caused Sonarr v4's `ManualImportController` to scan the existing series library folder instead of the downloaded torrent folder, falsely failing single-episode compact imports with episode-count mismatches. `manual_import()` now queries `downloadId` alone and verifies each file's mapped series ID.
- **Download Doctor compact replacement (`compact_replace.py`): sibling cleanup on failed multi-episode batches.** When one episode in a multi-episode compact batch fails or leaves the queue, `_cleanup_siblings()` now removes un-imported sibling queue items (`blocklist=false&skipRedownload=true`) instead of abandoning them at `importPending`.
- **Release profile pack (`wire_arr.py`): Sonarr v4 `PUT qualitydefinition/update` persistence.** `profiles apply` now sends the full merged quality-definition array rather than only modified entries, fixing silent no-op `HTTP 202` responses in Sonarr v4.

### Documentation
- Added [Media Library Linking, Hygiene & Space Optimization Guide](docs/MEDIA_LIBRARY_INTEGRITY.md) (cross-linked from [docs/README.md](docs/README.md), [STORAGE_AND_HARDLINKS.md](docs/STORAGE_AND_HARDLINKS.md), and [SMB_PLAYBACK_WITH_NOVA.md](docs/SMB_PLAYBACK_WITH_NOVA.md)) covering root causes of unlinked/orphaned media folders, non-destructive `*arr` path recovery, space optimization workflows, and single-writer prevention guardrails.
- Updated [Networking: Tailscale & Samba](docs/NETWORKING_TAILSCALE_SAMBA.md), [Playing over SMB with Nova Video Player](docs/SMB_PLAYBACK_WITH_NOVA.md), [Release Profiles](docs/MEDIA_RELEASE_PROFILES.md), and [Download Doctor](docs/DOWNLOAD_DOCTOR.md) with guidance on Tailscale relays (including measured BBR tuning for SMB) and overlapping subnets, Samba `sendfile`/`aio` and `server multi channel support` notes, pure offline XML NFO rules, and scene-title / timezone air-date diagnostics.

## [2.3.0] - 2026-12-15

### Added
- **Control Hub: Blueprint update channel.** The Updates card has **Blueprint channel: Stable / Develop**. Stable follows release tags as before. Develop offers the newest develop commit whose GitHub Actions checks all passed (newer commits still running or failed are listed, not offered), and **Update** moves the server to it through `homelab-update`. The helper checks again, as root, that the commit is on `origin/develop`, is newer than what runs, and passed its checks, then fast-forwards the `develop` branch (or moves a detached checkout), re-applies setup and restarts the hub. If that fails, it puts the old commit and branch back. Moving the checkout off a named branch, for example to a release tag while on `develop`, now asks first; the helper refuses it without `--allow-branch-switch`.
- **Control Hub: choose a better copy.** Each Library Insights row has **Choose a better copy**: the hub runs Radarr's or Sonarr's release search (it never grabs) and ranks every release that holds the whole film or season, including those the app rejects for size or an equal score, by a clean picture (the bitrate floors of **Low picture quality**), the second language, seeders, then the smallest size per hour. **Use this copy** hands the release to the Download Doctor, which grabs it on its next hourly run, follows it to a verified import (Sonarr seasons and now Radarr films) and checks the files; a chosen copy may be bigger than the old one. New endpoints: `POST /api/media/better/search`, `POST /api/media/better/choose`, `GET /api/media/better/status`.
- **Control Hub: blocklist with Retry.** A **Blocklist** section lists what Radarr and Sonarr will not grab again; **Retry** removes the entry and the Download Doctor grabs, imports and checks that release. New endpoints: `GET /api/media/blocklist`, `POST /api/media/blocklist/retry`.
- **Control Hub: low picture quality.** The library insights list now also flags seasons and films whose picture bitrate is under the floor for their resolution, codec and bit depth (dark scenes break into blocks below it), and standard-definition files on an HD profile, and says why on each row. Seasons are judged on their average. Before, only files below Sonarr's or Radarr's minimum size were listed, which missed a 720p 8-bit encode at 0.9 Mbps.
- Control Hub library insights show the media disk's free space after the downloads still in the queues finish.
- **Control Hub: media recycle bin in the Storage cleanup list.** It shows what Radarr and Sonarr moved aside, title by title, with size, date and whether each title's replacement is in the library. **Empty Verified Items** deletes only titles whose every video has a replacement (same folder, same `SxxEyy`), through the existing `homelab-storage-ops` helper, so no new sudoers line is needed. It also shows how much is still hard-linked from seeding torrents, which deleting does not free.
- **Control Hub: request tracker and cleanup suggestions.** **Apps → Requests & Cleanup** shows where each Seerr request is (*Downloading*, *Searching*, *Waiting for approval*, *Not out yet*, *Ready to watch*). **Why isn't it downloading?** runs the app's own search, which never grabs, and lists why each release was rejected. **Watched and can go** suggests films and whole seasons played to the end on the TVs more than 30 days ago, read from Nova Video Player's resume files. **Delete** unmonitors them and deletes the files through Radarr or Sonarr, into the recycle bin, after a confirmation; **Keep** tags them `keep`. New endpoints: `GET /api/media/tracker`, `POST /api/media/tracker/{id}/why`, `GET /api/media/cleanup`, `POST /api/media/cleanup/delete`, `POST /api/media/cleanup/keep`.
- **Control Hub: media activity feed.** **Overview → Live Activity** now lists downloads that need a manual import and Radarr's and Sonarr's health warnings, then the last 48 hours of downloads, one line per download with its latest state (*Ready to watch*, *Replaced*, *Downloading*, *Failed*), audio languages and quality. It is read from the apps' own history every minute, so nothing is set up inside the apps. New endpoint: `GET /api/media/activity` (also readable by the family role).
- **Control Hub: family notifications.** *"Ready to watch on the TV: Dune: Part Two (2024) · Hindi + English"* to a separate ntfy topic or Telegram chat when a new film or episode arrives. Upgrades and compact replacements are not announced, a season pack is one message, and quiet hours hold them. Set up in **Alerts → Family notifications**; new endpoint `POST /api/alerts/family/test`.
- **Release profile pack (`apps/mediaserver/profiles/`)** replaces Recyclarr. `wire_arr.py profiles apply|check|migrate` creates two profiles in Radarr and Sonarr: `1080p Compact` (the best 1080p, 1080p only; dual audio preferred) and `1080p Family` (requires a second audio language, accepts 720p, rejects releases without that language; an untagged release of a title in that language counts as having it). Both put every acceptable quality in one `HD` group, so untagged "1080p" uploads no longer outrank BluRay and WEB releases, and let custom-format scores decide: 1080p, the second language, HEVC, a compact size band and the source. Small tie-breakers (HEVC, source, season pack, repack) stay below the upgrade step, so a bigger file never replaces a smaller one for its codec alone. Junk and theatre recordings, banned uploaders, commentary editions, AV1 and Dolby Vision without HDR10 are rejected. The pack also sets size limits, Radarr's soft-subtitle whitelist (`ESub`), the recycle bin, a delay-profile bypass for near-perfect releases, Prowlarr Full Sync and minimum seeders 4, and qBittorrent's "seed while it helps" limits, queue limits, evening upload limit, public tracker list and excluded file names. Only objects with the pack's name prefixes are changed. TRaSH Guides formats are vendored with their upstream commit and licence, and a weekly workflow (`trash-sync.yml`) opens a pull request when they change. A corpus test checks every regex against real release titles. See [ADR-0004](docs/adr/0004-repo-owned-release-profiles.md) and the [release profiles guide](docs/MEDIA_RELEASE_PROFILES.md).
- **Setup Wizard "Release preferences" step:** second audio language, default profile, what the players decode, seeding, stuck-download handling, and a switch to leave profiles to another tool. Answers go to `config.json` and `mediaserver.env` (`MEDIA_*`); `/api/deploy` rejects invalid ones with HTTP 400. Express mode asks for the language only.
- **Download Doctor (`apps/mediaserver/scripts/download_doctor.py`)**: replaces downloads stuck on metadata, dead swarms and endless stalls through the Radarr/Sonarr queue (remove, blocklist, search again), so the apps grab the next-best release. Strikes count awake time only and persist across restarts; no strikes right after wake-up or while qBittorrent is offline; seeding, private, `keep`-tagged and hand-added torrents are never touched; circuit breaker, 3 per run and 15 per day, and "needs attention" after 3 replacements of one title in 7 days. Watch-only for the first 7 days. A daily sweep searches 10 titles below their profile's upgrade line (it reads file scores itself: Radarr's Cutoff Unmet list ignores custom-format cutoffs), and a monthly job prunes blocklist entries older than 60 days. The installer schedules it; `MEDIA_STUCK_DOWNLOADS=off` switches it off. See [ADR-0005](docs/adr/0005-download-doctor.md) and the [guide](docs/DOWNLOAD_DOCTOR.md).
- **Compact replacement of oversized TV** (Download Doctor `--job compact`): oversized seasons on `1080p Compact` (over 30 MB per minute) are replaced by 1080p releases at least 35% smaller, found with Sonarr's own search. Season packs with 10 seeders are preferred, otherwise single episodes. The old files go to the recycle bin only during the import of their replacements (Sonarr's own import when the new file scores higher, otherwise a verified manual import), and the GB saved are recorded. One title at a time, 20 GB headroom, paused while a video plays from the share. Plus a weekly space report (report only).
- Guide: [playing over SMB with Nova Video Player](docs/SMB_PLAYBACK_WITH_NOVA.md) (NFO metadata owned by Radarr/Sonarr, audio and subtitle language, codecs, resume files).
- **Control Hub: unified media queue and Download Doctor card.** Each torrent Radarr or Sonarr owns shows the app's clean title (a season pack is one row), profile, quality, score, languages, indexer, the swarm (seeds, peers, availability) and the Download Doctor's countdown, with **Replace now**, **Remove only**, **Protect**, **Give 24 h more** and **Open in Radarr/Sonarr**. A new Apps card shows the Doctor's mode, the downloads it is watching, recent replacements with their outcome (imported, and how fast) and the daily sweep. The Doctor reads protect / extend overrides from `overrides.d/*.json` as well as `overrides.json`; the installer makes `overrides.d` writable for the hub. New endpoints: `GET /api/media/queue`, `GET /api/media/doctor`, `POST /api/media/doctor/{download_id}/{action}`.
- **Control Hub: Release Profiles card.** A 30-minute root cron job (`profiles check --status-file`) compares Radarr, Sonarr, Prowlarr and qBittorrent with the profile pack. The card shows the pack version, your release choices, the last re-apply and drift in two groups:
  - **differences Re-apply fixes:** quality order, scores, the Radarr profile language, the soft-subtitle whitelist, size limits, Prowlarr Full Sync and seeders, Redownload Failed, the recycle bin and the qBittorrent settings;
  - **items that need a manual step**, each with the step: old `1080p Balanced` profiles and pre-pack formats, an enabled blackhole download client, or a profile whose minimum score no release can reach.

  **Check now** and **Re-apply** go through a new root helper, `homelab-media-profiles` (two sudoers lines). **Change release preferences** edits the wizard's choices (language, default profile, codecs, seeding, stuck downloads), re-applies, and makes a new default profile Seerr's default too. New endpoints: `GET /api/media/profiles`, `POST /api/media/profiles/apply`, `POST /api/media/profiles/check`, `PUT /api/media/profiles/preferences`.
- **Per-title `1080p Family` switch.** **Move to 1080p Family** (or back to Compact) on app-owned downloads, the wanted list and the card's title search moves a movie or series between the two profiles and searches at once. New endpoints: `GET /api/media/titles`, `POST /api/media/titles/{kind}/{id}/profile`.
- **Control Hub: seven media alert rules:**
  - a download the Download Doctor gave up on;
  - the Doctor's circuit breaker;
  - release profiles drifting for more than an hour;
  - an indexer with under 30% of its last 20 finished grabs imported, or one Prowlarr has paused;
  - a new import with neither the original nor the second language;
  - a new import in AV1 or Dolby Vision without an HDR fallback;
  - the media disk projected full within 30 days.
- The profile pack switches on Radarr's and Sonarr's **Redownload Failed** (both options), which the Download Doctor's replacements rely on. `profiles check` also reports the manual steps above.
- **Control Hub: now playing on the TVs.** The hub reads `smbstatus --json` (Samba 4.17+) and shows each video open on the Samba share as *"Living Room TV is playing Dune Part Two (2024)"* in **Overview → Live Activity** and the System view's connections list. TV names come from the TV auto-updater (nickname, else profile name), so other devices show their IP. Share connections are grouped per device, with the number of files open, and a mapped drive with nothing open shows as idle. New sudoers line: `smbstatus --json` (`-S` stays as the fallback). `/api/storage/operations` and `/api/network/speed` gain `smb_now_playing` and `smb_open_files_supported`.
- **Control Hub: Library Insights card and indexer scoreboard** (Apps view). From Radarr's and Sonarr's media info:
  - dual-audio coverage, and the films without the second language;
  - files with audio in neither the original nor the second language;
  - files below the app's minimum size for their quality;
  - files the TVs may not play (AV1, Dolby Vision without HDR10);
  - oversized titles on the compact profile with the space a compact copy would free and the compact job's progress;
  - the media disk forecast.

  Rows have **Search for a better copy**. TV seasons also have **Find compact version now** and **Never compact** / **Allow compact** (Sonarr's `keep` tag). The indexer scoreboard shows grabs, import rate, downloads the Download Doctor replaced and median time to import per indexer over 30 days, and suggests Prowlarr priorities; **Apply** changes one after a confirmation. New endpoints: `GET /api/media/insights`, `POST /api/media/insights/search`, `POST /api/media/insights/compact`, `GET /api/media/indexers/scoreboard`, `POST /api/media/indexers/{id}/priority`.
- Download Doctor: the compact job reads `compact_next` requests from the overrides files and searches a requested season on its next run.

### Changed
- **Control Hub sizes are decimal everywhere.** Disk, storage, backup, download and speed figures used 1024-based units labelled GB and MB, while the media cards used decimal GB, so the same disk showed two different numbers. All now use 1 GB = 10^9 bytes, as drives are labelled; RAM stays in GiB. The media disk history chart shows a one-time step of about 7% at the change.
- **Release profile pack: Bazarr.** `profiles apply` (and **Re-apply**) adds the Podnapisi and Gestdown subtitle providers to the ones you have (never removing any) and switches subtitle upgrades on. Languages, language profiles and minimum scores are untouched; provider logins in Bazarr's settings are never read out or printed. `--skip bazarr` leaves it out.
- **TV auto-updater: no made-up TVs.** The example config and the built-in defaults no longer list sample TVs (*Living Room*, *Bedroom*, *Guest Room*), so a new install no longer shows TVs that do not exist, each stuck at "pending". TVs come from the Add-a-TV wizard or the setup wizard's TV addresses. Re-rendering `tv-autoupdater.json` keeps the TVs already in it. The name given in the wizard, or a rename, is now the TV's nickname, so it shows instead of the detected model. Removing a TV also clears its saved model details and state, and a removed TV no longer comes back from the config file's list.
- **Release profile pack: app hygiene.** `profiles apply` (and **Re-apply** on the Control Hub) now switches off enabled blackhole download clients, sets Radarr films with minimum availability `tba` to `released`, and requires the app's login on the local network too in Radarr, Sonarr and Prowlarr. That clears their *"Allowed Hosts is not configured"* warning without a host list that breaks when the server's address changes. An app with no login is listed as a manual step instead, and a blackhole client is no longer one. The pack never prints the host settings, which carry the stored password hash.
- Dependabot now opens its pull requests against `develop` (`main` only receives release merges). Folded in its three open updates: Valkey 9 image digest (photo app), `softprops/action-gh-release` v3 and `actions/upload-artifact` v7 (both now run on Node 24).
- **Sleep Guard: an idle mapped share no longer keeps the server awake.** The SMB guard now defers the nightly suspend only while a file is open on a share: a TV playing a video, or a PC copying files. Directory handles don't count, so a PC with the share mapped as a drive letter, or a TV left in Nova's file browser, no longer defers sleep. Samba before 4.17 has no `--json`; there, only an open video file in `smbstatus -L` defers. Its log line names the file.
- **Control Hub: deletes go through the apps.** Deleting a download Radarr or Sonarr owns removes it through that app's queue (remove, blocklist, search again), so the app picks another release; only manual torrents are deleted in qBittorrent. Download names are HTML-decoded, and stalled or metadata-stuck torrents count as stalled instead of active.
- **Control Hub media views and the Jellyfin sleep guard now work on every install.** `wire_arr.py hub-keys` (run by the installer) writes the Radarr, Sonarr, Seerr and Jellyfin API keys to `/etc/homelab/*.key` (0640 root:homelab), and the hub reads them. Before, `control-hub.env` had none of them, so the calendar, wanted, requests and recently-added views reported "not configured", and Jellyfin playback could not defer the nightly suspend.
- `wire_arr.py wire` moves Prowlarr's existing app links to Full Sync, so indexer priorities reach Radarr and Sonarr, and wires the download clients to the apps' default categories `radarr` and `tv-sonarr` (an existing `movies`/`tv` pair is left alone).
- Seerr is registered after the profiles are applied, with the chosen default profile.
- The schema migrator adds `MEDIA_PROFILES=off` to an existing install's `mediaserver.env`: an upgraded server keeps its current profiles until its owner runs `profiles migrate`.

### Fixed
- Control Hub disk fill forecast and `disk_forecast` alert: Library Insights, the `disk_forecast` alert collector, and the monthly report queried `storage_history.json` under `HDD_DATA` (such as `/mnt/hdd/data`) while System Vitals recorded samples under the resolved mount root (`/mnt/hdd`), leaving the forecast stuck at *"Collecting disk usage history"*. All callers now resolve the mount root consistently, `compute_fill_forecast()` also falls back across mount/data-dir variants, and the background telemetry worker keeps `storage_history.json` populated every 6 hours even when no dashboard tab is open.
- Control Hub library insights: a picture bitrate just under its floor reads "just under 1.0 Mbps" instead of "about 1.0 Mbps; clean needs 1.0 Mbps or more".
- Control Hub library insights read Sonarr's runtime under an hour (`43:15`) correctly. It was taken as unreadable, so every episode used the series' nominal runtime, which skewed MB/min for specials and short episodes.
- Download Doctor compact replacement: a release whose files fail the import check (seen live: a "Season 02" pack holding season 3) is now removed and blocklisted at once. Before, it stayed in the queue, was held again every hour, and blocked all compacting for up to 7 days.
- Download Doctor compact replacement no longer reports a working download as failed when qBittorrent renames it. Once the client has the torrent's metadata, Sonarr's queue shows the torrent's own name instead of the search title (seen live: *Succession* S04 and *12 Monkeys* S04), and the job took that as "left the queue without importing". Sonarr imported both packs itself, but the attempts counted as failures and their savings were never added. The job now also matches the queue by download id, read from the grab in Sonarr's history.
- **TV auto-updater: TVs anywhere on the LAN are found.** The Add-a-TV wizard's **Scan LAN** swept only `dhcp_scan_range` (.30–.120 in the old template), so a TV at .128 never showed up and had to be typed in. It now sweeps the whole /24, and the default range for known TVs is the whole /24 too. A TV whose DHCP address changed while it had nothing to install was never looked for, and the dashboard showed it offline for good; each scheduled run now looks for active TVs that don't answer at their last address, at most once an hour.
- Control Hub: counts of 0 showed blank across the dashboard (`escapeHtml` dropped every falsy value); they now show `0`.
- Control Hub cleanup suggestions: a title's age counts from its latest play of any kind, so a film or season someone started again recently is not suggested.
- Control Hub: after one failed or slow `smbstatus --json` call, the hub stopped seeing open files on the share for an hour. It now retries after 5 minutes and allows 5 s for an answer.
- `homelab-config-apply` failed on every installed server (`No module named 'core'`): the copy in `/usr/local/sbin` looked for the checkout next to itself. It now uses the install manifest. On an install upgraded from before the Release preferences step, a settings change no longer resets the release choices in `mediaserver.env` to the defaults (such as dropping the second language): they are first taken from the current file.
- Control Hub: the Home Assistant YAML snippet on the System view can be focused and scrolled with the keyboard (WCAG 2.2 "scrollable region focusable", found by a live axe-core check).

### Removed
- The Recyclarr example (`apps/mediaserver/recyclarr/`) and its README section. It ranked `HDTV-1080p` highest and its daily sync reverted fixes; the guide keeps a short "using Recyclarr instead" note.
- The `Ozlem` restriction in `wire_arr.py`: `/api/v3/restriction` no longer exists in Radarr 7 or Sonarr 4, so it did nothing. The pack's `Junk · Banned uploaders` format replaces it.
- `scripts/setup_sonarr_season_preference.py` (used `requests` and title-regex season formats); TRaSH's Season Pack format in the pack replaces it.
- `RECYCLARR_LOG_FILE` from the Control Hub env template (the Schedules card still shows Recyclarr when it is installed).

## [2.2.0] - 2026-11-28

### Added
- **Control Hub Operations Console redesign (Pivot A–C, PRs `#56`–`#65`):** Restructured the dashboard into a 5-view hash-routed workspace (`Overview`, `Apps`, `Backups`, `TVs`, `System`) using the Hallmark `Console` design system (`console: graphite` dark, `console: paper` light), self-hosted offline `.woff2` fonts (`Host Grotesk` & `Atkinson Hyperlegible Mono`), collapsible icon-rail navigation, hairline-divided benches/ledgers, and zero fake or fallback telemetry.
- **Update Centre & Auto-Patch Policy (Phase 2C, PRs `#66`–`#67`):** Compares running Compose tags and Blueprint release versions against GitHub releases, surfaces major-upgrade warnings, and runs one-click container updates or blueprint self-updates with pre-update config backup and automatic health rollback via `homelab-update`.
- **Guided Add-a-TV Wizard & Fleet CRUD (Phase 2D, PR `#68`):** Phone-friendly ADB onboarding wizard with LAN scan, live pairing prompt detection, model/Android probe, nickname/IP edits, connection tests, pause toggle, and removal stored in `tv_profiles.json`.
- **Container Lifecycle & Inline Log Drawer (Phase 2E, PR `#69`):** Live Docker healthcheck badges, version tags, restart counts, streaming-aware confirmations before stop/restart, and a searchable inline container log drawer.
- **Media & Photo Management Hubs (Phase 3A–3B, PRs `#70`–`#72`):** Per-torrent pause/resume/delete/priority and evening speed schedules; Prowlarr indexer diagnostics and live tests; Seerr request approve/decline; Radarr/Sonarr 7-day calendar and Jellyfin library scans; Immich per-user storage, live ML schedule editor, BullMQ queue visibility, Face-to-XMP status, and folder health checks.
- **Storage Analytics, Safe Config Apply, Network & Schedules (Phase 3C–3F, PRs `#73`, `#74`, `#77`, `#78`):** Per-folder storage breakdown and 30-day fill forecast (`homelab-storage-sizes.timer`), one-click safe cleanups and SMART disk health (`homelab-storage-ops`), audited diff-preview/undo Settings editor (`homelab-config-apply`) + redacted support bundle and manifest viewer, NIC duplex/Tailscale/port-map diagnostics with 120 s Netplan IP confirmation, and a unified editable schedule manager with sleep-window clash detection.
- **Access Control, Remote HTTPS, PWA, History, Customization & Integrations (Phase 3G & Phase 4A–4F, PRs `#79`–`#82`):** Per-device server-side session management, optional RFC 6238 owner TOTP with recovery codes, read-only LAN Family View, Tailscale Serve HTTPS integration + onboarding guide (`docs/TAILSCALE_REMOTE_HTTPS.md`), installable offline PWA + Web Notifications, 24h/7d/30d telemetry history charts + Sleep Guard kWh/CO₂ savings report, WCAG AAA High-Contrast theme, English/Hindi localization, per-device card layout customizer + Wall Kiosk mode, Home Assistant REST sensor export, NUT UPS monitoring, scoped bearer API tokens, unified Troubleshoot runner, and contextual How-To guides.
- **Title-Verified Media Auto-Import & Queue Hardening (`apps/mediaserver`, PRs `#75`–`#76`):** Added `scripts/auto_import.py` and `wire_arr.py` hardening to resolve Radarr/Sonarr ID-matched manual imports when normalized titles verify safely, configure qBittorrent v5 excluded payload extensions, deprioritize unmoderated trackers, and default Seerr `NODE_OPTIONS` to `--dns-result-order=ipv4first`.
- **Change remote** on the backup card: pick another rclone remote (and folder), test it, and switch the photo and media settings backups to it, without editing files on the server. A root helper (`/usr/local/sbin/homelab-backup-remote`, one sudoers line) does the checking and the edits.
- Monthly restore test of the photo backup (first Sunday, 11:00): the newest database dump is downloaded from the remote, restored into a throwaway database from the live image, and the photos counted against the dump. The result is on the backup card, with **Run restore test now**, and a failure sends a critical alert.
- Nightly off-site backup of the media apps' settings (21:30, with the photo backup's remote): Sonarr, Radarr, Prowlarr, Bazarr, Seerr and Jellyfin databases and configuration plus qBittorrent's settings and torrent list, copied with SQLite's online backup API so nothing stops. Logs, caches and re-downloadable artwork are left out (about 20 MB instead of 1.8 GB). Same pre-flight checks, retention, history and alerts as the photo backup, and a **Back up now** button on the backup card.
- Photo backup health (Control Hub Phase 2A). The backup script runs pre-flight checks before anything else and stops with a clear reason if the remote does not answer, a backup folder on it went missing, the photo folder is empty (an unmounted disk), or there is not enough space. It records transfer totals, retention and the last 30 runs in `status.json`, and never runs twice at once.
- Retention for database dumps: 3 on the server, and on the remote the newest 14 plus the first of each of the last 12 months (profile keys `photo_backup_keep_local`, `photo_backup_keep_remote`, `photo_backup_keep_monthly`). Only files the nightly script names are deleted.
- The backup card shows the last good run and its age, the next run, the last 7 runs, the failed pre-flight checks and what retention will delete next. It turns red when the last run failed or was interrupted, or the last good run is older than 26 hours, and the log refreshes live during a run.
- Install profile keys `photo_external_mount_path` and `photo_external_mount_mode` set where and how the photo server mounts the external library. Defaults stay `/mnt/media` and read-only. A library moved from another install keeps the paths its database recorded.
- Alerts (Control Hub Phase 2B): ntfy, Telegram, Discord or email when the photo backup fails, is interrupted or is older than 26 hours, the backup remote stops answering, a disk passes 85% or 95%, an app is stopped or unhealthy for 5 minutes, the CPU stays above 80 °C, a TV app update fails, or dashboard sign-ins are locked out. Each alert is sent once, repeated daily while open and followed by "Resolved"; quiet hours hold non-critical alerts until morning. Set up under Alerts in the dashboard, with a test button per channel.
- TVs in the Control Hub can be given a nickname. Without one, a TV is shown by the model it reports itself (for example "Xiaomi MIBOX4"). Hovering over the name shows a summary; clicking it shows manufacturer, codename, Android version, the TV's own name, address and last seen, and lets you rename it.

### Changed
- The installer checks the photo backup remote with `rclone lsd` and refuses the module with rclone's error if it does not answer, instead of installing a job that fails every night. A missing `rclone` is now an error, not a warning.
- The Control Hub works on phones and with a keyboard or screen reader: one responsive layout with three breakpoints and no `!important` rules, a compact header with a menu, bottom tabs on phones, collapsible cards, 44 px tap targets, 12 px minimum text, accessible dialogs (focus trap, Esc, focus return), landmarks, a skip link, a visible focus ring, a live region for toasts and reduced motion. "Hover Only" refresh is gone: visible cards refresh on a timer and hidden tabs pause.
- CI runs the Control Hub in a browser at 360, 820 and 1366 px and fails on sideways scrolling, clipped controls, small tap targets or serious axe-core findings, and a test fails if any endpoint returns one of the old invented figures.
- The Control Hub asks for a password instead of the access token. By default it is the master password from setup (profile key `control_hub_password` sets another), each browser signs in once with a long-lived HttpOnly cookie, and it can be changed under Account in the dashboard or with `sudo ./setup.sh password`. Changing it signs other devices out. The API token still works for scripts and CI, and is accepted at the sign-in prompt.
- Pinned images now match what the existing server already runs, so moving that server to v2 does not downgrade any app: Radarr 7.0.3, Prowlarr 3.0.2, Seerr 3.5.2 and Noodle Gallery 5.11.1. These apps migrate their databases forward and cannot open them after a downgrade.
- The optional Byparr proxy is pinned to 3.1.1. The old 1.0.7 pin had no amd64 image, so the profile could not start on a PC.
- The gallery machine-learning service sets `MACHINE_LEARNING_MODEL_REVISION: v2`, as the upstream v5 compose file does.

### Fixed
- After switching to another backup remote, the first backup would have stopped with "folder missing although earlier runs wrote to it". Both backups now remember which remote their last good run used.
- The TV card showed a model taken from the first entry of the profile's model list ("SHIELD" for a Mi Box) and showed offline TVs as up to date. It now shows the model the TV reports (or none until it has been online), and an offline TV's versions say "when last seen". The model is read after `adb connect`, so it is also found for a TV the server has not talked to since a restart.
- A backup started with "Run backup now" ran inside the Control Hub's service, so restarting the Control Hub killed it and the hub's 100 MB memory cap applied to the database dump and rclone. The script now moves itself into its own transient systemd unit (`photo-backup-<time>`).
- The Control Hub no longer shows invented numbers. Backup, Google Drive, photo library, speed test, storage split, service ping and TV figures come from real data, or say "Unknown" with the reason. Backup status starts as unknown and turns green only from a real result: the photo backup script now writes `status.json` (0644, atomic) next to its log, and the dashboard reads it without `sudo rclone`.
- The Control Hub reads the photo backup from `/var/lib/homelab/photo-backups` by default, matches the v2 log line `Starting Immich Backup:`, and gets `GDRIVE_REMOTE`, `HDD_MEMORIES` and `TZ` from the installer. Times use the host time zone instead of a fixed IST.
- Media and photo folder sizes are measured with `du` at low priority in the background, cached to disk and refreshed hourly, instead of a fixed 75/20/5 split.
- The Service Matrix, its filter counts and the footer list only the containers that exist on the host. Restarting a container no longer calls `sudo docker`, which the sudoers file does not allow.
- The service user `homelab` gets a home directory (`/var/lib/homelab/home`) so its ADB key survives a reboot, and the Control Hub unit and TV cron job set `HOME` to it. The installer creates the directory itself rather than copying `/etc/skel`.
- "Run backup now" in the Control Hub used the default `gdrive:` remote and failed, because sudo clears the settings cron passes in. The backup script now reads any unset setting from `/etc/cron.d/immich-backup`.
- The TV auto-updater no longer writes each log line twice under cron, and names the configured TVs instead of three fixed models. It logs through its own logger, so the Control Hub (which imports it for TV status) no longer writes its HTTP access log into `tv-autoupdater.log`.
- qBittorrent 5.3 logins (HTTP 204) and the v2 Samba shares are recognised by the live telemetry; the static IP dialog says 120 s, matching the revert timer.
- The installer crashed on Python 3.14 (Ubuntu 26.04): `setup/token.py` shadowed the standard `token` module once argparse started importing it. The file is now `setup/token_cli.py`, a test refuses files named after standard modules, and CI also runs on Python 3.14.
- The Control Hub could not be installed on Ubuntu 26.04, whose sudo-rs rejects the wildcard in `--on-calendar=*`. Tonight's sleep override now runs through `/usr/local/sbin/server-suspend-override.sh`, which validates the time, and a test checks the sudoers template against sudo-rs rules.
- The optional Byparr container never turned healthy during install: its image checks every 15 minutes. The compose file now checks every 30 seconds.
- `docs/INSTALL_ON_EXISTING_SERVER.md` explains how to keep an existing photo database whose password was a default.

## [2.1.1] - 2026-11-21

### Fixed
- The Control Hub, Setup Wizard, installer and API spec reported version 2.0.0 in v2.1.0.

### Added
- A test that fails when the reported version strings and the newest changelog release disagree.

## [2.1.0] - 2026-11-21

### Added
- Four modules are published as their own read-only repositories on every release: [control-hub](https://github.com/RAM-MAHESHWARI24/control-hub), [homelab-mediaserver](https://github.com/RAM-MAHESHWARI24/homelab-mediaserver), [noodle-gallery-tools](https://github.com/RAM-MAHESHWARI24/noodle-gallery-tools) and [tv-autoupdater](https://github.com/RAM-MAHESHWARI24/tv-autoupdater). See [docs/RELEASING.md](docs/RELEASING.md).
- Each published module has its own `install.sh` for use without the blueprint, a `ci.sh` and a `module.json`.
- A module contract test and a CI job that runs each module's checks in an isolated copy.

### Changed
- `apps/tv-updater` is now `apps/tv-autoupdater`.
- Host scripts and cron templates moved from `system/` into the module they belong to. Installed paths on the server are unchanged.
- The Control Hub's TV card is hidden unless the TV auto-updater is installed.

### Fixed
- The Control Hub's backup card read the old `/opt/immich/backups` path instead of the folder the photo backup writes to.
- The Control Hub container could not reach qBittorrent on the host.
- The media stack and photo tools no longer ship a regional time zone or a server-specific backup path as defaults.

## [2.0.0] - 2026-11-15

A rewrite of the installer around a single goal: a fresh Ubuntu server installed from the browser comes up fully wired.

### Added
- Bearer-token authentication for the Setup Wizard (one-time token in the printed link) and the Control Hub (`sudo ./setup.sh token [--rotate]`).
- Automatic wiring of the media stack by `wire_arr.py`: qBittorrent password seeding, download clients, root folders, Prowlarr app sync, Jellyfin startup and libraries, Seerr setup.
- Indexer picker in the Control Hub over Prowlarr's own definition list, with nothing pre-selected.
- Static-IP changes guarded by a systemd revert timer and confirmed from the new address.
- Install manifest at `/var/lib/homelab/installed.json`; `teardown.sh` removes exactly what was installed.
- Opt-in modules: photo ML schedule, photo backup, Samba shares, Tailscale forwarding, Byparr, TMDB bypass, container DNS override.
- Post-wake hooks in `/etc/server-suspend.d/`, with an Arr recovery hook from the media module.
- TV auto-updater verifies each APK's signing certificate against pinned fingerprints.
- Optional image pins for an existing photo library (`photos_server_image`, `photos_ml_image`).
- Pinned container images, healthchecks, Dependabot, and a CI job that performs a real install, checks the wiring and tears it down again.
- A Playwright test that installs on a fresh VM through the browser, including a static-IP change. See the [v2.0.0 Test Report](docs/V2_TEST_REPORT.md).

### Changed
- Configuration moved to `/etc/homelab/`, container data to `/srv/homelab/appdata/`, state to `/var/lib/homelab/`.
- The Control Hub runs as the unprivileged `homelab` user with an exact-argument sudoers file.
- Defaults are neutral: timezone and network interface are detected, regional workarounds are opt-in.
- `bootstrap.sh` installs the latest release tag by default.

### Fixed
- Static IP changes from the wizard or Control Hub now take effect on hosts where cloud-init configures the interface, use the interface's real prefix instead of assuming /24, and no longer cut off the browser's request before the confirm step.
- The install no longer fails on slow hardware when an app's first start takes several minutes.
- The static-IP confirm button in the install dialog is reachable on any screen size.

### Removed
- Watchtower; images are updated through Dependabot pull requests.
- Shipped default passwords.
- HD Streamz from the TV updater; only official GitHub release sources remain.
- The `RootFS` Samba share.

## [1.1.0]

Earlier releases predate this changelog.

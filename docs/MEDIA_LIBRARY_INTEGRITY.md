# Media Library Linking, Hygiene & Space Optimization Guide

> How orphaned and unlinked folders happen inside `/mnt/hdd/data/media/`, how to re-link them without re-downloading, how to reclaim space safely, and the guardrails that keep Radarr, Sonarr, Nova Video Player, and Control Hub in sync.

---

## 1. Why Media Becomes Unlinked ("Orphaned" on Disk)

Radarr and Sonarr do **not** treat `/data/media/{movies,tv}` as a live directory tree they blindly crawl for arbitrary folders. Each tracked movie or series stores an explicit **`path`** column in the app's SQLite database (for example `/data/media/tv/Show Name (2015)` or `/data/media/movies/Film Name (2011)`). When a disk scan checks a title, the app looks **only** inside that exact DB path (and expects episode/movie filenames matching its rules).

When disk layout and DB paths diverge, the app logs **`movieFileDeleted`** or **`episodeFileDeleted`**, flips `hasFile=False` / `epFileCount=0`, leaves the multi-gigabyte files stranded on disk, and may even attempt to download a duplicate copy.

In production audits, unlinked media stems from **four root causes**:

| Root Cause | What Happens on Disk vs App DB | Tell-Tale Evidence |
| :--- | :--- | :--- |
| **1. Folder Naming Format Drift** | Changing **Folder Format** in Radarr/Sonarr (for example adding or removing `{tmdb-...}`, `{tvdb-...}`, edition tags like `- Extended Edition`, or `Season 01` vs `Season 1`) only applies to **newly added** items or explicitly moved libraries (`autoRenameFolders` defaults to `false` in Radarr). If a folder on disk is later renamed without updating every existing DB row—or vice versa—the DB path points at an old folder name that no longer exists. | Simultaneous bursts of `movieFileDeleted` / `episodeFileDeleted` events in app history while full `.mkv` folders remain on disk under slightly different names. |
| **2. Competing Metadata / Renamer Tools** | Running a desktop organizer (such as **tinyMediaManager**) or enabling NFO/artwork export in a TV player (**Nova Video Player**) or **Jellyfin** (`SaveLocalMetadata`) against live `*arr` folders causes external tools to rename folders, move `.nfo`/artwork files, or rename editions behind Radarr/Sonarr's back. | Leftover `.deletedByTMM/` directories, `-thumb.jpg`, `.archos.nfo`, and timestamps where `.nfo` or folder mtimes differ from the original download/import date. |
| **3. Direct / Unmanaged File Drops** | Dropping video files manually over Samba (`Media` share) or copying from a PC directly into `/data/media/movies` or `/data/media/tv`—especially alternate editions or non-matching theater/fan titles with the wrong year—bypasses Radarr/Sonarr completely. | Video folders with `st_nlink = 1`, no entry in Radarr/Sonarr API, no history in either app, and missed by [Download Doctor](DOWNLOAD_DOCTOR.md), [Release Profiles](MEDIA_RELEASE_PROFILES.md), and Control Hub cleanup tracking. |
| **4. Unimported Release Extras & Samples** | Radarr and Sonarr only import primary video files plus configured subtitle/extra extensions (`extraFileExtensions`: `srt,ass,ssa,vtt` by default). When whole release folders are copied manually or pre-existing folders are imported as-is, `Featurettes/`, `Specials/` unmapped clips, and `*Sample.mkv` files stay on disk unlinked and are never cleaned up by `*arr` upgrades or replacements. | Extra `.mkv`/`.avi` files inside `Featurettes/` or `*sample*` alongside tracked titles while `extraFileExtensions` only lists subtitle extensions. |

---

## 2. Non-Destructive Audit & Recovery (Zero Re-Download)

Before deleting anything inside `/mnt/hdd/data/media/`, compare disk folders against the Radarr and Sonarr APIs rather than guessing by directory size.

### A. Quick Read-Only Audit

1. **Control Hub (`Apps` → `Storage`):** Check **Media Recycle Bin (Replaced Files)** (`recycle_verified`), **Unused Docker Images & Cache** (`docker_prune`), and **qBittorrent Rotated Logs** (`qbit_logs`). Always inspect the **Empty Verified Items** list first—it only deletes recycle-bin titles whose replacement exists in the live library.
2. **Disk vs `*arr` Cross-Check:** Inside `/mnt/hdd/data/media/movies` and `/mnt/hdd/data/media/tv`, flag any folder whose basename does not match `movie["path"]` in Radarr (`/api/v3/movie`) or `series["path"]` in Sonarr (`/api/v3/series`), as well as any video files (`.mkv`, `.mp4`, `.avi`, `.ts`, `.m4v`) inside a tracked folder that are absent from `movieFile.relativePath` / `/api/v3/episodefile`.

### B. Re-Linking Existing Folders Without Losing History or Re-Downloading

When a healthy folder exists on disk under a slightly different name (e.g., missing `{tvdb-...}` or carrying an edition suffix), do **not** let `*arr` re-grab it:

* **Option 1 — Re-point the `*arr` DB Path (keeps Nova `.archos.resume.xml` intact):**
  1. In **Sonarr → Series → Edit** (or **Radarr → Movie → Edit**), change **Path** to the exact existing folder on disk (e.g. `/data/media/tv/Show Name (2009)` or `/data/media/movies/Film - Extended Edition (2011)`).
  2. Save **without** moving files (`No, I'll move the files myself`), then click **Refresh & Scan**.
  3. If Sonarr/Radarr still doesn't bind all episodes or the main film, run **Wanted → Manual Import → Interactive Import** pointing at that folder and choose **Move / Hardlink** (or **Organize & Rename** once linked so `*arr` takes ownership of naming).
* **Option 2 — Align the Folder to Match `*arr`:**
  1. Rename the folder on disk (and normalize `Season 1` → `Season 01` if needed) to match the path shown in Radarr/Sonarr **Edit**, keeping any `.archos.resume.xml` and `.srt` files inside.
  2. Click **Refresh & Scan** + **Preview Rename** inside Radarr/Sonarr so the app re-indexes the existing `.mkv`/`.mp4` files immediately.
* **Removing True Leftovers Only:**
  * Once any wanted video is verified in Radarr/Sonarr (or intentionally watched and unwanted), delete leftover `.deletedByTMM/` directories, `*sample*` clips, or unwanted `Featurettes/`.

---

## 3. Prevention Blueprint: Making Sure Unlinking Never Recurs

Follow these four operational rules so folders and database paths stay permanently locked together:

### Rule 1: Strict Single-Writer Ownership on `/data/media/`
* **Radarr owns `/data/media/movies/`** and **Sonarr owns `/data/media/tv/`**.
* **Never run tinyMediaManager (TMM)** or other desktop bulk renamers against live `/data/media/` shares.
* Keep **Nova Video Player → NFO export OFF** and **Jellyfin → SaveLocalMetadata OFF**, as documented in [Playing over SMB with Nova Video Player](SMB_PLAYBACK_WITH_NOVA.md#2-library-metadata-nfo-files-and-artwork).
* Leave Nova `.archos.resume.xml` hidden files in place—Control Hub reads them for *Watched and can go*, and Nova needs write access on the share solely for those resume markers.

### Rule 2: Lock Folder Naming Formats & Sync Whenever Editing Them
* Set **Radarr → Settings → Media Management → Movie Folder Format** to `{Movie CleanTitle} ({Release Year})` and **Sonarr → Series Folder Format** to `{Series TitleYear}` (keeping IDs such as `{tmdb-...}` in filenames if desired, or consistently in folders—never changing one partway without migrating).
* If you ever change folder naming formats:
  1. Open **Movies → Mass Editor** (or **Series → Mass Editor**), select all items, update Root Folder / Naming, and confirm **Yes, move the files**.
  2. Never rely on partial manual folder edits in Finder/Explorer/shell—always trigger renames inside Radarr/Sonarr (**Organize & Rename**).

### Rule 3: All Ingest Flows Through Download Clients, Never Direct SMB Drops
* Queue every new request via **Seerr**, **Radarr**, or **Sonarr** so qBittorrent saves to `/data/torrents/{movies,tv}` and `*arr` performs an [atomic hardlink](STORAGE_AND_HARDLINKS.md) into `/data/media/{movies,tv}`.
* Why this also stops bonus clutter: `*arr` imports only the matched feature/episodes and `extraFileExtensions` (`srt,ass,ssa,vtt`), leaving `Featurettes/`, extras, and `*sample*` files in torrents where seeding cleanup removes them automatically once seed goals finish.
* Keep **Blackhole** download clients disabled (enforced by [Release Profiles](MEDIA_RELEASE_PROFILES.md) via `homelab-media-profiles apply`).
* For alternate cuts or manually sourced releases not found automatically, drop the file into a temporary staging folder **outside** `/data/media/` and import it via **Radarr/Sonarr → Wanted → Manual Import** instead of copying directly into the library share.

### Rule 4: Regular Space & Quality Optimization Hygiene
* **Run Control Hub Safe Cleanups (`Storage` tab):** Periodically clear `docker_prune` (reclaims old container layers on `/`), `recycle_verified` (reclaims replaced copies older than or superseded in library), and `qbit_logs`.
* **Check `Oversized` & Heavy `x264` Titles (`Apps` → `Library Insights`):** Use **Choose a better copy** (or Radarr/Sonarr interactive search) to replace multi-GB `x264` seasons and oversized `1080p` films with `HEVC / x265` releases under `1080p Compact` rather than blindly compressing already small `720p` shows.
* **Verify Hindi / Wrong-Language Matches Selectively:** Fix mismatched originals flagged under *Wrong language*, and selectively upgrade English-only films where dual audio (`Hindi + English`) is actually desired.
* **Recommended / Implemented Blueprint Guardrails:**
  * **Automated Unlinked Media Audit (`unlinked_media`):** Control Hub (`GET /api/media/unlinked`, `System` → `Storage Breakdown` → *Unlinked Media & Library Hygiene*, and the `unlinked_media` alert rule) compares `/mnt/hdd/data/media/{movies,tv}` (via `homelab-storage-ops scan`) against Radarr `/api/v3/movie` and Sonarr `/api/v3/series` + `/episodefile` to surface folder rename drift, untracked titles, extra bonus video clips, loose videos, and `.deletedByTMM/` leftovers automatically.
  * **Enforced Kodi / Nova `.nfo` & Artwork Generation:** `apps/mediaserver/profiles/settings.json` (`wire_arr.py`) enforces `Kodi (XBMC) / Emby` (`XbmcMetadata`) in both Radarr and Sonarr so `.nfo` metadata, posters, fanart, and episode thumbs stay locally populated for Kodi and Nova Video Player without running desktop scrapers like tinyMediaManager.

---

## Related Guides
* [Storage Architecture & 0-I/O Hardlinks](STORAGE_AND_HARDLINKS.md)
* [Playing over SMB with Nova Video Player](SMB_PLAYBACK_WITH_NOVA.md)
* [Release Profiles and Dual Audio](MEDIA_RELEASE_PROFILES.md)
* [Download Doctor](DOWNLOAD_DOCTOR.md)
* [Control Hub Media Cards](../apps/control-hub/README.md)

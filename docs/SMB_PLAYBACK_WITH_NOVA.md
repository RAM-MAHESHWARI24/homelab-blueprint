# Playing over SMB with Nova Video Player

How to watch the media library on Android TVs by opening the server's Samba share in [Nova Video Player](https://github.com/nova-video-player/aos-AVP), and what that means for codecs, subtitles, audio language and library metadata. The share itself comes from the Samba module ([Networking: Tailscale & Samba](NETWORKING_TAILSCALE_SAMBA.md)).

With this setup the TV decodes everything and **the server never transcodes**, so the server's CPU no longer limits which files you can keep. Jellyfin can stay installed as Seerr's backend without being used for playback.

## 1. Add the share in Nova

1. Install Nova Video Player on the TV (Play Store, or an APK from its GitHub releases).
2. In Nova, open **Network** (network shares), add an SMB share with the server's LAN address (`<server-lan-ip>`) and the user and password the installer gave the Samba share (the master password unless you changed it).
3. Pick the `Media` share, then index `movies/` and `tv/` (under `media/`) as content folders. Nova scans them and builds its library from them.

Nova's own settings change between versions; the names below describe what to look for rather than exact labels.

## 2. Library metadata: NFO files and artwork

Radarr and Sonarr generate `.nfo` metadata files and artwork next to every video automatically (`Kodi (XBMC) / Emby` metadata consumer). Let **Radarr and Sonarr own those files**, and configure your players (`Nova Video Player` and `Kodi`) to **read local `.nfo` and thumbnails only** instead of scraping online:

| Where | Setting | What It Does |
| :--- | :--- | :--- |
| Sonarr → Settings → Metadata → **Kodi (XBMC) / Emby** | **Enabled** (`seriesMetadataUrl` & `seriesMetadataEpisodeGuide` **off**; enforced by `homelab-media-profiles`) | Writes pure offline XML `tvshow.nfo` and episode `<filename>.nfo`, plus local `poster.jpg`, `fanart.jpg`, `season##-poster.jpg`, and `<filename>-thumb.jpg`—with no trailing TVDB URLs or `<episodeguide>` tags that would force Kodi to scrape online or break strict XML parsers. Also keeps `createEmptySeriesFolders` on and `deleteEmptyFolders` off so new shows immediately receive `tvshow.nfo` and series artwork. |
| Radarr → Settings → Metadata → **Kodi (XBMC) / Emby** | **Enabled** (`movieMetadataURL` & `useMovieNfo` **off**; enforced by `homelab-media-profiles`) | Writes pure offline XML `<filename>.nfo`, collection names, `poster.jpg`, and `fanart.jpg`—with no trailing TMDb/IMDb URLs after `</movie>` (which Kodi treats as a Combination NFO requiring an internet scrape and Android's `XmlPullParser` in Nova rejects as trailing text). |
| Nova Video Player → Preferences | **Use local NFO files ON**; **NFO export OFF** | Nova reads `.nfo` + `poster.jpg` / `fanart.jpg` / `-thumb.jpg` created by Radarr/Sonarr offline and never overwrites them or queries external scrapers. |
| Kodi → Media Source Content | Information Provider: **Local information only** | Kodi imports Radarr/Sonarr `.nfo` and local artwork straight from the share with zero internet connection required. |
| Jellyfin → each library → "Save artwork and metadata into media folders" (`SaveLocalMetadata`) | Keep **off** | Prevents a competing metadata writer inside `/data/media/`. |

The profile pack (`homelab-media-profiles`) keeps Radarr and Sonarr's `Kodi (XBMC) / Emby` metadata enabled on every check and apply run, so posters, episode thumbs, and TMDb/TVDb IDs stay populated even for Hindi and non-English titles.

## 3. Audio language and subtitles

* **Preferred audio language:** set it in Nova's settings on each TV (Hindi on one, English on another). A dual-audio file then opens in that TV's language. Older Nova builds applied it unreliably; keep Nova updated.
* **Preferred subtitle language:** same place.
* **Subtitle files:** Nova reads SRT, ASS and SUB files next to the video, and PGS from 6.4.1. Bazarr writes `.srt` files beside each video (its "subfolder" setting `current`), and Radarr/Sonarr carry `srt, ass, ssa, vtt` along on import.

## 4. Codecs your TVs can play

The [release profiles](MEDIA_RELEASE_PROFILES.md) follow what you told the Setup Wizard your players decode (`MEDIA_CODECS`):

| Codec | Default | Why |
| :--- | :--- | :--- |
| H.264 | Allowed | Plays everywhere |
| HEVC (x265, 10-bit) | **Preferred** | 30–50% smaller at the same quality; Android TVs from about 2016 decode it in hardware |
| AV1 | Blocked | Many TV chips lack hardware AV1, and software decoding can stutter at 1080p. Add `av1` to `MEDIA_CODECS` for newer TVs |
| Dolby Vision without HDR10 fallback | Blocked | Wrong (purple and green) colours on screens without Dolby Vision. Add `dv` if every TV supports it |
| HDR10 at 1080p | Neutral | Falls back cleanly |
| AC3, EAC3, DTS audio | Allowed | Nova decodes or passes them through |

To check a TV: play a sample of the codec from the share and watch for stutter or wrong colours; Nova's playback info shows whether decoding runs in hardware.

## 5. Resume files

Nova writes a hidden `.<name>.<n>.archos.resume.xml` beside each video it played: where it stopped, and when. A video played to the end is marked as finished.

The Control Hub reads these files for **Apps → Requests & Cleanup → Watched and can go**: films and whole seasons finished on the TVs more than 30 days ago, which you can delete through Radarr or Sonarr in one step (they go to the recycle bin and are not downloaded again), or tag `keep`. After an upgrade replaces a video, the old resume file stays behind and still counts: a film is watched when any resume file in its folder says so, an episode when one with the same `SxxEyy` does. So leave the resume files in place; they are small, and deleting them makes a watched title look unwatched.

## 6. Naming and browsing

With NFO files, Nova doesn't depend on file names, but short names are still easier to browse over SMB. The defaults keep `Title (Year)` folders. If you also want the audio languages in movie file names, Radarr's naming token `{MediaInfo AudioLanguages}` adds them with its own brackets (for example `[HI+EN]`); it leaves out a track list that is English only, while `{MediaInfo AudioLanguagesAll}` always shows it.

## 7. Server sleep

The Sleep Guard waits while a file is open on the share: a TV playing a video, or a PC copying files. A TV left in Nova's file browser, or a PC with the share mapped as a drive, holds no open file and doesn't keep the server awake ([Power management](POWER_MANAGEMENT_RTCWAKE.md)). A paused video stays open, so a TV paused in Nova at bedtime does keep it awake until Nova closes the file.

The Control Hub shows what each TV is playing (**Overview → Live Activity**), using the names from the TV auto-updater. A device the updater doesn't manage shows its IP address.

## Related

* [Release profiles and dual audio](MEDIA_RELEASE_PROFILES.md)
* [Media library linking, hygiene & optimization](MEDIA_LIBRARY_INTEGRITY.md)
* [Low-power direct play](HASWELL_DIRECT_PLAY_GUIDE.md)
* [mediaserver module README](../apps/mediaserver/README.md)

# Download Doctor

The Download Doctor finds downloads that will never finish and replaces them through Radarr or Sonarr, so the app blocklists the dead release and grabs the next-best one by its own rules. It also asks the apps to look for upgrades every day and clears old blocklist entries once a month. It is a scheduled job in the mediaserver module ([`download_doctor.py`](../apps/mediaserver/scripts/download_doctor.py)), not a service: nothing runs between checks. Why it works this way: [ADR-0005](adr/0005-download-doctor.md).

## Contents

1. [What it does](#what-it-does)
2. [When a download counts as stuck](#when-a-download-counts-as-stuck)
3. [What it never touches](#what-it-never-touches)
4. [The first week: watch-only](#the-first-week-watch-only)
5. [Daily upgrade sweep](#daily-upgrade-sweep)
6. [Compact replacement of oversized TV](#compact-replacement-of-oversized-tv)
7. [Weekly space report](#weekly-space-report)
8. [Files it writes](#files-it-writes)
9. [In the Control Hub](#in-the-control-hub)
10. [Commands](#commands)
11. [Switching it off](#switching-it-off)
12. [Troubleshooting](#troubleshooting)

## What it does

| Job | When | What |
| :--- | :--- | :--- |
| `stuck` | Every 10 minutes | Counts strikes for each download an app owns. Past its patience, removes it **through the app's queue** with "remove from client", "blocklist" and "search again", so the app picks the next release itself |
| `sweep` | Daily at 07:15 | Searches up to 10 titles whose file is below its profile's upgrade-until score (for example an English-only film when a Hindi + English release would be preferred), oversized ones first |
| `prune` | 07:45 on the 1st | Deletes blocklist entries older than 60 days for titles that still have no file: dead swarms do come back |
| `compact` | Hourly (a new pick every 6 hours) | Replaces oversized TV seasons with smaller releases, one title at a time, and deletes the old files only after the new ones have imported |
| `space` | Sundays at 08:00 | Reports space that could be reclaimed; deletes nothing |

Removing a dead torrent directly in qBittorrent is not the same: the app neither blocklists it nor searches again, so its next search can grab the same dead torrent. The Control Hub's buttons go through the app ([In the Control Hub](#in-the-control-hub)).

## When a download counts as stuck

Patience counts **awake** time only: the server sleeps at night, so 12 hours of patience is about a calendar day. A check counts at most 15 minutes, and any new downloaded bytes reset the count.

| State in qBittorrent | Patience | Then |
| :--- | ---: | :--- |
| Stuck fetching metadata | 2 h | Replace |
| Stalled, and some pieces exist nowhere in the swarm (availability below 1) | 12 h | Replace |
| Stalled, but a full copy is reachable | 1 h, then 12 h | Re-announce at 1 hour, replace at 12 |
| Downloading, but more than 3 days left | 24 h | Replace, unless it is past 90% |
| Error or missing files | 1 h | Remove without blocklist and search again |
| Finished, but the app can never import it ("No files found are eligible", sample only, no audio tracks) | 6 h | Replace |
| Finished, held as "Not a Custom Format upgrade" (not owned by an active compact/chosen-copy job, and no other file in the download still waiting to be imported) | 6 h | Discard (remove from client and queue without blocklisting or searching again) |
| Queued and never started | 24 h | Alert only (a settings problem, not a bad release) |

A download at 90% or more with a full copy reachable is re-announced first and gets twice the patience.

No strikes are counted:
* for 30 minutes after the server wakes up (a gap of more than 25 minutes between checks);
* while qBittorrent is disconnected or has fewer than 50 DHT nodes;
* when at least 60% of the downloads (and at least 5) turn bad in the same check: that is a network problem, not bad releases (the **circuit breaker**).

Limits: at most 3 replacements per check and 15 per day. When the same movie, or the same season, has been replaced 3 times in 7 days, the Doctor stops and marks it **needs attention**: usually no healthy release exists on your indexers yet. Search it by hand, wait, or move it to another profile (for example `1080p Family`, which also takes 720p releases with the second language).

## What it never touches

* Downloads that no Radarr or Sonarr queue owns, or that are in another category: anything you added by hand.
* Completed and seeding torrents.
* Torrents tagged `keep` in qBittorrent.
* Private-tracker torrents (their ratio rules apply); they are listed in the status as skipped.

## The first week: watch-only

For 7 days after its first run, the Doctor only writes what it **would** do (`would_replace`, `would_reannounce`, `would_search`, `would_prune`) to its audit log and status file. Read them, compare them with what you would have done, and let it act on day 8. Each "would" decision is logged once per download, not every 10 minutes.

## Daily upgrade sweep

The apps only find better releases of titles you already have when someone asks. The sweep asks for up to 10 titles a day:
* titles whose file scores below its profile's upgrade-until score, or whose quality is below the cutoff;
* oversized files first (films above 55 MB per minute, TV above 30), then the longest unsearched;
* never the same title twice within 14 days.

It reads each file's score itself, because Radarr's own "Cutoff Unmet" list leaves out files that are only below the custom-format cutoff. With the [release profiles](MEDIA_RELEASE_PROFILES.md), this is what turns "Hindi preferred" into actual upgrades.

## Compact replacement of oversized TV

Films need no special job: with the [release profiles](MEDIA_RELEASE_PROFILES.md), a compact HEVC release of an oversized film is an ordinary upgrade, and the daily sweep finds it. TV is different. A codec change never counts as an upgrade, and Sonarr cannot judge a season pack's size per episode, so oversized TV seasons get this job.

1. **Pick.** The season on `1080p Compact` above 30 MB per minute (about 1.35 GB for 45 minutes) with the most GB on disk, not searched in the last 3 days. Series tagged `keep` in Sonarr are skipped. One title at a time.
2. **Search.** Sonarr's own season search, so its parsing and rejections are reused.
3. **Accept** a release only if it is:
   * 1080p (never lower), at least 35% smaller per minute, and above the quality's minimum size (no starved encodes);
   * free of `Junk ·` and `Compat ·` formats;
   * still in your second language when the current files have it (checked from the files' audio tracks);
   * rejected by Sonarr for nothing except "not an upgrade";
   * a **season pack with at least 10 seeders**. Otherwise single episodes with at least 4 seeders each; a 4–9 seeder pack only when the episodes can't all be found one by one.
4. **Grab** it, but only with the release size plus 20 GB free, and not while a video is open on the Samba share (someone is watching). The job then follows the download in Sonarr's queue by its title, or by its download id once qBittorrent renames it to the torrent's own name.
5. **Import.** Sonarr's import check is looser than its grab check: a new file that scores higher than the old one by any amount (an HEVC file over an x264 one, for example) is imported by Sonarr itself as soon as it finishes. Otherwise Sonarr holds the download as "not an upgrade", and the job checks the files the way the auto-importer does (videos only, no samples, the series title in the name, exactly the expected episodes) and runs Sonarr's manual import. Either way Sonarr replaces each old file during the import, so the old one goes to the recycle bin only after its replacement is in place. When the files fail that check (a "Season 02" pack that really holds season 3 was seen live), nothing is imported: the download is removed from the queue and blocklisted, so it is never grabbed again, nothing is searched in its place, and the attempt counts as one of the title's three tries (see below).
6. **Verify.** Every episode has a new file, the total is smaller, and the second-language audio is still there. The GB saved go into `status.json`. On a mismatch you get an alert; the old files stay in the recycle bin for 7 days.
7. **Retry.** If a download fails or is replaced as stuck, any un-imported sibling episodes from the same batch are cleaned out of the queue (without blocklisting or searching again) so they never linger at `importPending`, and the next run picks again. After three failed candidates the title rests for 14 days.

It is watch-only in the Doctor's first week, like everything else: it logs `would_compact` with the release it would grab. To protect a series, tag it `keep` in Sonarr.

The Control Hub's **Library Insights** card (Apps view) lists the oversized seasons with the space each would free and the job's last result. **Find compact version now** asks the job to search a season on its next hourly run, skipping the 6-hour and 3-day waits (playback still pauses it). **Never compact** adds the `keep` tag for you.

**Chosen copies.** **Choose a better copy** and blocklist **Retry** on the same card send the compact job one release the owner picked (`better_copy` in the hub's overrides file). The job takes it before its own picks, one title in flight at a time: it removes the blocklist entry for a Retry, searches again (the apps' release cache expires), finds the same release by info hash or title, grabs it and follows it to an import, running the verified manual import when the app holds it (films use Radarr's ManualImport: exactly one video, this film's title in the name). It then checks every file was replaced and that a second language the release promised is there. A chosen copy may be bigger than the old one; space saved counts only when it is smaller. Watch-only, playback and the free-space headroom apply as for compact picks; waiting for space keeps the request, every other outcome uses it up. Results stay on the card for 30 days.

## Weekly space report

Report only, in `status.json` under `space`:
* files in the torrents folder that no torrent uses and that aren't hardlinked into the library;
* the size of the recycle bin;
* Nova resume files (`.<video>.<n>.archos.resume.xml`) whose video is gone.

## Files it writes

Under `/var/lib/homelab/download-doctor/`:

| File | What |
| :--- | :--- |
| `status.json` | The latest summary: mode, downloads with problems and how long they have been stuck, actions in the last 24 hours, titles that need attention, alerts, the last sweep and prune, the compact job (title in flight, per-title results, GB saved), the space report, and the last 10 replacements with their outcome (`recent`). The Control Hub's Download Doctor card shows it |
| `actions.jsonl` | One line per decision: time, app, title, reason, hours stuck, indexer, action and result. Rotated at 1 MB |
| `state.json` | Strikes and history; survives restarts and updates |
| `overrides.json` | Optional, written by you: `{"protect": ["<hash>"], "extend": {"<hash>": <unix time>}}` exempts a torrent, or gives it unlimited patience until a time |
| `overrides.d/*.json` | The same format, read together with `overrides.json` (protect lists joined, the latest deadline wins). The Control Hub writes `overrides.d/control-hub.json`; the installer makes the folder writable for the hub's user (`2775 root:homelab`). It can also hold `"compact_next": {"sonarr:<series id>:<season>": <unix time>}`: the compact job searches that season on its next run, once per request. And `"better_copy": {"sonarr:<series id>:<season>" or "radarr:<movie id>": {"at", "title", "indexer_id", "info_hash", "size", "blocklist_id"}}`: a chosen copy (see above), taken once per request time |
| `cron.log` | Output of the scheduled runs |

## In the Control Hub

**Apps → Download Doctor** shows the mode (watch-only until a date, active or off), the downloads being watched with how long they have been bad and the next step, the recently replaced titles with their outcome ("imported after 1.2 h", "waiting for an import", "no import within 7 days"), and the last daily sweep. Once compact replacement and the space report run, their results show there too.

**Apps → Current Downloads** joins each torrent with the app that owns it: the clean title (the movie, the episode, or "S01 (10 episodes)" for a season pack), its profile, quality, score, languages and indexer, the swarm (seeds, peers, availability) and the Doctor's countdown ("would replace in 3 h 18 m", or "auto-replace in …" once active). For those downloads the qBittorrent delete buttons are replaced by:

| Button | What it does |
| :--- | :--- |
| **Replace now** | What the Doctor would do: removes it through Radarr/Sonarr, blocklists the release, and the app searches for the next-best one |
| **Remove only** | Removes it through the app, without blocklisting or a new search |
| **Protect** / **Unprotect** | The Doctor leaves it alone (written to `overrides.d/control-hub.json`) |
| **Give 24 h more** | The Doctor waits 24 more hours before acting |
| **Open in Radarr/Sonarr** | The title's page, where an interactive search shows every release and why each was rejected |

Torrents no app owns keep the plain qBittorrent actions. The hub reads `status.json` and writes only its overrides file; the endpoints are `GET /api/media/queue`, `GET /api/media/doctor` and `POST /api/media/doctor/{download_id}/{action}` ([OpenAPI](../apps/control-hub/docs/openapi.yaml)).

## Commands

```bash
cd /opt/homelab-blueprint/apps/mediaserver
# What it would do, without changing anything. Use a scratch state folder: a run updates its
# state, and the real one belongs to the scheduled job.
sudo python3 scripts/download_doctor.py --job stuck,sweep --config-dir /srv/homelab/appdata/mediaserver \
  --env-file /etc/homelab/mediaserver.env --state-dir /tmp/doctor-test --dry-run --json
# The latest status and the audit log
sudo cat /var/lib/homelab/download-doctor/status.json
sudo tail -n 20 /var/lib/homelab/download-doctor/actions.jsonl
```

The schedule is `/etc/cron.d/mediaserver-download-doctor`. Adding `--watch-days 0` to its `stuck` line skips the watch-only week. A standalone mediaserver install has no installer: add the three lines from [`host/cron/mediaserver-download-doctor`](../apps/mediaserver/host/cron/mediaserver-download-doctor) to root's crontab with your paths.

## Switching it off

Set `MEDIA_STUCK_DOWNLOADS=off` in `/etc/homelab/mediaserver.env` (the Setup Wizard's "Stuck downloads: Off"). The jobs keep running but do nothing, and the status says so. Never run it together with another cleaner such as Cleanuparr or Decluttarr: both would replace the same downloads.

## Troubleshooting

* **Nothing happens.** Check `status.json`: `mode` (`watch-only` for the first 7 days, `off` when switched off), `grace` (just woke up, qBittorrent offline, thin DHT, circuit breaker) and `errors` (an app or qBittorrent unreachable).
* **A download I want to keep was flagged.** Press **Protect** on it in the Control Hub (Apps → Current Downloads), tag it `keep` in qBittorrent, or add its hash to `protect` in `overrides.json`.
* **The Control Hub says it cannot save a protect.** The `overrides.d` folder is missing on an install from before the Control Hub card. Create it: `sudo install -d -m 2775 -g homelab /var/lib/homelab/download-doctor/overrides.d`.
* **The same title keeps failing.** After 3 replacements in 7 days it shows under `needs_attention`. Search it interactively in the app: every result shows why it was rejected. See [Why isn't it downloading?](MEDIA_RELEASE_PROFILES.md#why-isnt-it-downloading).
* **Too many searches.** The sweep is capped at 10 titles a day; replacements at 3 per check and 15 per day.

## Related

* [Release profiles and dual audio](MEDIA_RELEASE_PROFILES.md)
* [mediaserver module README](../apps/mediaserver/README.md)
* [Media Pipeline Reliability Plan, section 8](../Media%20Pipeline%20Reliability%20Plan.md#8-stuck-downloads-the-download-doctor)

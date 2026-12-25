"""
Compact replacement (media pipeline plan section 8.6) and the weekly space report.
Run by download_doctor.py as `--job compact` (hourly) and `--job space` (weekly).

Compact replacement keeps hunting for smaller versions of oversized TV seasons on
1080p Compact. Films need no job: their size formats make a compact HEVC release an
ordinary upgrade, which the daily sweep triggers. For TV, codec alone never upgrades
(revision 4) and Sonarr cannot size a season pack per episode, so this job:

  1. picks the oversized season (over 30 MB per minute) with the most GB on disk that
     was not searched in the last 3 days, one title in flight at a time;
  2. runs Sonarr's own season search and accepts a candidate only if it is 1080p, at
     least 35% smaller per minute and above the quality's minimum, free of Junk/Compat
     formats, keeps the second language when the files have it, and Sonarr's only
     objection is "not an upgrade". Season packs need 10 seeders (owner decision 16);
     otherwise episodes with 4 each, and a 4-9 seeder pack only when the episodes
     cannot all be found;
  3. starts only with the candidate's size plus 20 GB free; grabs with POST /release;
  4. once downloaded: when the new file scores higher than the old one by any amount,
     Sonarr imports it on its own (the 400 step applies to grabs, not imports; seen live).
     Otherwise Sonarr holds it as "not an upgrade" and the job verifies the files like
     auto_import.py (video, no samples, the right series and episodes) and runs Sonarr's
     ManualImport. Both paths replace each old file during import (old ones go to the
     recycle bin);
  5. verifies that every episode has a new, smaller file and records the GB saved.
     Three failed candidates pause the title for 14 days.

Chosen copies ("Choose a better copy" and blocklist Retry on the dashboard) take the same
path: the hub writes the release the owner picked into its overrides file, and the next
run takes it before its own picks, one title in flight at a time. It removes the blocklist
entry when asked, searches again (Radarr's and Sonarr's release cache expires), finds the
same release by info hash or title, grabs it and follows it to a verified import. Films
work too (Radarr's ManualImport). A chosen copy need not be smaller; the check is that
every file was replaced and the second language it promised is there.

Watch-only with the rest of the Doctor for its first 7 days, and paused while a TV is
playing from the Samba share. Standard library only.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from auto_import import is_video_non_sample, title_matches_release

GB = 1e9
DAY = 86400
TV_OVERSIZED_MB_MIN = 30
SHRINK = 0.65                     # at least 35% smaller per minute
PACK_MIN_SEEDERS, EPISODE_MIN_SEEDERS = 10, 4
HEADROOM = 20 * GB
SEARCH_REPEAT = 3 * DAY
PICK_EVERY = 6 * 3600
MAX_FAILURES, RETRY_AFTER = 3, 14 * DAY
INFLIGHT_LIMIT = 7 * DAY
BETTER_KEEP = 30 * DAY             # chosen-copy results shown on the dashboard
IMPORT_WAIT = 2 * 3600            # an import sent this long ago without new files has failed
VIDEO_EXT = (".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".wmv", ".m2ts")
LANG_CODES = {"Hindi": "hin", "Tamil": "tam", "Telugu": "tel", "Malayalam": "mal", "Kannada": "kan", "Bengali": "ben",
              "Marathi": "mar", "Spanish": "spa", "French": "fre", "German": "ger", "Italian": "ita", "Portuguese": "por",
              "Japanese": "jpn", "Korean": "kor", "Arabic": "ara"}


# ------------------------------------------------------------------ pure rules
def runtime_minutes(file: Dict[str, Any], fallback: float = 0) -> float:
    """mediaInfo.runTime is "h:mm:ss" or "mm:ss"; the series runtime is the fallback."""
    parts = str((file.get("mediaInfo") or {}).get("runTime") or "").split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return float(fallback or 0)
    if len(nums) == 3:
        return nums[0] * 60 + nums[1] + nums[2] / 60
    if len(nums) == 2:
        return nums[0] + nums[1] / 60
    return float(fallback or 0)


def mb_per_min(size: float, minutes: float) -> float:
    return size / 1e6 / minutes if minutes else 0.0


def covered(release: Dict[str, Any], season_episodes: List[int]) -> set:
    """Episodes a release holds. Some whole-season releases are not flagged fullSeason, so
    Sonarr's mapped episode numbers decide."""
    if release.get("fullSeason"):
        return set(season_episodes)
    return set(release.get("mappedEpisodeNumbers") or release.get("episodeNumbers") or [])


def has_language(release: Dict[str, Any], language: str) -> bool:
    """Any of the pack's `Lang · {LANG} ...` formats matched (named, dual tag, only, untagged)."""
    return any(str(cf.get("name", "")).startswith(f"Lang · {language} ") for cf in release.get("customFormats") or [])


def why_not(release: Dict[str, Any], current_mb_min: float, minutes: float, min_mb: Dict[str, float],
            need_language: str, min_seeders: int) -> Optional[str]:
    """None when the release is an acceptable compact replacement, otherwise the reason."""
    quality = (release.get("quality") or {}).get("quality") or {}
    if int(quality.get("resolution") or 0) < 1080:
        return "lower resolution"
    other = [r for r in release.get("rejections") or [] if not str(r).lower().startswith("existing file on disk")]
    if other:
        return f"rejected: {other[0]}"
    names = [str(cf.get("name", "")) for cf in release.get("customFormats") or []]
    if any(n.startswith(("Junk · ", "Compat · ")) for n in names) or int(release.get("customFormatScore") or 0) < 0:
        return "junk or incompatible format"
    if int(release.get("seeders") or 0) < min_seeders:
        return f"{release.get('seeders') or 0} seeders"
    cand = mb_per_min(float(release.get("size") or 0), minutes)
    if cand > SHRINK * current_mb_min:
        return f"only {round(100 * (1 - cand / current_mb_min)) if current_mb_min else 0}% smaller"
    if cand < float(min_mb.get(quality.get("name"), 0) or 0):
        return "below the quality's minimum size (starved encode)"
    if need_language and not has_language(release, need_language):
        return f"no {need_language} audio"
    return None


def choose(releases: List[Dict[str, Any]], files: Dict[int, Dict[str, Any]], runtime: float, min_mb: Dict[str, float],
           need_language: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """The replacement plan for one season: {"kind": "pack"|"episodes", "releases": [...]},
    or None with the reasons. `files` maps episode number -> episode file. Releases come in
    Sonarr's own order of preference."""
    eps = sorted(files)
    minutes = {n: runtime_minutes(f, runtime) for n, f in files.items()}
    total_min, total_size = sum(minutes.values()), sum(float(f.get("size") or 0) for f in files.values())
    season_mb = mb_per_min(total_size, total_min)
    oversized = [n for n in eps if mb_per_min(float(files[n].get("size") or 0), minutes[n]) > TV_OVERSIZED_MB_MIN]
    packs = [r for r in releases if len(covered(r, eps)) >= 2 and set(eps) <= covered(r, eps)]
    reasons: Dict[str, int] = {}

    def first_pack(min_seeders: int) -> Optional[Dict[str, Any]]:
        for r in packs:
            why = why_not(r, season_mb, total_min, min_mb, need_language, min_seeders)
            if why is None:
                return r
            reasons[why] = reasons.get(why, 0) + 1
        return None

    pack = first_pack(PACK_MIN_SEEDERS)
    if pack:
        return {"kind": "pack", "releases": [pack]}, []
    singles = {}
    for n in oversized:
        f = files[n]
        for r in releases:
            if covered(r, eps) != {n}:
                continue
            why = why_not(r, mb_per_min(float(f.get("size") or 0), minutes[n]), minutes[n], min_mb, need_language, EPISODE_MIN_SEEDERS)
            if why is None:
                singles[n] = r
                break
            reasons[why] = reasons.get(why, 0) + 1
    if oversized and len(singles) == len(oversized):
        return {"kind": "episodes", "releases": [singles[n] for n in oversized]}, []
    weak = first_pack(EPISODE_MIN_SEEDERS)
    if weak:
        return {"kind": "pack", "releases": [weak]}, []
    if singles:
        return {"kind": "episodes", "releases": list(singles.values())}, []
    top = sorted(reasons.items(), key=lambda kv: -kv[1])[:3]
    return None, [f"{why} ({n})" for why, n in top] or ["no releases found"]


# ------------------------------------------------------------------ the job
def smb_streaming() -> bool:
    """True while a video file is open on the Samba share (the Doctor runs as root)."""
    exe = shutil.which("smbstatus")
    if not exe:
        return False
    try:
        out = subprocess.run([exe, "-L"], capture_output=True, text=True, timeout=15).stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return False
    return any(ext in out for ext in VIDEO_EXT)


class CompactJob:
    def __init__(self, doctor: Any, data_dir: str = "", language: str = "",
                 streaming: Callable[[], bool] = smb_streaming, disk_free: Optional[Callable[[], float]] = None):
        self.d, self.data_dir, self.language, self.streaming = doctor, data_dir, language, streaming
        self.disk_free = disk_free or (lambda: shutil.disk_usage(data_dir).free if data_dir else float("inf"))
        self.state = doctor.state.setdefault("compact", {})
        for key, empty in (("inflight", None), ("titles", {}), ("saved_gb", 0.0), ("last_pick", 0), ("better", {})):
            self.state.setdefault(key, empty)

    @property
    def sonarr(self) -> Any:
        return self.d.arrs.get("sonarr")

    def arr(self, app: str) -> Any:
        return self.d.arrs.get(app)

    def get(self, path: str, timeout: Optional[int] = None, app: str = "sonarr") -> Any:
        """GET through the Doctor's client; a season search queries every indexer and can
        take minutes, so it gets a longer timeout."""
        client = self.arr(app)
        if client is None:
            return None
        old = getattr(client, "timeout", None)
        if timeout and old is not None:
            client.timeout = timeout
        try:
            st, data = client.request_json(path)
        finally:
            if timeout and old is not None:
                client.timeout = old
        return data if st == 200 else None

    def run(self) -> Dict[str, Any]:
        status: Dict[str, Any] = {"job": "compact", "mode": self.d.mode, "saved_gb": round(self.state["saved_gb"], 1)}
        if not self.d.enabled or not (self.sonarr or self.arr("radarr")):
            status["state"] = "off" if not self.d.enabled else "no Sonarr"
            return status
        chosen = self.chosen()
        if self.state["inflight"]:
            status.update(self.follow())
        elif chosen:
            status.update({"state": "paused: a video is playing from the share"} if self.streaming()
                          else self.start_chosen(*chosen[0]))
        elif self.sonarr is None:
            status["state"] = "no Sonarr"
        elif self.d.now - self.state["last_pick"] < PICK_EVERY and not self.requested():
            status["state"] = "waiting for the next pick (every 6 hours)"
        elif self.streaming():
            status["state"] = "paused: a video is playing from the share"
        else:
            status.update(self.pick())
        status["saved_gb"] = round(self.state["saved_gb"], 1)
        status["inflight"] = (self.state["inflight"] or {}).get("title")
        status["titles"] = {k: {x: v for x, v in t.items() if x != "key"} for k, t in self.state["titles"].items()}
        self.state["better"] = {k: v for k, v in self.state["better"].items() if self.d.now - v.get("updated", 0) < BETTER_KEEP}
        status["better"] = self.state["better"]
        return status

    # --------------------------------------------------------------- pick + grab
    def seasons(self) -> List[Dict[str, Any]]:
        """Oversized seasons of series on 1080p Compact without a `keep` tag, most GB first."""
        profiles = {p["id"]: p.get("name") for p in self.get("/api/v3/qualityprofile") or []}
        keep = {t["id"] for t in self.get("/api/v3/tag") or [] if str(t.get("label", "")).lower() == "keep"}
        out = []
        for s in self.get("/api/v3/series") or []:
            if not s.get("monitored") or profiles.get(s.get("qualityProfileId")) != "1080p Compact" or keep & set(s.get("tags") or []):
                continue
            episodes = {e["episodeFileId"]: e for e in self.get(f"/api/v3/episode?seriesId={s['id']}") or [] if e.get("hasFile")}
            by_season: Dict[int, Dict[int, Dict[str, Any]]] = {}
            for f in self.get(f"/api/v3/episodefile?seriesId={s['id']}") or []:
                ep = episodes.get(f["id"])
                if ep:
                    by_season.setdefault(f["seasonNumber"], {})[ep["episodeNumber"]] = dict(f, episodeId=ep["id"])
            for season, files in by_season.items():
                size = sum(float(f.get("size") or 0) for f in files.values())
                minutes = sum(runtime_minutes(f, s.get("runtime") or 0) for f in files.values())
                if mb_per_min(size, minutes) > TV_OVERSIZED_MB_MIN:
                    out.append({"key": f"sonarr:{s['id']}:{season}", "series": s, "season": season, "files": files,
                                "size": size, "title": f"{s.get('title')} S{int(season):02d}"})
        return sorted(out, key=lambda x: -x["size"])

    def requested(self) -> Dict[str, float]:
        """Seasons someone asked to compact now (the dashboard's "Find compact version now"),
        not yet searched since the request."""
        overrides = getattr(self.d, "overrides", None) or {}
        titles = self.state["titles"]
        return {k: at for k, at in (overrides.get("compact_next") or {}).items()
                if float(at) > titles.get(k, {}).get("last_search", 0)}

    def pick(self) -> Dict[str, Any]:
        titles = self.state["titles"]
        asked = self.requested()
        seasons = self.seasons()
        todo = [x for x in seasons if x["key"] in asked]   # a request skips the 3-day and retry waits
        todo += [x for x in seasons
                 if x["key"] not in asked
                 and self.d.now - titles.get(x["key"], {}).get("last_search", 0) >= SEARCH_REPEAT
                 and self.d.now >= titles.get(x["key"], {}).get("retry_after", 0)]
        if not todo:
            return {"state": "nothing to compact right now"}
        t = todo[0]
        rec = titles.setdefault(t["key"], {"title": t["title"], "failures": 0})
        rec["last_search"] = self.d.now
        self.state["last_pick"] = self.d.now
        releases = self.get(f"/api/v3/release?seriesId={t['series']['id']}&seasonNumber={t['season']}", timeout=240) or []
        min_mb = {q["quality"]["name"]: q.get("minSize") or 0 for q in self.get("/api/v3/qualitydefinition") or []}
        need = self.language if self.language and any(
            LANG_CODES.get(self.language, "~") in str((f.get("mediaInfo") or {}).get("audioLanguages", "")).lower()
            for f in t["files"].values()) else ""
        plan, reasons = choose(releases, t["files"], t["series"].get("runtime") or 0, min_mb, need)
        base = {"app": "sonarr", "title": t["title"], "reason": "oversized", "gb_on_disk": round(t["size"] / GB, 1)}
        if plan is None:
            rec["last_result"] = "no candidate: " + "; ".join(reasons)
            self.d.audit(dict(base, action="compact_no_candidate", detail=reasons))
            return {"state": f"{t['title']}: no acceptable candidate", "reasons": reasons}
        size = sum(float(r.get("size") or 0) for r in plan["releases"])
        detail = [f"{r.get('title')} ({round(float(r.get('size') or 0) / GB, 1)} GB, {r.get('seeders')} seeders)" for r in plan["releases"]]
        if self.disk_free() < size + HEADROOM:
            rec["last_result"] = "waiting for free space"
            self.d.audit(dict(base, action="compact_waiting_space", detail=detail))
            return {"state": f"{t['title']}: needs {round((size + HEADROOM) / GB)} GB free"}
        if self.d.watch_only:
            rec["last_result"] = f"would replace with {plan['kind']}"
            self.d.audit(dict(base, action="would_compact", kind=plan["kind"], new_gb=round(size / GB, 1), detail=detail))
            return {"state": f"{t['title']}: would replace ({plan['kind']}, {round(size / GB, 1)} GB)", "candidates": detail}
        grabbed = []
        for r in plan["releases"]:
            st, body = self.sonarr.request_json("/api/v3/release", method="POST", payload={"guid": r["guid"], "indexerId": r["indexerId"]})
            if st not in (200, 201):
                self.d.audit(dict(base, action="compact_grab_failed", detail=f"{r.get('title')}: HTTP {st} {str(body)[:120]}"))
                continue
            grabbed.append({"title": r.get("title"), "guid": r["guid"], "size": float(r.get("size") or 0),
                            "episodes": sorted(covered(r, sorted(t["files"])) & set(t["files"]))})
        if not grabbed:
            rec["failures"] += 1
            return {"state": f"{t['title']}: grab failed"}
        self.state["inflight"] = {"key": t["key"], "title": t["title"], "series_id": t["series"]["id"], "season": t["season"],
                                  "grabbed": self.d.now, "releases": grabbed, "need_language": need,
                                  "old": {str(n): {"id": f["id"], "path": f.get("path"), "size": float(f.get("size") or 0)}
                                          for n, f in t["files"].items()}}
        rec["last_result"] = f"downloading {plan['kind']}"
        self.d.audit(dict(base, action="compact_grab", kind=plan["kind"], new_gb=round(size / GB, 1), detail=detail))
        return {"state": f"{t['title']}: downloading {plan['kind']} ({round(size / GB, 1)} GB)"}

    # ------------------------------------------------------------- chosen copies
    def chosen(self) -> List[Tuple[str, Dict[str, Any]]]:
        """Chosen copies not yet taken, oldest first. One taken is marked with its request
        time, so asking again (a newer time) runs it again."""
        overrides = getattr(self.d, "overrides", None) or {}
        done = self.state["better"]
        todo = [(k, r) for k, r in (overrides.get("better_copy") or {}).items()
                if r["at"] > done.get(k, {}).get("taken", 0) and self.arr(k.split(":")[0]) is not None]
        return sorted(todo, key=lambda kr: kr[1]["at"])

    def target(self, key: str) -> Optional[Dict[str, Any]]:
        """What a chosen copy replaces: the files on disk (episode number -> file; 0 for a film),
        the entity for the title check, and the search that finds the release again."""
        parts = key.split(":")
        if parts[0] == "radarr":
            movie = self.get(f"/api/v3/movie/{parts[1]}", app="radarr")
            if not isinstance(movie, dict):
                return None
            files = self.files_for({"app": "radarr", "movie_id": movie["id"]})
            return {"app": "radarr", "entity": movie, "movie_id": movie["id"], "files": files,
                    "title": f"{movie.get('title')} ({movie.get('year')})", "search": f"/api/v3/release?movieId={movie['id']}"}
        series = next((s for s in self.get("/api/v3/series") or [] if str(s.get("id")) == parts[1]), None)
        if series is None:
            return None
        season = int(parts[2])
        inf = {"app": "sonarr", "series_id": series["id"], "season": season}
        numbers = sorted({e["episodeNumber"] for e in self.get(f"/api/v3/episode?seriesId={series['id']}") or []
                          if e.get("seasonNumber") == season})
        return dict(inf, entity=series, files=self.files_for(inf), numbers=numbers, title=f"{series.get('title')} S{season:02d}",
                    search=f"/api/v3/release?seriesId={series['id']}&seasonNumber={season}")

    @staticmethod
    def match(releases: List[Dict[str, Any]], req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The chosen release in a fresh search: same info hash, else the same title from the
        same indexer, else the same title anywhere."""
        if req.get("info_hash"):
            hit = next((r for r in releases if str(r.get("infoHash") or "").upper() == req["info_hash"]), None)
            if hit:
                return hit
        same = [r for r in releases if r.get("title") == req["title"]]
        return next((r for r in same if r.get("indexerId") == req.get("indexer_id")), same[0] if same else None)

    def start_chosen(self, key: str, req: Dict[str, Any]) -> Dict[str, Any]:
        app = key.split(":")[0]
        arr = self.arr(app)
        rec = self.state["better"].setdefault(key, {})
        rec.update(release=req["title"], asked=req["at"], updated=self.d.now)

        def done(result: str, state: str, take: bool = True, **extra: Any) -> Dict[str, Any]:
            rec["result"] = result
            if take:
                rec["taken"] = req["at"]
            return dict({"state": state}, **extra)

        t = self.target(key)
        if t is None:
            return done("not in the library any more", f"{req['title']}: its title is not in the library any more")
        rec["title"] = t["title"]
        base = {"app": app, "title": t["title"], "reason": "chosen copy", "release": req["title"]}
        if req.get("blocklist_id") and not self.d.watch_only and rec.get("unblocked") != req["at"]:
            st, _ = arr.request_json(f"/api/v3/blocklist/{req['blocklist_id']}", method="DELETE")
            rec["unblocked"] = req["at"]
            self.d.audit(dict(base, action="better_unblocklist", result="ok" if st in (200, 202, 204) else f"HTTP {st}"))
        releases = self.get(t["search"], timeout=240, app=app) or []
        rel = self.match(releases, req)
        if rel is None:
            self.d.audit(dict(base, action="better_not_found", detail=f"{len(releases)} releases in the search"))
            return done("not found in a new search (gone from the indexer?)", f"{t['title']}: the chosen release was not found")
        if app == "sonarr":     # episodes without a file count too: a Retry often fills a missing one
            episodes = sorted(covered(rel, t["numbers"]) & set(t["numbers"]))
            if not episodes:
                return done("it holds none of this season's episodes", f"{t['title']}: the release holds no episode of the season")
        else:
            episodes = [0]
        size = float(rel.get("size") or 0)
        if self.disk_free() < size + HEADROOM:
            self.d.audit(dict(base, action="better_waiting_space", new_gb=round(size / GB, 1)))
            return done(f"waiting for {round((size + HEADROOM) / GB)} GB free", f"{t['title']}: needs "
                        f"{round((size + HEADROOM) / GB)} GB free", take=False)
        if self.d.watch_only:
            self.d.audit(dict(base, action="would_grab_chosen", new_gb=round(size / GB, 1)))
            return done("would grab (the Doctor is watch-only)", f"{t['title']}: would grab the chosen copy")
        st, body = arr.request_json("/api/v3/release", method="POST", payload={"guid": rel["guid"], "indexerId": rel["indexerId"]})
        if st not in (200, 201):
            self.d.audit(dict(base, action="better_grab_failed", detail=f"HTTP {st} {str(body)[:120]}"))
            return done(f"grab failed (HTTP {st})", f"{t['title']}: grab failed")
        langs = " ".join(str((f.get("mediaInfo") or {}).get("audioLanguages", "")) for f in t["files"].values()).lower()
        need = self.language if self.language and has_language(rel, self.language) and LANG_CODES.get(self.language, "~") in langs else ""
        self.state["inflight"] = dict(
            {k: t[k] for k in ("app", "series_id", "season", "movie_id") if k in t},
            key=key, title=t["title"], chosen=True, grabbed=self.d.now, need_language=need,
            releases=[{"title": rel.get("title"), "guid": rel["guid"], "size": size, "episodes": episodes}],
            old={str(n): {"id": f["id"], "path": f.get("path"), "size": float(f.get("size") or 0)} for n, f in t["files"].items()})
        self.d.audit(dict(base, action="better_grab", new_gb=round(size / GB, 1)))
        return done("downloading", f"{t['title']}: downloading the chosen copy ({round(size / GB, 1)} GB)")

    # ------------------------------------------------------------ follow + import
    def record(self, inf: Dict[str, Any]) -> Dict[str, Any]:
        """Where a title's results are kept: chosen copies apart from the compact job's picks."""
        if inf.get("chosen"):
            return self.state["better"].setdefault(inf["key"], {"title": inf["title"]})
        return self.state["titles"].setdefault(inf["key"], {"title": inf["title"], "failures": 0})

    def follow(self) -> Dict[str, Any]:
        inf = self.state["inflight"]
        app = inf.get("app", "sonarr")
        rec = self.record(inf)
        if app == "radarr":
            entity = self.get(f"/api/v3/movie/{inf['movie_id']}", app="radarr") or {"title": inf["title"]}
            unknown = "includeUnknownMovieItems"
        else:
            entity = next((s for s in self.get("/api/v3/series") or [] if s.get("id") == inf["series_id"]), {"title": inf["title"]})
            unknown = "includeUnknownSeriesItems"
        queue = (self.get(f"/api/v3/queue?page=1&pageSize=1000&{unknown}=false", app=app) or {}).get("records") or []
        files_now = self.files_for(inf)
        pending = []
        for rel in inf["releases"]:
            if rel.get("imported"):
                continue
            if all(files_now.get(n) and files_now[n].get("id") != inf["old"].get(str(n), {}).get("id") for n in rel["episodes"]):
                rel["imported"] = self.d.now
                continue
            records = self.queue_records(queue, inf, rel)
            if records:
                state = str(records[0].get("trackedDownloadState") or "").lower()
                if state in ("importpending", "importblocked") and not rel.get("import_sent"):
                    problems = self.manual_import(inf, rel, entity, records[0])
                    if problems:
                        return self.reject(inf, rec, rel, records[0], problems)
                pending.append(rel["title"])
            elif rel.get("import_sent") and self.d.now - rel["import_sent"] < IMPORT_WAIT:
                pending.append(rel["title"])
            else:
                return self.fail(inf, rec, f"{rel['title']} left the queue without importing (removed, or replaced as stuck)")
        if pending:
            if self.d.now - inf["grabbed"] > INFLIGHT_LIMIT:
                return self.fail(inf, rec, "not finished within 7 days")
            return {"state": f"{inf['title']}: in progress", "pending": pending}
        return self.verify(inf, rec, files_now)

    def queue_records(self, queue: List[Dict[str, Any]], inf: Dict[str, Any], rel: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The queue items of a grabbed release. The queue shows the search title only until the
        client has the torrent's metadata; then it shows the torrent's own name, which can differ
        (seen live: "...MAX.WEB-DL.[TR EN]..." became "...MAX.Web-DL.[TR-EN]..."). So the items are
        also matched by download id (the torrent hash), read once from the grab in Sonarr's history."""
        app = inf.get("app", "sonarr")
        if app == "radarr":
            mine = [q for q in queue if q.get("movieId") == inf["movie_id"]]
            history_path = f"/api/v3/history/movie?movieId={inf['movie_id']}"
        else:
            mine = [q for q in queue if q.get("seriesId") == inf["series_id"]]
            history_path = f"/api/v3/history/series?seriesId={inf['series_id']}&seasonNumber={inf['season']}"
        by_title = [q for q in mine if q.get("title") == rel["title"]]
        if by_title:
            return by_title
        if not rel.get("download_id"):
            history = self.get(history_path, app=app) or []
            grabs = [h for h in history if isinstance(h, dict) and str(h.get("eventType")) in ("grabbed", "1")
                     and h.get("sourceTitle") == rel["title"] and h.get("downloadId")]
            if grabs:
                rel["download_id"] = max(grabs, key=lambda h: str(h.get("date") or ""))["downloadId"]
        did = str(rel.get("download_id") or "").lower()
        return [q for q in mine if did and str(q.get("downloadId") or "").lower() == did]

    def files_for(self, inf: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
        """Episode number -> its file for one season; a film's file is number 0."""
        if inf.get("app") == "radarr":
            films = [f for f in self.get(f"/api/v3/moviefile?movieId={inf['movie_id']}", app="radarr") or [] if isinstance(f, dict)]
            return {0: films[-1]} if films else {}
        episodes = {e["episodeFileId"]: e for e in self.get(f"/api/v3/episode?seriesId={inf['series_id']}") or []
                    if e.get("hasFile") and e.get("seasonNumber") == inf["season"]}
        out = {}
        for f in self.get(f"/api/v3/episodefile?seriesId={inf['series_id']}") or []:
            ep = episodes.get(f["id"])
            if ep:
                out[ep["episodeNumber"]] = dict(f, episodeId=ep["id"])
        return out

    def manual_import(self, inf: Dict[str, Any], rel: Dict[str, Any], series: Dict[str, Any],
                      record: Dict[str, Any]) -> List[str]:
        """The verified manual import of auto_import.py, over existing files: video files only,
        no samples, the series title in the name, exactly the expected episodes of this season."""
        if inf.get("app") == "radarr":
            return self.manual_import_movie(inf, rel, series, record)
        did = record.get("downloadId")
        # Never pass seriesId alongside downloadId in Sonarr v4: ManualImportController checks
        # seriesId first and scans the existing library folder instead of the download folder.
        items = self.get(f"/api/v3/manualimport?downloadId={did}&filterExistingFiles=false") or []
        videos = [f for f in items if is_video_non_sample(str(f.get("path") or ""))]
        mapped: Dict[int, Dict[str, Any]] = {}
        problems = []
        for f in videos:
            if (f.get("series") or {}).get("id") not in (None, inf["series_id"]):
                problems.append(f"{Path(str(f.get('path'))).name}: mapped to another series")
            eps = [e for e in f.get("episodes") or [] if e.get("seasonNumber") == inf["season"]]
            if not eps or len(eps) != len(f.get("episodes") or []):
                problems.append(f"{Path(str(f.get('path'))).name}: episodes not mapped to season {inf['season']}")
            if not title_matches_release(series, str(f.get("path") or ""), str(f.get("folderName") or "")):
                problems.append(f"{Path(str(f.get('path'))).name}: series title not in the name")
            for e in eps:
                if e["episodeNumber"] in mapped:
                    problems.append(f"episode {e['episodeNumber']} twice")
                mapped[e["episodeNumber"]] = f
        if set(mapped) != set(rel["episodes"]):
            problems.append(f"episodes {sorted(mapped)} do not match the expected {rel['episodes']}")
        base = {"app": "sonarr", "title": inf["title"], "reason": "compact import", "release": rel["title"]}
        if problems:
            rel["import_problems"] = problems[:5]
            self.d.audit(dict(base, action="compact_import_held", detail=problems[:5]))
            return problems
        files = []
        for f in {id(x): x for x in mapped.values()}.values():
            files.append({"path": f["path"], "folderName": f.get("folderName") or Path(str(f["path"])).parent.name,
                          "seriesId": inf["series_id"], "episodeIds": [e["id"] for e in f["episodes"]],
                          "quality": f.get("quality"), "languages": f.get("languages") or [{"id": 1, "name": "English"}],
                          "releaseGroup": f.get("releaseGroup", ""), "indexerFlags": f.get("indexerFlags", 0),
                          "releaseType": f.get("releaseType") or ("SeasonPack" if len(mapped) > 1 else "SingleEpisode"),
                          "downloadId": did})
        st, body = self.sonarr.request_json("/api/v3/command", method="POST",
                                            payload={"name": "ManualImport", "importMode": "auto", "files": files})
        rel["import_sent"] = self.d.now
        self.d.audit(dict(base, action="compact_import", result="ok" if st in (200, 201) else f"HTTP {st} {str(body)[:120]}",
                          files=len(files)))
        return []

    def manual_import_movie(self, inf: Dict[str, Any], rel: Dict[str, Any], movie: Dict[str, Any],
                            record: Dict[str, Any]) -> List[str]:
        """Radarr's side: exactly one video (no samples), for this film, with its title in the name."""
        did = record.get("downloadId")
        items = self.get(f"/api/v3/manualimport?downloadId={did}&movieId={inf['movie_id']}&filterExistingFiles=false",
                         app="radarr") or []
        videos = [f for f in items if is_video_non_sample(str(f.get("path") or ""))]
        problems = []
        if len(videos) != 1:
            problems.append(f"expected one video file, found {len(videos)}")
        for f in videos[:1]:
            if (f.get("movie") or {}).get("id") not in (None, inf["movie_id"]):
                problems.append(f"{Path(str(f.get('path'))).name}: mapped to another film")
            if not title_matches_release(movie, str(f.get("path") or ""), str(f.get("folderName") or "")):
                problems.append(f"{Path(str(f.get('path'))).name}: film title not in the name")
        base = {"app": "radarr", "title": inf["title"], "reason": "chosen copy import", "release": rel["title"]}
        if problems:
            rel["import_problems"] = problems[:5]
            self.d.audit(dict(base, action="compact_import_held", detail=problems[:5]))
            return problems
        f = videos[0]
        files = [{"path": f["path"], "folderName": f.get("folderName") or Path(str(f["path"])).parent.name,
                  "movieId": inf["movie_id"], "quality": f.get("quality"),
                  "languages": f.get("languages") or [{"id": 1, "name": "English"}],
                  "releaseGroup": f.get("releaseGroup", ""), "indexerFlags": f.get("indexerFlags", 0), "downloadId": did}]
        st, body = self.arr("radarr").request_json("/api/v3/command", method="POST",
                                                   payload={"name": "ManualImport", "importMode": "auto", "files": files})
        rel["import_sent"] = self.d.now
        self.d.audit(dict(base, action="compact_import", result="ok" if st in (200, 201) else f"HTTP {st} {str(body)[:120]}",
                          files=1))
        return []

    def reject(self, inf: Dict[str, Any], rec: Dict[str, Any], rel: Dict[str, Any], record: Dict[str, Any],
               problems: List[str]) -> Dict[str, Any]:
        """A release whose files are not what it claims (seen live: a "Season 02" pack holding
        season 3) is never imported. It is removed from the queue and blocklisted, so it is not
        grabbed again; nothing is searched in its place (the old files are fine), and the attempt
        counts as failed, so the next run can try the next candidate instead of waiting a week."""
        removed = ""
        if record.get("id") is not None:
            st, body = self.arr(inf.get("app", "sonarr")).request_json(
                f"/api/v3/queue/{record['id']}?removeFromClient=true&blocklist=true&skipRedownload=true", method="DELETE")
            removed = "removed and blocklisted" if st in (200, 202, 204) else f"could not remove it (HTTP {st})"
        self.d.alert("compact_import", f"{inf['title']}: {rel['title']} was not imported ({problems[0]}); {removed or 'left in the queue'}")
        return self.fail(inf, rec, f"{rel['title']} not imported: {problems[0]}; {removed or 'left in the queue'}")

    def verify(self, inf: Dict[str, Any], rec: Dict[str, Any], files_now: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
        episodes = sorted({n for rel in inf["releases"] for n in rel["episodes"]})
        old_size = sum(inf["old"][str(n)]["size"] for n in episodes if str(n) in inf["old"])
        new_size = sum(float(files_now[n].get("size") or 0) for n in episodes if n in files_now)
        label = (lambda n: "the film") if inf.get("app") == "radarr" else (lambda n: f"E{n:02d}")
        problems = [f"{label(n)} has no new file" for n in episodes
                    if n not in files_now or files_now[n].get("id") == inf["old"].get(str(n), {}).get("id")]
        if new_size >= old_size and not inf.get("chosen"):
            problems.append(f"not smaller ({round(new_size / GB, 1)} GB against {round(old_size / GB, 1)} GB)")
        code = LANG_CODES.get(inf.get("need_language") or "", "")
        for n in episodes:
            langs = str((files_now.get(n, {}).get("mediaInfo") or {}).get("audioLanguages", "")).lower()
            if code and langs and code not in langs and "und" not in langs:
                problems.append(f"{label(n)} lost its {inf['need_language']} audio ({langs})")
        base = {"app": inf.get("app", "sonarr"), "title": inf["title"], "reason": "compact verify"}
        self.state["inflight"] = None
        if inf.get("chosen"):
            return self.verified_chosen(inf, rec, base, problems, old_size, new_size)
        if problems:
            rec["last_result"] = "verify failed: " + "; ".join(problems[:3])
            self.d.alert("compact_verify", f"{inf['title']}: {problems[0]}. The old files are in the recycle bin for 7 days")
            self.d.audit(dict(base, action="compact_verify_failed", detail=problems[:5]))
            return {"state": f"{inf['title']}: verification failed", "problems": problems[:5]}
        saved = (old_size - new_size) / GB
        self.state["saved_gb"] += saved
        rec.update(last_result=f"replaced: {round(old_size / GB, 1)} GB -> {round(new_size / GB, 1)} GB", done=self.d.now,
                   saved_gb=round(saved, 1), failures=0)
        self.d.audit(dict(base, action="compact_done", saved_gb=round(saved, 1),
                          detail=f"{round(old_size / GB, 1)} GB -> {round(new_size / GB, 1)} GB"))
        return {"state": f"{inf['title']}: replaced, {round(saved, 1)} GB saved"}

    def verified_chosen(self, inf: Dict[str, Any], rec: Dict[str, Any], base: Dict[str, Any], problems: List[str],
                        old_size: float, new_size: float) -> Dict[str, Any]:
        """A chosen copy may be bigger or smaller; space saved counts only when it is smaller."""
        rec["updated"] = self.d.now
        if problems:
            rec["result"] = "verify failed: " + "; ".join(problems[:3])
            self.d.alert("compact_verify", f"{inf['title']}: {problems[0]}. The old files are in the recycle bin for 7 days")
            self.d.audit(dict(base, action="better_verify_failed", detail=problems[:5]))
            return {"state": f"{inf['title']}: verification failed", "problems": problems[:5]}
        change = f"{round(old_size / GB, 1)} GB -> {round(new_size / GB, 1)} GB"
        self.state["saved_gb"] += max(0.0, (old_size - new_size) / GB)
        rec.update(result=f"replaced: {change}", done=self.d.now)
        self.d.audit(dict(base, action="better_done", detail=change))
        return {"state": f"{inf['title']}: replaced with the chosen copy ({change})"}

    def _cleanup_siblings(self, inf: Dict[str, Any]) -> None:
        """Remove un-imported sibling queue items when a multi-release batch aborts, so completed
        episodes held as 'Not an upgrade' are never orphaned in the queue."""
        app = inf.get("app", "sonarr")
        arr = self.arr(app)
        if arr is None:
            return
        unknown = "includeUnknownMovieItems" if app == "radarr" else "includeUnknownSeriesItems"
        queue = (self.get(f"/api/v3/queue?page=1&pageSize=1000&{unknown}=false", app=app) or {}).get("records") or []
        seen_ids = set()
        for rel in inf.get("releases") or []:
            if rel.get("imported") or rel.get("import_sent"):
                continue
            for r in self.queue_records(queue, inf, rel):
                qid = r.get("id")
                if qid is not None and qid not in seen_ids:
                    seen_ids.add(qid)
                    arr.request_json(
                        f"/api/v3/queue/{qid}?removeFromClient=true&blocklist=false&skipRedownload=true",
                        method="DELETE",
                    )

    def fail(self, inf: Dict[str, Any], rec: Dict[str, Any], why: str) -> Dict[str, Any]:
        self._cleanup_siblings(inf)
        if inf.get("chosen"):
            rec.update(result="failed: " + why, updated=self.d.now)
            self.state["inflight"] = None
            self.d.audit({"app": inf.get("app", "sonarr"), "title": inf["title"], "reason": "chosen copy",
                          "action": "better_failed", "detail": why})
            return {"state": f"{inf['title']}: {why}"}
        rec["failures"] = rec.get("failures", 0) + 1
        if rec["failures"] >= MAX_FAILURES:
            rec["retry_after"] = self.d.now + RETRY_AFTER
            rec["failures"] = 0
            why += "; three candidates failed, retrying in 14 days"
        rec["last_result"] = "failed: " + why
        self.state["inflight"] = None
        self.d.audit({"app": "sonarr", "title": inf["title"], "reason": "compact", "action": "compact_failed", "detail": why})
        return {"state": f"{inf['title']}: {why}"}


# ------------------------------------------------------------------ space report
def space_report(data_dir: str, torrents: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Report only, nothing is deleted: torrent-folder files no torrent uses and not
    hardlinked into the library, the recycle bin, and Nova resume files whose video is gone."""
    root = Path(data_dir)
    out: Dict[str, Any] = {"data_dir": data_dir}
    if not data_dir or not root.is_dir():
        out["error"] = "data folder not found (pass --data-dir)"
        return out
    used = [Path(data_dir + str(t.get("content_path") or "")[len("/data"):]) for t in torrents or []
            if str(t.get("content_path") or "").startswith("/data/")]
    orphans, orphan_size = [], 0
    for dirpath, _, names in os.walk(root / "torrents"):
        for name in names:
            p = Path(dirpath) / name
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_nlink > 1 or any(p == u or u in p.parents for u in used):
                continue
            orphans.append(str(p.relative_to(root)))
            orphan_size += st.st_size
    out["torrent_orphans"] = {"files": len(orphans), "gb": round(orphan_size / GB, 2), "examples": orphans[:10]}
    recycle = root / "media" / ".recycle"
    size = sum(f.stat().st_size for f in recycle.rglob("*") if f.is_file()) if recycle.is_dir() else 0
    out["recycle_bin_gb"] = round(size / GB, 2)
    resume = [p for p in (root / "media").rglob("*.archos.resume.xml")] if (root / "media").is_dir() else []
    out["nova_resume_files"] = {"files": len(resume), "orphans": len([p for p in resume if not resume_video(p).exists()])}
    return out


def resume_video(resume: Path) -> Path:
    """Nova writes `.<video file name>.<n>.archos.resume.xml` beside the video (seen on a live
    server); the leading dot and the number are optional here."""
    name = re.sub(r"(\.\d+)?\.archos\.resume\.xml$", "", resume.name)
    return resume.with_name(name[1:] if name.startswith(".") else name)

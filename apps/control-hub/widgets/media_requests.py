"""
Widget: request tracker and cleanup suggestions (media pipeline plan section 9.7).

  GET  /api/media/tracker                 every open Seerr request with its pipeline stage, plus
                                          the ones completed in the last week
  POST /api/media/tracker/<id>/why        the app's own interactive search (GET /api/v3/release,
                                          which never grabs), summarized as the top rejection reasons
  GET  /api/media/cleanup                 films and whole seasons watched on the TVs (Nova's resume
                                          files) more than 30 days ago and not tagged keep
  POST /api/media/cleanup/delete          one suggestion: unmonitor it in Radarr/Sonarr, then delete
                                          its files through the app, so they go to the recycle bin
  POST /api/media/cleanup/keep            tag it `keep`: never suggested again

The hub never imports the media module (AGENTS.md section 1.6): it calls the apps' and Seerr's
HTTP APIs with the keys from config and reads the resume files under HDD_DATA.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from flask import Blueprint, jsonify, request

from config import HDD_DATA, SEERR_API_KEY, SEERR_URL
from core import media_cleanup as mc
from core import media_requests as mr
from core.media_activity import parse_ts
from widgets import download_doctor
from widgets import media_profiles as mp
from widgets.library_insights import _keep_tags, _set_keep

media_requests_bp = Blueprint("media_requests", __name__)

TRACKER_TTL = 120
CLEANUP_TTL = 1800
TITLE_TTL = 86400
WHY_TIMEOUT = 120


def _forget(*keys: str) -> None:
    with mp._lock:
        for k in keys:
            mp._cache.pop(k, None)


def _seerr(path: str, params: Optional[Dict[str, Any]] = None, timeout: float = 15) -> Any:
    resp = requests.get(f"{SEERR_URL.rstrip('/')}{path}", params=params or {},
                        headers={"X-Api-Key": SEERR_API_KEY, "Accept": "application/json"}, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _seerr_title(kind: str, tmdb_id: Any) -> Optional[str]:
    """Title of a request that is not in Radarr/Sonarr yet (cached for a day)."""
    def fetch():
        try:
            data = _seerr(f"/api/v1/{'movie' if kind == 'movie' else 'tv'}/{int(tmdb_id)}") or {}
        except (requests.RequestException, ValueError, TypeError):
            return None
        name = data.get("title") or data.get("name")
        year = str(data.get("releaseDate") or data.get("firstAirDate") or "")[:4]
        return f"{name} ({year})" if name and year and kind == "movie" else name
    return mp._cached(f"seerr-title:{kind}:{tmdb_id}", TITLE_TTL, fetch)


# ------------------------------------------------------------------ tracker
def build_tracker() -> Dict[str, Any]:
    if not (SEERR_URL and SEERR_API_KEY):
        return {"configured": False, "items": [], "errors": []}
    errors: List[str] = []
    try:
        data = _seerr("/api/v1/request", params={"take": 50, "skip": 0, "filter": "all", "sort": "added"})
        reqs = [r for r in (data or {}).get("results") or [] if isinstance(r, dict)]
    except (requests.RequestException, ValueError) as exc:
        return {"configured": True, "items": [], "errors": [f"Seerr: {type(exc).__name__}"]}
    apps = mp._apps()
    items: Dict[str, Dict[int, Dict[str, Any]]] = {"radarr": {}, "sonarr": {}}
    queues: Dict[str, Dict[int, List[Dict[str, Any]]]] = {"radarr": {}, "sonarr": {}}
    for app, (url, key) in apps.items():
        try:
            path = "/api/v3/movie" if app == "radarr" else "/api/v3/series"
            for it in mp._arr(app, "GET", path, timeout=30) or []:
                if app == "sonarr":
                    st = it.get("statistics") or {}
                    it = dict(it, hasFile=bool(st.get("episodeCount")) and float(st.get("percentOfEpisodes") or 0) >= 100)
                items[app][int(it["id"])] = it
            id_field = "movieId" if app == "radarr" else "seriesId"
            for rec in download_doctor._arr_queue(app, url.rstrip("/"), key):
                if rec.get(id_field) is not None:
                    queues[app].setdefault(int(rec[id_field]), []).append(rec)
        except (requests.RequestException, ValueError, KeyError) as exc:
            errors.append(f"{app.capitalize()}: {type(exc).__name__}")
    titles: Dict[str, str] = {}
    for r in reqs:
        media = r.get("media") or {}
        kind = "movie" if (r.get("type") or media.get("mediaType")) == "movie" else "tv"
        app = "radarr" if kind == "movie" else "sonarr"
        ext = media.get("externalServiceId")
        if (ext is None or int(ext) not in items[app]) and media.get("tmdbId"):
            name = _seerr_title(kind, media["tmdbId"])
            if name:
                titles[f"{kind}:{media['tmdbId']}"] = name
    rows = mr.build_tracker(reqs, items, queues, titles, time.time(), parse_ts)
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["stage"]] = counts.get(r["stage"], 0) + 1
    return {"configured": True, "items": rows, "counts": counts, "errors": errors,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def get_tracker_data(force: bool = False) -> Dict[str, Any]:
    if force:
        _forget("tracker")
    return mp._cached("tracker", TRACKER_TTL, build_tracker)


@media_requests_bp.route("/api/media/tracker", methods=["GET"])
def get_tracker():
    return jsonify(get_tracker_data(force=request.args.get("refresh") == "1"))


@media_requests_bp.route("/api/media/tracker/<int:req_id>/why", methods=["POST"])
def why_not_downloading(req_id: int):
    """Runs the app's interactive search for one request. Slow (every indexer is asked) and never
    grabs anything."""
    row = next((r for r in get_tracker_data().get("items") or [] if r.get("id") == req_id), None)
    if row is None:
        return jsonify({"success": False, "error": "That request is not on the tracker any more."}), 404
    if row.get("app_id") is None or row["app"] not in mp._apps():
        return jsonify({"success": False, "error": "It is not in Radarr or Sonarr yet."}), 409
    if row["app"] == "radarr":
        params = {"movieId": row["app_id"]}
    else:
        params = {"seriesId": row["app_id"], "seasonNumber": (row.get("seasons") or [1])[0]}
    try:
        releases = mp._arr(row["app"], "GET", "/api/v3/release", params=params, timeout=WHY_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"The search did not finish: {str(exc)[:160]}"}), 502
    return jsonify(dict(mr.summarize_rejections(releases), success=True, id=req_id, title=row["title"]))


# ------------------------------------------------------------------ cleanup
def _recycle_bins() -> Dict[str, Dict[str, Any]]:
    out = {}
    for app in mp._apps():
        try:
            cfg = mp._arr(app, "GET", "/api/v3/config/mediamanagement") or {}
            out[app] = {"path": cfg.get("recycleBin") or "", "days": cfg.get("recycleBinCleanupDays")}
        except Exception:  # noqa: BLE001
            out[app] = {"path": None, "days": None}
    return out


def build_cleanup(min_days: int = mc.MIN_DAYS) -> Dict[str, Any]:
    apps = mp._apps()
    out: Dict[str, Any] = {"configured": bool(apps) and bool(HDD_DATA), "min_days": min_days, "errors": [],
                           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if not out["configured"]:
        return dict(out, items=[], count=0, total_gb=0, resume_files=0, recycle_bins={})
    media_root = Path(HDD_DATA) / "media"
    resume = mc.scan_resume_files(media_root if media_root.is_dir() else Path(HDD_DATA))
    now = time.time()
    rows: List[Dict[str, Any]] = []
    if "radarr" in apps:
        try:
            rows += mc.suggest_movies(mp._arr("radarr", "GET", "/api/v3/movie", timeout=30) or [], resume, HDD_DATA,
                                      _keep_tags("radarr"), now, parse_ts, min_days)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"Radarr: {str(exc)[:160]}")
    if "sonarr" in apps:
        try:
            series = [s for s in mp._arr("sonarr", "GET", "/api/v3/series", timeout=30) or [] if isinstance(s, dict)]
            files = {}
            for s in series:
                if ((s.get("statistics") or {}).get("episodeFileCount") or 0) > 0:
                    files[s["id"]] = mp._arr("sonarr", "GET", "/api/v3/episodefile", params={"seriesId": s["id"]}, timeout=20) or []
            rows += mc.suggest_seasons(series, files, resume, HDD_DATA, _keep_tags("sonarr"), now, parse_ts, min_days)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"Sonarr: {str(exc)[:160]}")
    out.update(mc.summarize(rows))
    out["resume_files"] = len(resume)
    out["recycle_bins"] = _recycle_bins()
    return out


def get_cleanup_data(force: bool = False) -> Dict[str, Any]:
    if force:
        _forget("cleanup")
    return mp._cached("cleanup", CLEANUP_TTL, build_cleanup)


@media_requests_bp.route("/api/media/cleanup", methods=["GET"])
def get_cleanup():
    data = dict(get_cleanup_data(force=request.args.get("refresh") == "1"))
    data["items"] = [dict(r, watched_on=datetime.fromtimestamp(r["played_at"]).strftime("%Y-%m-%d") if r.get("played_at") else None)
                     for r in data.get("items") or []]
    return jsonify(data)


def _target(body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The suggestion the request names, from the current list only: nothing else can be deleted here."""
    try:
        kind, title_id = body.get("kind"), int(body.get("id"))
        season = int(body["season"]) if body.get("season") is not None else None
    except (TypeError, ValueError):
        return None
    key = mc.suggestion_key(kind, title_id, season)
    return next((r for r in get_cleanup_data().get("items") or []
                 if mc.suggestion_key(r["kind"], r["id"], r["season"]) == key), None)


def _delete_movie(movie_id: int) -> int:
    movie = mp._arr("radarr", "GET", f"/api/v3/movie/{movie_id}") or {}
    file_id = (movie.get("movieFile") or {}).get("id")
    if movie.get("monitored"):
        mp._arr("radarr", "PUT", f"/api/v3/movie/{movie_id}", payload=dict(movie, monitored=False))
    if file_id:
        mp._arr("radarr", "DELETE", f"/api/v3/moviefile/{file_id}")
    return 1 if file_id else 0


def _delete_season(series_id: int, season: int) -> int:
    series = mp._arr("sonarr", "GET", f"/api/v3/series/{series_id}") or {}
    seasons = [dict(s, monitored=False) if int(s.get("seasonNumber", -1)) == season else s for s in series.get("seasons") or []]
    mp._arr("sonarr", "PUT", f"/api/v3/series/{series_id}", payload=dict(series, seasons=seasons))
    files = mp._arr("sonarr", "GET", "/api/v3/episodefile", params={"seriesId": series_id}) or []
    ids = [f["id"] for f in files if int(f.get("seasonNumber", -1)) == season and f.get("id") is not None]
    if ids:
        mp._arr("sonarr", "DELETE", "/api/v3/episodefile/bulk", payload={"episodeFileIds": ids})
    return len(ids)


@media_requests_bp.route("/api/media/cleanup/delete", methods=["POST"])
def post_cleanup_delete():
    target = _target(request.get_json(silent=True) or {})
    if target is None:
        return jsonify({"success": False, "error": "That title is not on the cleanup list (refresh the list)."}), 404
    app = "radarr" if target["kind"] == "movie" else "sonarr"
    if app not in mp._apps():
        return jsonify({"success": False, "error": f"{app.title()} is not configured"}), 503
    try:
        count = _delete_movie(target["id"]) if app == "radarr" else _delete_season(target["id"], target["season"])
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"{app.title()} did not delete it: {str(exc)[:160]}"}), 502
    _forget("cleanup", "insights")
    bin_ = _recycle_bins().get(app) or {}
    where = (f"moved to the recycle bin (emptied after {bin_['days']} days)" if bin_.get("path") and bin_.get("days")
             else "moved to the recycle bin" if bin_.get("path") else "deleted (no recycle bin is set in the app)")
    return jsonify({"success": True, "title": target["title"], "files": count, "size_gb": target["size_gb"],
                    "message": f"{target['title']}: {count} file{'s' if count != 1 else ''} {where}. "
                               f"{app.title()} no longer monitors it, so it is not downloaded again."})


def _set_movie_keep(movie_id: int) -> None:
    tags = mp._arr("radarr", "GET", "/api/v3/tag") or []
    tag = next((t for t in tags if str(t.get("label", "")).lower() == "keep"), None)
    if tag is None:
        tag = mp._arr("radarr", "POST", "/api/v3/tag", payload={"label": "keep"})
    mp._arr("radarr", "PUT", "/api/v3/movie/editor", payload={"movieIds": [movie_id], "tags": [tag["id"]], "applyTags": "add"})


@media_requests_bp.route("/api/media/cleanup/keep", methods=["POST"])
def post_cleanup_keep():
    body = request.get_json(silent=True) or {}
    try:
        kind, title_id = body.get("kind"), int(body.get("id"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "id must be a number"}), 400
    if kind not in ("movie", "series"):
        return jsonify({"success": False, "error": "kind must be movie or series"}), 400
    app = "radarr" if kind == "movie" else "sonarr"
    if app not in mp._apps():
        return jsonify({"success": False, "error": f"{app.title()} is not configured"}), 503
    try:
        _set_movie_keep(title_id) if kind == "movie" else _set_keep(title_id, keep=True)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"Could not reach {app.title()}: {str(exc)[:160]}"}), 502
    _forget("cleanup", "insights")
    return jsonify({"success": True, "kind": kind, "id": title_id,
                    "message": "Tagged keep: never suggested for cleanup and never compacted."})

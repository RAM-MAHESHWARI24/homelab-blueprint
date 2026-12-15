"""
Widget: choose a better copy, and the blocklist with Retry (hub roadmap items 4 and 5).

POST /api/media/better/search          the app's own release search for one film or season,
                                       ranked (core/better_copy.py); never grabs
POST /api/media/better/choose          ask the Download Doctor to grab, import and verify one
                                       candidate from the last search
GET  /api/media/better/status          what happened to each chosen copy
GET  /api/media/blocklist              Radarr's and Sonarr's blocklists, newest first
POST /api/media/blocklist/retry        remove one entry and have the Doctor grab that release

The hub never grabs: a choice is a request in the hub's overrides file (the same file and lock
as "give more time" and "find compact version now"), which the Doctor's hourly compact run
takes before its own picks. Searches are kept in memory for an hour so a choice names a
release the hub has seen, by token; guids never reach the browser.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, jsonify, request

from config import DOCTOR_STATUS_FILE
from core import better_copy as bc
from core import library_insights as li
from widgets import download_doctor
from widgets import media_profiles as mp

better_copy_bp = Blueprint("better_copy", __name__)

SEARCH_TIMEOUT = 240        # every indexer is asked; a season search can take minutes
SEARCH_KEEP = 3600          # a choice must come from a search this recent
BLOCKLIST_TTL = 300
BLOCKLIST_PAGE = 50

_searches: Dict[str, Tuple[float, Dict[str, Dict[str, Any]]]] = {}
_searches_lock = threading.Lock()


def _doctor_compact() -> Dict[str, Any]:
    status = download_doctor._read_json(DOCTOR_STATUS_FILE, {}) or {}
    return status.get("compact") or {} if isinstance(status, dict) else {}


def _language() -> str:
    settings = (mp.read_status() or {}).get("settings") or {}
    return settings.get("language_name") or ""


def _target(kind: str, title_id: int, season: Optional[int]) -> Dict[str, Any]:
    """The title's files now: minutes, size, picture, language; and the release search's params."""
    if kind == "movie":
        movie = mp._arr("radarr", "GET", f"/api/v3/movie/{title_id}", timeout=20) or {}
        files = [f for f in mp._arr("radarr", "GET", "/api/v3/moviefile", params={"movieId": title_id}, timeout=20) or []
                 if isinstance(f, dict)]
        minutes = sum(li.runtime_minutes(f.get("mediaInfo"), movie.get("runtime") or 0) for f in files) or float(movie.get("runtime") or 0)
        return {"app": "radarr", "label": f"{movie.get('title') or 'Film'} ({movie.get('year') or '?'})", "files": files,
                "minutes": minutes, "numbers": [], "params": {"movieId": title_id}}
    series = mp._arr("sonarr", "GET", f"/api/v3/series/{title_id}", timeout=20) or {}
    episodes = [e for e in mp._arr("sonarr", "GET", "/api/v3/episode", params={"seriesId": title_id}, timeout=20) or []
                if isinstance(e, dict) and e.get("seasonNumber") == season]
    by_file = {e.get("episodeFileId"): e for e in episodes if e.get("hasFile")}
    files = [f for f in mp._arr("sonarr", "GET", "/api/v3/episodefile", params={"seriesId": title_id}, timeout=20) or []
             if isinstance(f, dict) and f.get("id") in by_file]
    numbers = sorted(by_file[f["id"]]["episodeNumber"] for f in files) or sorted(e["episodeNumber"] for e in episodes)
    runtime = float(series.get("runtime") or 0)
    minutes = sum(li.runtime_minutes(f.get("mediaInfo"), runtime) for f in files) or runtime * len(numbers)
    return {"app": "sonarr", "label": f"{series.get('title') or 'Series'} S{int(season or 0):02d}", "files": files,
            "minutes": minutes, "numbers": numbers, "params": {"seriesId": title_id, "seasonNumber": season}}


def _now_facts(files: List[Dict[str, Any]], minutes: float, language: str) -> Optional[Dict[str, Any]]:
    """The copy on disk, in the same terms as the candidates."""
    if not files or minutes <= 0:
        return None
    size = sum(float(f.get("size") or 0) for f in files)
    mi = files[0].get("mediaInfo") or {}
    rate = li.video_mbps(mi, size, minutes)
    codes = set().union(*(li.audio_codes(f.get("mediaInfo")) for f in files))
    return {"size_gb": round(size / bc.GB, 2), "gb_per_hour": round(size / bc.GB / (minutes / 60), 2),
            "video_mbps": round(rate, 2) if rate is not None else None, "codec": str(mi.get("videoCodec") or "?"),
            "resolution": mi.get("resolution"), "has_language": bool(language and codes & li.codes_for(language))}


@better_copy_bp.route("/api/media/better/search", methods=["POST"])
def post_search():
    body = request.get_json(silent=True) or {}
    kind = body.get("kind")
    try:
        title_id = int(body.get("id"))
        season = int(body["season"]) if body.get("season") is not None else None
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "id and season must be numbers"}), 400
    if kind not in ("movie", "series") or (kind == "series" and season is None):
        return jsonify({"success": False, "error": "kind must be movie, or series with a season"}), 400
    app = "radarr" if kind == "movie" else "sonarr"
    if app not in mp._apps():
        return jsonify({"success": False, "error": f"{app.title()} is not configured"}), 503
    key = bc.request_key(kind, title_id, season)
    language = _language()
    try:
        t = _target(kind, title_id, season)
        releases = mp._arr(app, "GET", "/api/v3/release", params=t["params"], timeout=SEARCH_TIMEOUT) or []
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"The search did not finish: {str(exc)[:160]}"}), 502
    now = _now_facts(t["files"], t["minutes"], language)
    ranked = bc.rank([r for r in releases if isinstance(r, dict)], key, t["minutes"], t["numbers"], language,
                     need_language=bool(now and now["has_language"]))
    with _searches_lock:
        for k in [k for k, (at, _) in _searches.items() if time.time() - at > SEARCH_KEEP]:
            _searches.pop(k, None)
        _searches[key] = (time.time(), {c["token"]: c for c in ranked["candidates"]})
    shown = [{k: v for k, v in c.items() if k not in ("indexer_id", "info_hash", "size")} for c in ranked["candidates"]]
    return jsonify({"success": True, "key": key, "title": t["label"], "language": language or None, "now": now,
                    "searched": len(releases), "total": ranked["total"], "candidates": shown})


def _save_request(key: str, req: Dict[str, Any]) -> Optional[str]:
    with download_doctor._overrides_lock:
        data = download_doctor._hub_overrides()
        data["better_copy"][key] = req
        try:
            download_doctor._write_overrides(data)
        except OSError as exc:
            return (f"Could not save the request ({exc}). On an upgraded install, re-run the installer so it "
                    "creates the Doctor's overrides.d folder.")
    return None


def _doctor_off() -> Optional[str]:
    mode = _doctor_compact().get("mode")
    if mode == "off":
        return "The Download Doctor is switched off (MEDIA_STUCK_DOWNLOADS=off), so nothing would grab it."
    return None


@better_copy_bp.route("/api/media/better/choose", methods=["POST"])
def post_choose():
    body = request.get_json(silent=True) or {}
    key, tok = str(body.get("key") or ""), str(body.get("token") or "")
    with _searches_lock:
        at, found = _searches.get(key, (0.0, {}))
        cand = found.get(tok) if time.time() - at < SEARCH_KEEP else None
    if cand is None:
        return jsonify({"success": False, "error": "That search is over an hour old or unknown. Search again."}), 409
    if not cand["choosable"]:
        return jsonify({"success": False, "error": f"That release can't be chosen: {cand['blocked']}."}), 409
    off = _doctor_off()
    if off:
        return jsonify({"success": False, "error": off}), 409
    req = {"at": time.time(), "title": cand["title"], "indexer_id": cand["indexer_id"], "size": cand["size"]}
    if cand.get("info_hash"):
        req["info_hash"] = cand["info_hash"]
    err = _save_request(key, req)
    if err:
        return jsonify({"success": False, "error": err}), 500
    watch = _doctor_compact().get("mode") == "watch-only"
    return jsonify({"success": True, "key": key, "release": cand["title"], "message":
                    "The Download Doctor is watch-only, so it will only log what it would grab." if watch else
                    "The Download Doctor grabs it on its next run (within the hour), imports it over the current file "
                    "and checks it. The old file goes to the recycle bin for 7 days."})


@better_copy_bp.route("/api/media/better/status", methods=["GET"])
def get_status():
    requests_ = download_doctor._hub_overrides().get("better_copy") or {}
    doctor = _doctor_compact()
    return jsonify({"items": bc.request_states(requests_, doctor.get("better") or {}), "mode": doctor.get("mode"),
                    "inflight": doctor.get("inflight")})


# ------------------------------------------------------------------ blocklist
def _blocklist_records(app: str) -> List[Dict[str, Any]]:
    page = mp._arr(app, "GET", "/api/v3/blocklist", params={"page": 1, "pageSize": BLOCKLIST_PAGE,
                                                            "sortKey": "date", "sortDirection": "descending"}, timeout=20) or {}
    return [r for r in page.get("records") or [] if isinstance(r, dict)]


def _season_map(records: List[Dict[str, Any]]) -> Dict[int, int]:
    """Sonarr's blocklist names episodes by id; the season comes from the series' episodes."""
    out: Dict[int, int] = {}
    for sid in {r.get("seriesId") for r in records if r.get("seriesId")}:
        for e in mp._arr("sonarr", "GET", "/api/v3/episode", params={"seriesId": sid}, timeout=20) or []:
            if isinstance(e, dict) and e.get("id") is not None:
                out[e["id"]] = int(e.get("seasonNumber") or 0)
    return out


def build_blocklist() -> Dict[str, Any]:
    rows, errors = [], []
    for app in ("radarr", "sonarr"):
        if app not in mp._apps():
            continue
        try:
            records = _blocklist_records(app)
            seasons = _season_map(records) if app == "sonarr" else {}
            rows += [r for r in (bc.blocklist_row(app, rec, seasons) for rec in records) if r]
        except Exception as exc:  # noqa: BLE001 - one app down must not hide the other
            errors.append(f"{app.title()}: {str(exc)[:160]}")
    rows.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    return {"configured": bool(mp._apps()), "items": rows, "errors": errors}


@better_copy_bp.route("/api/media/blocklist", methods=["GET"])
def get_blocklist():
    if request.args.get("refresh") == "1":
        _forget_blocklist()
    return jsonify(mp._cached("blocklist", BLOCKLIST_TTL, build_blocklist))


def _forget_blocklist() -> None:
    with mp._lock:
        mp._cache.pop("blocklist", None)


@better_copy_bp.route("/api/media/blocklist/retry", methods=["POST"])
def post_retry():
    body = request.get_json(silent=True) or {}
    app = body.get("app")
    try:
        entry_id = int(body.get("id"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "id must be a number"}), 400
    if app not in ("radarr", "sonarr") or app not in mp._apps():
        return jsonify({"success": False, "error": "app must be a configured radarr or sonarr"}), 400
    try:
        records = [r for r in _blocklist_records(app) if r.get("id") == entry_id]
        row = bc.blocklist_row(app, records[0], _season_map(records) if app == "sonarr" else {}) if records else None
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"Could not read the blocklist: {str(exc)[:160]}"}), 502
    if row is None:
        return jsonify({"success": False, "error": "That entry is not on the blocklist any more."}), 404
    off = _doctor_off()
    if off:
        return jsonify({"success": False, "error": off}), 409
    err = _save_request(row["key"], {"at": time.time(), "title": row["release"], "blocklist_id": entry_id, "size": 0})
    if err:
        return jsonify({"success": False, "error": err}), 500
    _forget_blocklist()
    return jsonify({"success": True, "key": row["key"], "release": row["release"], "message":
                    "On its next run (within the hour) the Download Doctor removes the entry, finds the release "
                    "again, grabs it and checks the import."})

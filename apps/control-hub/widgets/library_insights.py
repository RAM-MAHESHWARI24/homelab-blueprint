"""
Widget: Library insights and indexer scoreboard (media pipeline plan, section 9.4).

GET  /api/media/insights                     dual audio, wrong language, low bitrate, TV
                                             compatibility, oversized titles, disk forecast
POST /api/media/insights/search              search for a better copy of one title
POST /api/media/insights/compact             "find compact version now" / "never compact" /
                                             "allow compact" for one TV season or series
GET  /api/media/indexers/scoreboard          per-indexer track record and suggested priorities
POST /api/media/indexers/<id>/priority       change one Prowlarr priority (after confirmation)

The analysis is in core/library_insights.py. Library reads take a call per series, so
results are cached for 30 minutes; a change made here clears the cache.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import requests
from flask import Blueprint, jsonify, request

from config import DOCTOR_STATUS_FILE, HDD_DATA, PROWLARR_KEY_FILE, PROWLARR_URL, STORAGE_HISTORY_FILE
from core import library_insights as li
from core import storage_sizes
from widgets import download_doctor
from widgets import media_profiles as mp

library_insights_bp = Blueprint("library_insights", __name__)

INSIGHTS_TTL = 1800
SCOREBOARD_TTL = 1800
ACTIONS_WINDOW_DAYS = 30


# ------------------------------------------------------------------ sources
def _prowlarr_key() -> str:
    key = (os.getenv("PROWLARR_API_KEY") or "").strip()
    if key:
        return key
    try:
        return Path(PROWLARR_KEY_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _prowlarr(method: str, path: str, payload: Any = None, timeout: float = 10) -> Any:
    key = _prowlarr_key()
    if not key:
        raise RuntimeError("Prowlarr API key not found")
    resp = requests.request(method, f"{PROWLARR_URL.rstrip('/')}/api/v1{path}", json=payload,
                            headers={"X-Api-Key": key}, timeout=timeout)
    resp.raise_for_status()
    return resp.json() if resp.content else None


def _keep_tags(app: str) -> Set[int]:
    return {t["id"] for t in mp._arr(app, "GET", "/api/v3/tag") or []
            if isinstance(t, dict) and str(t.get("label", "")).lower() == "keep"}


def _min_sizes(app: str) -> Dict[str, float]:
    return {str((q.get("quality") or {}).get("name") or ""): float(q.get("minSize") or 0)
            for q in mp._arr(app, "GET", "/api/v3/qualitydefinition") or [] if isinstance(q, dict)}


def _doctor_status() -> Dict[str, Any]:
    try:
        with open(DOCTOR_STATUS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def doctor_actions(days: int = ACTIONS_WINDOW_DAYS) -> List[Dict[str, Any]]:
    """Real replacements from the Doctor's audit log (and its one rotated file)."""
    folder = Path(DOCTOR_STATUS_FILE).parent
    cutoff = time.time() - days * 86400
    out = []
    for name in ("actions.jsonl.1", "actions.jsonl"):
        try:
            with open(folder / name, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    ts = li._parse_ts(row.get("ts")) if isinstance(row, dict) else None
                    if ts and ts >= cutoff and row.get("action") in ("replace", "remove"):
                        out.append(row)
        except OSError:
            continue
    return out


def _settings() -> Dict[str, str]:
    status = mp.read_status() or {}
    settings = status.get("settings") or {}
    names = mp.profile_names(status)
    return {"language": settings.get("language_name") or "", "compact": names.get("compact") or "1080p Compact"}


def _forecast() -> Optional[Dict[str, Any]]:
    if not HDD_DATA:
        return None
    data_mount, mount_exists = storage_sizes.resolve_data_mount(HDD_DATA)
    probe_path = data_mount if mount_exists else HDD_DATA
    try:
        du = shutil.disk_usage(probe_path)
    except OSError:
        return None
    f = storage_sizes.compute_fill_forecast(STORAGE_HISTORY_FILE, data_mount, du.used, du.total) or {}
    left = _downloads_left()
    return dict(f, mount=HDD_DATA, free_gb=round(du.free / 1e9, 1), used_percent=round(100.0 * du.used / du.total, 1),
                downloads_left_gb=round(left / 1e9, 1) if left is not None else None,
                free_after_downloads_gb=round(max(du.free - left, 0) / 1e9, 1) if left is not None else None)


def _downloads_left() -> Optional[float]:
    """Bytes the apps' queued downloads still have to write; None when no app answered."""
    queues, answered = [], False
    for app in ("radarr", "sonarr"):
        if app not in mp._apps():
            continue
        try:
            data = mp._arr(app, "GET", "/api/v3/queue", params={"page": 1, "pageSize": 1000}, timeout=15) or {}
            queues.append(data.get("records") or [])
            answered = True
        except Exception:  # noqa: BLE001 - one app down: the figure is just missing that app
            continue
    return li.downloads_left_bytes(queues) if answered else None


def build_insights() -> Dict[str, Any]:
    apps = mp._apps()
    settings = _settings()
    compact_status = _doctor_status().get("compact") or {}
    out: Dict[str, Any] = {"configured": bool(apps), "language": settings["language"] or None,
                           "compact_profile": settings["compact"], "errors": [],
                           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    movies: Dict[str, Any] = {}
    series: Dict[str, Any] = {}
    if "radarr" in apps:
        try:
            movies = li.analyze_movies(mp._arr("radarr", "GET", "/api/v3/movie", timeout=30) or [],
                                       _min_sizes("radarr"), mp._profile_map("radarr"), _keep_tags("radarr"),
                                       settings["language"], settings["compact"])
        except Exception as exc:  # noqa: BLE001 - one app down must not hide the other
            out["errors"].append(f"Radarr: {str(exc)[:160]}")
    if "sonarr" in apps:
        try:
            rows = [s for s in mp._arr("sonarr", "GET", "/api/v3/series", timeout=30) or [] if isinstance(s, dict)]
            files = {}
            for s in rows:
                if ((s.get("statistics") or {}).get("episodeFileCount") or 0) > 0:
                    files[s["id"]] = mp._arr("sonarr", "GET", "/api/v3/episodefile",
                                             params={"seriesId": s["id"]}, timeout=20) or []
            series = li.analyze_series(rows, files, _min_sizes("sonarr"), mp._profile_map("sonarr"), _keep_tags("sonarr"),
                                       settings["language"], settings["compact"], compact_status)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"Sonarr: {str(exc)[:160]}")
    out["movies"] = movies
    out["series"] = series
    out["space"] = li.space_summary(movies, series, compact_status)
    out["compact_requests"] = download_doctor._hub_overrides().get("compact_next") or {}
    out["disk_forecast"] = _forecast()
    return out


def build_scoreboard() -> Dict[str, Any]:
    if not mp._apps():
        return {"configured": False, "indexers": [], "suggestions": []}
    try:
        indexers = [i for i in _prowlarr("GET", "/indexer") or [] if isinstance(i, dict)]
        prowlarr_error = None
    except Exception as exc:  # noqa: BLE001
        indexers, prowlarr_error = [], str(exc)[:160]
    board = li.scoreboard(mp.indexer_report(), doctor_actions(), indexers)
    return dict(board, configured=True, window_days=mp.INDEXER_WINDOW_DAYS, can_edit=not prowlarr_error,
                prowlarr_error=prowlarr_error)


# ------------------------------------------------------------------ endpoints
@library_insights_bp.route("/api/media/insights", methods=["GET"])
def get_insights():
    if request.args.get("refresh") == "1":
        _forget("insights")
    return jsonify(mp._cached("insights", INSIGHTS_TTL, build_insights))


@library_insights_bp.route("/api/media/indexers/scoreboard", methods=["GET"])
def get_scoreboard():
    return jsonify(mp._cached("scoreboard", SCOREBOARD_TTL, build_scoreboard))


def _forget(*keys: str) -> None:
    with mp._lock:
        for k in keys:
            mp._cache.pop(k, None)


@library_insights_bp.route("/api/media/insights/search", methods=["POST"])
def post_search():
    """Search for a better copy: the app's own search, so its profile decides what replaces the file."""
    body = request.get_json(silent=True) or {}
    kind = body.get("kind")
    try:
        title_id = int(body.get("id"))
        season = int(body["season"]) if body.get("season") is not None else None
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "id (and season) must be numbers"}), 400
    if kind == "movie":
        app, command = "radarr", {"name": "MoviesSearch", "movieIds": [title_id]}
    elif kind == "series":
        app = "sonarr"
        command = ({"name": "SeasonSearch", "seriesId": title_id, "seasonNumber": season} if season is not None
                   else {"name": "SeriesSearch", "seriesId": title_id})
    else:
        return jsonify({"success": False, "error": "kind must be movie or series"}), 400
    if app not in mp._apps():
        return jsonify({"success": False, "error": f"{app.title()} is not configured"}), 503
    try:
        mp._arr(app, "POST", "/api/v3/command", payload=command)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"Could not reach {app.title()}: {str(exc)[:160]}"}), 502
    return jsonify({"success": True, "app": app, "command": command["name"]})


def _set_keep(series_id: int, keep: bool) -> None:
    tags = mp._arr("sonarr", "GET", "/api/v3/tag") or []
    tag = next((t for t in tags if str(t.get("label", "")).lower() == "keep"), None)
    if tag is None:
        if not keep:
            return
        tag = mp._arr("sonarr", "POST", "/api/v3/tag", payload={"label": "keep"})
    mp._arr("sonarr", "PUT", "/api/v3/series/editor",
            payload={"seriesIds": [series_id], "tags": [tag["id"]], "applyTags": "add" if keep else "remove"})


@library_insights_bp.route("/api/media/insights/compact", methods=["POST"])
def post_compact():
    """next: the compact job searches this season on its next hourly run (watch-only still applies).
    never / allow: add or remove Sonarr's `keep` tag, which the compact job and the Doctor respect."""
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    try:
        series_id = int(body.get("series_id"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "series_id must be a number"}), 400
    if action == "next":
        try:
            season = int(body.get("season"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "season must be a number"}), 400
        with download_doctor._overrides_lock:
            data = download_doctor._hub_overrides()
            data["compact_next"][f"sonarr:{series_id}:{season}"] = time.time()
            try:
                download_doctor._write_overrides(data)
            except OSError as exc:
                return jsonify({"success": False, "error": f"Could not save the request ({exc}). On an upgraded "
                                "install, re-run the installer so it creates the Doctor's overrides.d folder."}), 500
        _forget("insights")
        return jsonify({"success": True, "action": action, "key": f"sonarr:{series_id}:{season}",
                        "message": "The compact job searches this season on its next run (within an hour)."})
    if action not in ("never", "allow"):
        return jsonify({"success": False, "error": "action must be next, never or allow"}), 400
    if "sonarr" not in mp._apps():
        return jsonify({"success": False, "error": "Sonarr is not configured"}), 503
    try:
        _set_keep(series_id, keep=action == "never")
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"Could not reach Sonarr: {str(exc)[:160]}"}), 502
    _forget("insights")
    return jsonify({"success": True, "action": action, "series_id": series_id})


@library_insights_bp.route("/api/media/indexers/<int:indexer_id>/priority", methods=["POST"])
def post_priority(indexer_id: int):
    """Prowlarr needs the whole indexer object back; its Full Sync passes the priority on to
    Radarr and Sonarr."""
    body = request.get_json(silent=True) or {}
    try:
        priority = int(body.get("priority"))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "priority must be a number"}), 400
    if not 1 <= priority <= 50:
        return jsonify({"success": False, "error": "priority must be between 1 and 50"}), 400
    try:
        current = _prowlarr("GET", f"/indexer/{indexer_id}")
        if not isinstance(current, dict):
            return jsonify({"success": False, "error": "Prowlarr has no such indexer"}), 404
        before = current.get("priority")
        current["priority"] = priority
        _prowlarr("PUT", f"/indexer/{indexer_id}", payload=current)
    except requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else 502
        return jsonify({"success": False, "error": f"Prowlarr refused the change (HTTP {code})"}), 404 if code == 404 else 502
    except Exception as exc:  # noqa: BLE001
        return jsonify({"success": False, "error": f"Could not reach Prowlarr: {str(exc)[:160]}"}), 502
    _forget("scoreboard")
    return jsonify({"success": True, "indexer": current.get("name"), "before": before, "priority": priority})

"""
Widget: Download Doctor and the unified media queue (media pipeline plan section 9.2).

Reads the Doctor's status.json (written by the media module's download_doctor.py, a root
cron job) and joins the Radarr/Sonarr queues with qBittorrent's torrents by download ID.
Actions on one download:
  replace    remove through the app's queue, blocklist, search again (what the Doctor does)
  remove     remove through the app's queue, no blocklist, no new search
  protect / unprotect / extend
             written to the hub's overrides file in the Doctor's overrides.d folder, which
             the Doctor reads next to its own overrides.json on every run

The hub never imports the media module (AGENTS.md section 1.6): it reads the status file
and writes the overrides file, both at paths from config.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from flask import Blueprint, jsonify

from config import DOCTOR_OVERRIDES_FILE, DOCTOR_STATUS_FILE, RADARR_API_KEY, RADARR_URL, SONARR_API_KEY, SONARR_URL
from core.telemetry_sampler import telemetry_lock, telemetry_state
from widgets.current_downloads import _queue_owner, _remove_through_app

download_doctor_bp = Blueprint("download_doctor", __name__)

_ID_RE = re.compile(r"^[0-9a-fA-F]{32,64}$")
EXTEND_HOURS = 24
_COMPACT_KEY_RE = re.compile(r"^sonarr:\d+:\d+$")
_BETTER_KEY_RE = re.compile(r"^(sonarr:\d+:\d+|radarr:\d+)$")
COMPACT_REQUEST_DAYS = 7
QUEUE_TTL = 10            # seconds: the card polls every 15 s; keep Radarr/Sonarr calls rare
PROFILES_TTL = 3600
LANG_BADGES = {"hindi": "HI", "english": "EN", "tamil": "TA", "telugu": "TE", "malayalam": "ML", "kannada": "KN",
               "bengali": "BN", "marathi": "MR", "spanish": "ES", "french": "FR", "german": "DE", "italian": "IT",
               "portuguese": "PT", "japanese": "JA", "korean": "KO", "arabic": "AR"}

_cache_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Any]] = {}
_overrides_lock = threading.Lock()


def _read_json(path: str, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _cached(key: str, ttl: float, fetch) -> Any:
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fetch()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ------------------------------------------------------------------ overrides
def _hub_overrides() -> Dict[str, Any]:
    """The hub's own overrides file, with expired "give more time" entries dropped."""
    data = _read_json(DOCTOR_OVERRIDES_FILE, {})
    if not isinstance(data, dict):
        data = {}
    now = time.time()
    protect = sorted({str(h).upper() for h in data.get("protect") or [] if _ID_RE.match(str(h))})
    extend = {}
    for h, until in (data.get("extend") or {}).items() if isinstance(data.get("extend"), dict) else []:
        try:
            if _ID_RE.match(str(h)) and float(until) > now:
                extend[str(h).upper()] = float(until)
        except (TypeError, ValueError):
            continue
    # "Find compact version now" requests (library insights); the Doctor uses each once.
    compact_next = {}
    for key, at in (data.get("compact_next") or {}).items() if isinstance(data.get("compact_next"), dict) else []:
        try:
            if _COMPACT_KEY_RE.match(str(key)) and now - float(at) < COMPACT_REQUEST_DAYS * 86400:
                compact_next[str(key)] = float(at)
        except (TypeError, ValueError):
            continue
    # "Choose a better copy" and blocklist Retry (widgets/better_copy.py); the Doctor marks each
    # one taken in its status, so an old request is only kept for the dashboard's sake.
    better = {}
    for key, req in (data.get("better_copy") or {}).items() if isinstance(data.get("better_copy"), dict) else []:
        try:
            if _BETTER_KEY_RE.match(str(key)) and isinstance(req, dict) and now - float(req.get("at")) < COMPACT_REQUEST_DAYS * 86400:
                better[str(key)] = req
        except (TypeError, ValueError):
            continue
    return {"protect": protect, "extend": extend, "compact_next": compact_next, "better_copy": better}


def _all_overrides() -> Dict[str, Any]:
    """The hub's file joined with the Doctor's own overrides.json (read-only here)."""
    mine = _hub_overrides()
    theirs = _read_json(str(Path(DOCTOR_STATUS_FILE).parent / "overrides.json"), {})
    theirs = theirs if isinstance(theirs, dict) else {}
    protect = set(mine["protect"]) | {str(h).upper() for h in theirs.get("protect") or [] if _ID_RE.match(str(h))}
    return {"protect": sorted(protect), "extend": mine["extend"]}


def _write_overrides(data: Dict[str, Any]) -> None:
    """Atomic write (tmp file in the same folder, then os.replace)."""
    path = Path(DOCTOR_OVERRIDES_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.chmod(tmp, 0o664)
    os.replace(tmp, path)


# ------------------------------------------------------------------ queue
def _arr_get(url: str, key: str, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    resp = requests.get(f"{url}{path}", params=params or {}, headers={"X-Api-Key": key}, timeout=6)
    resp.raise_for_status()
    return resp.json()


def _arr_queue(app: str, url: str, key: str) -> List[Dict[str, Any]]:
    extra = {"includeMovie": "true"} if app == "radarr" else {"includeSeries": "true", "includeEpisode": "true"}
    data = _arr_get(url, key, "/api/v3/queue", dict(page=1, pageSize=1000, **extra)) or {}
    return [dict(r, _app=app) for r in data.get("records", []) if isinstance(r, dict)]


def _profiles(app: str, url: str, key: str) -> Dict[int, str]:
    def fetch():
        try:
            return {int(p["id"]): str(p.get("name") or "") for p in _arr_get(url, key, "/api/v3/qualityprofile") or []}
        except Exception:  # noqa: BLE001 - names are a nicety
            return {}
    return _cached(f"profiles:{app}", PROFILES_TTL, fetch)


def _clean_title(app: str, recs: List[Dict[str, Any]]) -> str:
    rec = recs[0]
    if app == "radarr":
        movie = rec.get("movie") or {}
        name = movie.get("title") or rec.get("title") or ""
        return f"{name} ({movie['year']})" if movie.get("year") else str(name)
    name = (rec.get("series") or {}).get("title") or rec.get("title") or ""
    eps = sorted({(int(e["seasonNumber"]), int(e["episodeNumber"])) for e in (r.get("episode") or {} for r in recs)
                  if e.get("seasonNumber") is not None and e.get("episodeNumber") is not None})
    if len(eps) == 1:
        return f"{name} S{eps[0][0]:02d}E{eps[0][1]:02d}"
    seasons = sorted({s for s, _ in eps})
    if len(seasons) == 1:
        return f"{name} S{seasons[0]:02d} ({len(eps)} episodes)"
    return f"{name} ({len(eps)} episodes)" if eps else str(name)


def _languages(rec: Dict[str, Any]) -> List[str]:
    out = []
    for lang in rec.get("languages") or []:
        name = str((lang or {}).get("name") or "")
        if name and name.lower() not in ("unknown", "original"):
            badge = LANG_BADGES.get(name.lower(), name[:2].upper())
            if badge not in out:
                out.append(badge)
    return out


def _doctor_note(problem: Optional[Dict[str, Any]], mode: Optional[str]) -> Optional[str]:
    """"auto-replace in 3 h 20 m" (or "would replace in ..." while watch-only)."""
    if not problem:
        return None
    action = str(problem.get("action") or "")
    if action:
        return action
    patience, bad = problem.get("patience_hours"), float(problem.get("hours_bad") or 0)
    if patience is None:
        return "given more time"
    minutes = int(round(max(0.0, float(patience) - bad) * 60))
    when = f"{minutes // 60} h {minutes % 60:02d} m" if minutes >= 60 else f"{minutes} m"
    return f"{'auto-replace' if mode == 'active' else 'would replace'} in {when}"


def build_queue(status: Dict[str, Any], overrides: Dict[str, Any], torrents: List[Dict[str, Any]],
                records: List[Dict[str, Any]], profiles: Optional[Dict[str, Dict[int, str]]] = None,
                ports: Optional[Dict[str, Optional[int]]] = None) -> List[Dict[str, Any]]:
    """One row per download: the app's view (clean title, profile, quality, score, languages,
    indexer), qBittorrent's (progress, speed, swarm, health) and the Doctor's (reason, hours,
    patience). Problems first, then by title."""
    profiles, ports = profiles or {}, ports or {}
    by_hash = {str(t.get("hash", "")).upper(): t for t in torrents}
    doctor = {str(p.get("hash", "")).upper(): p for p in status.get("problems") or [] if p.get("hash")}
    protect = set(overrides.get("protect") or [])
    extend = overrides.get("extend") or {}
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for rec in records:
        did = str(rec.get("downloadId") or "").upper()
        if did:
            groups.setdefault(did, []).append(rec)
    rows = []
    for did, recs in groups.items():
        rec, app = recs[0], recs[0]["_app"]
        t = by_hash.get(did) or {}
        media = (rec.get("movie") if app == "radarr" else rec.get("series")) or {}
        slug = media.get("titleSlug")
        messages = [m for block in rec.get("statusMessages") or [] for m in (block or {}).get("messages") or []]
        rows.append({
            "download_id": did, "app": app, "title": _clean_title(app, recs), "release": rec.get("title"),
            "profile": profiles.get(app, {}).get(int(media.get("qualityProfileId") or 0)),
            "quality": ((rec.get("quality") or {}).get("quality") or {}).get("name"),
            "score": rec.get("customFormatScore"), "languages": _languages(rec), "indexer": rec.get("indexer"),
            "size_gb": round(float(rec.get("size") or 0) / 1e9, 2), "timeleft": rec.get("timeleft"),
            "app_state": rec.get("trackedDownloadState"), "app_message": messages[0] if messages else None,
            "episodes": len(recs) if app == "sonarr" else 0, "in_client": bool(t),
            "progress": t.get("progress"), "health": t.get("health"), "dl_mbs": t.get("dl_mbs"),
            "seeds": t.get("seeds"), "peers": t.get("peers"), "availability": t.get("availability"),
            "doctor": doctor.get(did), "doctor_note": _doctor_note(doctor.get(did), status.get("mode")),
            "protected": did in protect, "extended_until": extend.get(did),
            "app_port": ports.get(app), "app_path": f"/{'movie' if app == 'radarr' else 'series'}/{slug}" if slug else None,
            "title_kind": "movie" if app == "radarr" else "series", "title_id": media.get("id"),
        })
    return sorted(rows, key=lambda r: (r["doctor"] is None, str(r["title"]).lower()))


def _port(url: str) -> Optional[int]:
    try:
        return urlparse(url).port
    except ValueError:
        return None


def _apps() -> List[Tuple[str, str, str]]:
    return [(a, u, k) for a, u, k in (("radarr", RADARR_URL, RADARR_API_KEY), ("sonarr", SONARR_URL, SONARR_API_KEY)) if k]


# ------------------------------------------------------------------ routes
@download_doctor_bp.route("/api/media/doctor", methods=["GET"])
def get_doctor():
    status = _read_json(DOCTOR_STATUS_FILE, None)
    if not isinstance(status, dict):
        status = None
    return jsonify({"configured": status is not None, "status": status or {}, "overrides": _all_overrides()})


@download_doctor_bp.route("/api/media/queue", methods=["GET"])
def get_media_queue():
    status = _read_json(DOCTOR_STATUS_FILE, {})
    status = status if isinstance(status, dict) else {}
    records: List[Dict[str, Any]] = []
    errors: List[str] = []
    profiles: Dict[str, Dict[int, str]] = {}
    for app, url, key in _apps():
        try:
            records += _cached(f"queue:{app}", QUEUE_TTL, lambda a=app, u=url, k=key: _arr_queue(a, u, k))
            profiles[app] = _profiles(app, url, key)
        except Exception as e:  # noqa: BLE001 - one app down should not hide the other
            errors.append(f"{app}: {e}")
    with telemetry_lock:
        torrents = list((telemetry_state.get("torrents_queue") or {}).get("items") or [])
    ports = {"radarr": _port(RADARR_URL), "sonarr": _port(SONARR_URL)}
    return jsonify({"configured": bool(_apps()), "errors": errors, "doctor_configured": bool(status),
                    "doctor_mode": status.get("mode"), "watch_only_until": status.get("watch_only_until"),
                    "items": build_queue(status, _all_overrides(), torrents, records, profiles, ports),
                    "recent": status.get("recent") or []})


@download_doctor_bp.route("/api/media/doctor/<download_id>/<action>", methods=["POST"])
def doctor_action(download_id: str, action: str):
    if not _ID_RE.match(download_id or ""):
        return jsonify({"success": False, "error": "Invalid download id."}), 400
    did = download_id.upper()
    if action in ("protect", "unprotect", "extend"):
        with _overrides_lock:
            data = _hub_overrides()
            protect = set(data["protect"])
            if action == "protect":
                protect.add(did)
            elif action == "unprotect":
                protect.discard(did)
                data["extend"].pop(did, None)
            else:
                data["extend"][did] = time.time() + EXTEND_HOURS * 3600
            data["protect"] = sorted(protect)
            try:
                _write_overrides(data)
            except OSError as e:
                return jsonify({"success": False, "error": f"Could not save the override ({e}). On an upgraded "
                                "install, re-run the installer so it creates the Doctor's overrides.d folder."}), 500
        return jsonify({"success": True, "download_id": did, "action": action, "overrides": data})
    if action not in ("replace", "remove"):
        return jsonify({"success": False, "error": f"Unsupported action '{action}'."}), 400
    try:
        owner = _queue_owner(did)
    except RuntimeError as e:
        return jsonify({"success": False, "error": f"Could not ask Radarr/Sonarr: {e}"}), 502
    if owner is None:
        return jsonify({"success": False, "error": "No Radarr or Sonarr queue item has this download."}), 404
    replace = action == "replace"
    try:
        ok, err = _remove_through_app(owner, blocklist=replace, search=replace)
    except Exception as e:  # noqa: BLE001
        ok, err = False, f"Could not reach {owner[0]}: {e}"
    if not ok:
        return jsonify({"success": False, "error": err, "via": owner[0]}), 502
    clear_cache()
    return jsonify({"success": True, "download_id": did, "action": action, "via": owner[0],
                    "blocklisted": replace, "search_again": replace})

"""
Widget: Release profiles card and the per-title "1080p Family" switch (media pipeline plan 9.3).

Reads the status.json that the media module's `wire_arr.py profiles check` writes every 30
minutes (a root cron job): pack version, wizard choices, drift the pack can fix ("changes"),
drift that needs a manual step ("findings"), and the last apply.

  Check now / Re-apply   the root helper homelab-media-profiles (one sudoers line per action),
                         started detached; the card polls status.json and running.json
  Preferences            homelab-config-apply (config.json + mediaserver.env), then Re-apply;
                         a new default profile also becomes Seerr's default for requests
  Family switch          Radarr/Sonarr editor API with the hub's own keys, then a search

Also fetches what the media alert rules need (section 9.8): recent grabs and imports per
indexer, Prowlarr's failing indexers and new imports. The hub never imports the media module
(AGENTS.md section 1.6): it reads files at paths from config and calls the apps' HTTP APIs.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from flask import Blueprint, jsonify, request

from config import (
    MEDIA_PROFILES_HELPER,
    MEDIA_PROFILES_STATUS_FILE,
    PROWLARR_KEY_FILE,
    PROWLARR_URL,
    RADARR_API_KEY,
    RADARR_URL,
    SEERR_API_KEY,
    SEERR_URL,
    SONARR_API_KEY,
    SONARR_URL,
)
from widgets import config_center, download_doctor

media_profiles_bp = Blueprint("media_profiles", __name__)

DEFAULT_PROFILES = {"compact": "1080p Compact", "family": "1080p Family"}
KINDS = {"movie": ("radarr", "movie", "movieIds"), "series": ("sonarr", "series", "seriesIds")}
PREF_KEYS = {"language": "media_second_language", "default_profile": "media_default_profile", "codecs": "media_codecs",
             "seeding": "media_seeding", "stuck_downloads": "media_stuck_downloads"}
RUNNING_STALE = 30 * 60      # a running.json older than this is left over from a crash
STATUS_STALE = 3 * 3600      # the check runs every 30 minutes; older means the cron job stopped
LIBRARY_TTL = 300
INDEXER_TTL = 1800
IMPORTS_TTL = 300
INDEXER_WINDOW_DAYS = 30
SEARCH_LIMIT = 25
GRABBED, IMPORTED = 1, 3   # history event types (the same numbers in Radarr and Sonarr)

_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Any]] = {}


def _cached(key: str, ttl: float, fetch) -> Any:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fetch()
    with _lock:
        _cache[key] = (now, value)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def read_status() -> Optional[Dict[str, Any]]:
    return _read_json(Path(MEDIA_PROFILES_STATUS_FILE))


def _age_seconds(iso: Any, now: Optional[float] = None) -> Optional[float]:
    try:
        ts = datetime.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None
    return (time.time() if now is None else now) - ts


def running_job() -> Optional[Dict[str, Any]]:
    data = _read_json(Path(MEDIA_PROFILES_STATUS_FILE).parent / "running.json")
    if not data:
        return None
    age = _age_seconds(data.get("started_at"))
    return data if age is not None and age < RUNNING_STALE else None


def profile_names(status: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    names = ((status or {}).get("choices") or {}).get("default_profiles")
    return dict(names) if isinstance(names, dict) and names else dict(DEFAULT_PROFILES)


def _apps() -> Dict[str, Tuple[str, str]]:
    return {a: (u, k) for a, u, k in (("radarr", RADARR_URL, RADARR_API_KEY), ("sonarr", SONARR_URL, SONARR_API_KEY)) if k}


def _arr(app: str, method: str, path: str, params: Optional[Dict[str, Any]] = None, payload: Any = None,
         timeout: float = 10) -> Any:
    url, key = _apps()[app]
    resp = requests.request(method, f"{url.rstrip('/')}{path}", params=params or {}, json=payload,
                            headers={"X-Api-Key": key}, timeout=timeout)
    resp.raise_for_status()
    return resp.json() if resp.content else None


def _helper_ready() -> bool:
    return bool(MEDIA_PROFILES_HELPER and os.path.isfile(MEDIA_PROFILES_HELPER))


def start_job(action: str) -> Tuple[bool, str]:
    """Starts `homelab-media-profiles <action>` detached; it takes up to a few minutes."""
    if action not in ("check", "apply"):
        return False, "unknown action"
    if not _helper_ready():
        return False, "The release profiles helper is not installed. Re-run the installer to add it."
    if running_job():
        return False, "A check or re-apply is already running."
    cmd = ["sudo", "-n", MEDIA_PROFILES_HELPER, action]
    if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
        cmd = cmd[2:]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return False, str(exc)[:200]
    return True, "started"


# ------------------------------------------------------------------ library
def _profile_map(app: str) -> Dict[int, str]:
    url, key = _apps()[app]
    return download_doctor._profiles(app, url, key)


def _library(app: str) -> List[Dict[str, Any]]:
    coll = "movie" if app == "radarr" else "series"

    def fetch():
        rows = _arr(app, "GET", f"/api/v3/{coll}", timeout=20) or []
        return [{"id": r.get("id"), "title": r.get("title") or "", "year": r.get("year"),
                 "profile_id": r.get("qualityProfileId"),
                 "has_file": bool(r.get("hasFile")) if app == "radarr" else bool(((r.get("statistics") or {}).get("episodeFileCount") or 0))}
                for r in rows if isinstance(r, dict) and r.get("id") is not None]
    return _cached(f"library:{app}", LIBRARY_TTL, fetch)


def search_titles(query: str, profile_slug: str = "", names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Library titles matching `query` (or every title on one pack profile), with the counts per
    pack profile for the card."""
    names = names or dict(DEFAULT_PROFILES)
    slug_by_name = {v: k for k, v in names.items()}
    q = (query or "").strip().lower()
    items: List[Dict[str, Any]] = []
    counts = {slug: 0 for slug in names}
    errors: List[str] = []
    for app in _apps():
        kind = "movie" if app == "radarr" else "series"
        try:
            pmap = _profile_map(app)
            rows = _library(app)
        except Exception as exc:  # noqa: BLE001 - one app down should not hide the other
            errors.append(f"{app}: {exc}")
            continue
        for r in rows:
            pname = pmap.get(int(r.get("profile_id") or 0), "")
            slug = slug_by_name.get(pname, "")
            if slug:
                counts[slug] += 1
            if (q and q in r["title"].lower()) or (not q and profile_slug and slug == profile_slug):
                items.append({"kind": kind, "id": r["id"], "title": r["title"], "year": r.get("year"),
                              "profile": pname, "profile_slug": slug, "has_file": r["has_file"]})
    items.sort(key=lambda r: (r["title"].lower(), r.get("year") or 0))
    return {"items": items[:SEARCH_LIMIT], "total": len(items), "counts": counts, "errors": errors}


def switch_title(kind: str, title_id: int, slug: str, search: bool = True) -> Tuple[int, Dict[str, Any]]:
    """Moves one title to a pack profile and (by default) searches for it at once."""
    if kind not in KINDS:
        return 400, {"success": False, "error": "kind must be movie or series"}
    app, coll, ids_key = KINDS[kind]
    if app not in _apps():
        return 503, {"success": False, "error": f"{app.capitalize()} is not connected to the Control Hub."}
    names = profile_names(read_status())
    if slug not in names:
        return 400, {"success": False, "error": f"profile must be one of {', '.join(names)}"}
    target = names[slug]
    try:
        profiles = _arr(app, "GET", "/api/v3/qualityprofile") or []
        dest = next((p for p in profiles if p.get("name") == target), None)
        if dest is None:
            hint = " Choose a second audio language on the Release profiles card first." if slug == "family" else ""
            return 409, {"success": False, "error": f"{app.capitalize()} has no {target} profile.{hint}"}
        _arr(app, "PUT", f"/api/v3/{coll}/editor", payload={ids_key: [int(title_id)], "qualityProfileId": dest["id"]})
        searched = False
        if search:
            command = ({"name": "MoviesSearch", "movieIds": [int(title_id)]} if app == "radarr"
                       else {"name": "SeriesSearch", "seriesId": int(title_id)})
            _arr(app, "POST", "/api/v3/command", payload=command)
            searched = True
    except requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else 502
        return (404 if code == 404 else 502), {"success": False, "error": f"{app.capitalize()} answered HTTP {code}."}
    except requests.RequestException as exc:
        return 502, {"success": False, "error": f"Could not reach {app.capitalize()}: {exc}"}
    clear_cache()
    download_doctor.clear_cache()
    return 200, {"success": True, "kind": kind, "id": int(title_id), "profile": target, "profile_slug": slug,
                 "searched": searched, "via": app}


def _seerr_default(profile_name: str) -> str:
    """Points Seerr's default Radarr/Sonarr servers at `profile_name`. Returns a short note."""
    if not SEERR_API_KEY:
        return "Seerr is not connected; set its default profile in Seerr → Settings."
    headers = {"X-Api-Key": SEERR_API_KEY}
    changed, failed = [], []
    for app in ("radarr", "sonarr"):
        base = f"{SEERR_URL.rstrip('/')}/api/v1/settings/{app}"
        try:
            servers = requests.get(base, headers=headers, timeout=8).json()
            if app not in _apps() or not isinstance(servers, list):
                continue
            profiles = _arr(app, "GET", "/api/v3/qualityprofile") or []
            dest = next((p for p in profiles if p.get("name") == profile_name), None)
            if dest is None:
                continue
            for server in servers:
                if server.get("is4k") or server.get("activeProfileId") == dest["id"]:
                    continue
                server.update(activeProfileId=dest["id"], activeProfileName=dest["name"])
                resp = requests.put(f"{base}/{server['id']}", json=server, headers=headers, timeout=15)
                (changed if resp.ok else failed).append(app.capitalize())
        except (requests.RequestException, ValueError, KeyError):
            failed.append(app.capitalize())
    if failed:
        return f"Seerr's default for {', '.join(failed)} was not changed; set it in Seerr → Settings."
    return f"Seerr now requests {profile_name} by default." if changed else ""


# ------------------------------------------------------------------ alert inputs (section 9.8)
def _history_since(app: str, event: int, days: int) -> List[Dict[str, Any]]:
    date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = _arr(app, "GET", "/api/v3/history/since", params={"date": date, "eventType": event}, timeout=20)
    return [r for r in rows or [] if isinstance(r, dict)]


def indexer_report() -> Dict[str, Any]:
    """Grabs and imports per download (last 30 days), what is still queued, and Prowlarr's
    failing indexers. Cached for 30 minutes: the alert engine ticks every minute.
    ``imported_at`` keeps each download's first import time (the scoreboard's grab-to-import time)."""
    def fetch():
        grabs: List[Dict[str, Any]] = []
        imported: set = set()
        imported_at: Dict[str, str] = {}
        queued: set = set()
        for app in _apps():
            try:
                for r in _history_since(app, GRABBED, INDEXER_WINDOW_DAYS):
                    did = str(r.get("downloadId") or "").upper()
                    if did:
                        grabs.append({"download_id": did, "indexer": (r.get("data") or {}).get("indexer") or "",
                                      "date": r.get("date") or "", "app": app})
                for r in _history_since(app, IMPORTED, INDEXER_WINDOW_DAYS + 7):
                    did = str(r.get("downloadId") or "").upper()
                    if not did:
                        continue
                    imported.add(did)
                    when = str(r.get("date") or "")
                    if when and (did not in imported_at or when < imported_at[did]):
                        imported_at[did] = when
                q = _arr(app, "GET", "/api/v3/queue", params={"pageSize": 1000}) or {}
                queued |= {str(r.get("downloadId") or "").upper() for r in q.get("records") or []}
            except Exception:  # noqa: BLE001 - alerts work with whatever answered
                continue
        return {"grabs": grabs, "imported": imported, "imported_at": imported_at, "queued": queued,
                "prowlarr": _prowlarr_failures()}
    return _cached("indexers", INDEXER_TTL, fetch)


def _prowlarr_failures() -> List[Dict[str, Any]]:
    key = (os.getenv("PROWLARR_API_KEY") or "").strip()
    if not key:
        try:
            key = Path(PROWLARR_KEY_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            return []
    headers = {"X-Api-Key": key}
    base = f"{PROWLARR_URL.rstrip('/')}/api/v1"
    try:
        statuses = requests.get(f"{base}/indexerstatus", headers=headers, timeout=8).json()
        if not statuses:
            return []
        names = {i.get("id"): i.get("name") for i in requests.get(f"{base}/indexer", headers=headers, timeout=8).json()}
    except (requests.RequestException, ValueError, AttributeError):
        return []
    return [{"indexer": names.get(s.get("indexerId")) or f"indexer {s.get('indexerId')}",
             "disabled_till": s.get("disabledTill"), "since": s.get("initialFailure")}
            for s in statuses if isinstance(s, dict)]


def recent_imports() -> List[Dict[str, Any]]:
    """The newest import events of both apps (cached 5 minutes), oldest first."""
    def fetch():
        out: List[Dict[str, Any]] = []
        for app in _apps():
            include = {"includeMovie": "true"} if app == "radarr" else {"includeSeries": "true"}
            try:
                data = _arr(app, "GET", "/api/v3/history", params=dict(page=1, pageSize=50, sortKey="date",
                                                                      sortDirection="descending",
                                                                      eventType=IMPORTED, **include))
            except Exception:  # noqa: BLE001
                continue
            for r in (data or {}).get("records") or []:
                media = r.get("movie") if app == "radarr" else r.get("series")
                media = media or {}
                title = media.get("title") or r.get("sourceTitle") or ""
                if app == "radarr" and media.get("year"):
                    title = f"{title} ({media['year']})"
                out.append({"app": app, "id": int(r.get("id") or 0), "download_id": str(r.get("downloadId") or "").upper(),
                            "title": title, "release": r.get("sourceTitle") or "",
                            "languages": [str((x or {}).get("name") or "") for x in r.get("languages") or []],
                            "formats": [str((x or {}).get("name") or "") for x in r.get("customFormats") or []],
                            "original_language": str((media.get("originalLanguage") or {}).get("name") or "")})
        return sorted(out, key=lambda r: (r["app"], r["id"]))
    return _cached("imports", IMPORTS_TTL, fetch)


# ------------------------------------------------------------------ routes
@media_profiles_bp.route("/api/media/profiles", methods=["GET"])
def get_profiles():
    status = read_status()
    age = _age_seconds((status or {}).get("checked_at"))
    return jsonify({
        "configured": status is not None,
        "status": status or {},
        "running": running_job(),
        "stale": age is not None and age > STATUS_STALE,
        "can_run": _helper_ready(),
        "can_edit": config_center._config_apply_available(),
        "profiles": profile_names(status),
    })


@media_profiles_bp.route("/api/media/profiles/apply", methods=["POST"])
def apply_profiles():
    ok, msg = start_job("apply")
    if not ok:
        return jsonify({"success": False, "error": msg}), (409 if "already" in msg else 503)
    return jsonify({"success": True, "message": "Re-applying the release profiles; this takes a minute or two."}), 202


@media_profiles_bp.route("/api/media/profiles/check", methods=["POST"])
def check_profiles():
    ok, msg = start_job("check")
    if not ok:
        return jsonify({"success": False, "error": msg}), (409 if "already" in msg else 503)
    return jsonify({"success": True, "message": "Checking the apps against the release profiles."}), 202


@media_profiles_bp.route("/api/media/profiles/preferences", methods=["PUT"])
def put_preferences():
    """Saves the wizard's release choices (validated by homelab-config-apply with the wizard's own
    rules), then re-applies the pack so the apps follow at once."""
    body = request.get_json(silent=True) or {}
    payload = {PREF_KEYS[k]: v for k, v in body.items() if k in PREF_KEYS}
    if not payload:
        return jsonify({"success": False, "error": f"Send at least one of: {', '.join(PREF_KEYS)}."}), 400
    if not config_center._config_apply_available():
        return jsonify({"success": False, "error": "Settings can only be changed on an installed blueprint "
                        "(the homelab-config-apply helper is missing)."}), 503
    result = config_center._run_config_apply("apply", payload, timeout=60)
    if result is None:
        return jsonify({"success": False, "error": "The settings helper did not answer."}), 502
    if not result.get("ok"):
        return jsonify({"success": False, "error": result.get("error") or "Rejected.",
                        "errors": result.get("errors") or []}), 400
    changes = result.get("changes") or []
    notes: List[str] = []
    if changes:
        ok, msg = start_job("apply")
        notes.append("Re-applying the release profiles now." if ok else f"Saved, but the re-apply did not start: {msg}")
        if any(c.get("field") == "media_default_profile" for c in changes):
            slug = next(c.get("new") for c in changes if c.get("field") == "media_default_profile")
            note = _seerr_default(profile_names(read_status()).get(str(slug), ""))
            if note:
                notes.append(note)
    return jsonify({"success": True, "changes": changes, "notes": notes})


@media_profiles_bp.route("/api/media/titles", methods=["GET"])
def get_titles():
    if not _apps():
        return jsonify({"configured": False, "items": [], "counts": {}, "errors": []})
    query = str(request.args.get("q") or "")[:80]
    slug = str(request.args.get("profile") or "")
    return jsonify(dict(search_titles(query, slug, profile_names(read_status())), configured=True))


@media_profiles_bp.route("/api/media/titles/<kind>/<int:title_id>/profile", methods=["POST"])
def post_title_profile(kind: str, title_id: int):
    body = request.get_json(silent=True) or {}
    code, data = switch_title(kind, title_id, str(body.get("profile") or ""), search=body.get("search", True) is not False)
    return jsonify(data), code

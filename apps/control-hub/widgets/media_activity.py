"""
Widget: media activity feed and family notifications (media pipeline plan section 9.6).

GET /api/media/activity    the last three days of Radarr and Sonarr history as one line per
                           download, the apps' health warnings, and downloads waiting for a
                           manual import. Cached for a minute; the Overview's Live Activity
                           card shows it.

Family notifications ("Ready to watch on the TV: ...") go to their own ntfy topic or Telegram
chat, separate from admin alerts. The alert engine calls family_collect() on its one-minute
tick, so they share its quiet hours and its state file.

The hub never imports the media module (AGENTS.md section 1.6): it calls the apps' HTTP APIs
with the keys from config.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from flask import Blueprint, jsonify, request

from config import RADARR_API_KEY, RADARR_URL, SONARR_API_KEY, SONARR_URL
from core import alerts
from core import media_activity as ma
from widgets import download_doctor

media_activity_bp = Blueprint("media_activity", __name__)

ACTIVITY_TTL = 60
_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Any]] = {}


def _apps() -> List[Tuple[str, str, str]]:
    return [(a, u.rstrip("/"), k) for a, u, k in (("radarr", RADARR_URL, RADARR_API_KEY), ("sonarr", SONARR_URL, SONARR_API_KEY))
            if u and k]


def _get(url: str, key: str, path: str, params: Optional[Dict[str, Any]] = None, timeout: float = 15) -> Any:
    resp = requests.get(f"{url}{path}", params=params or {}, headers={"X-Api-Key": key}, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _history(app: str, url: str, key: str, days: int = ma.FEED_DAYS) -> List[Dict[str, Any]]:
    date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    extra = {"includeMovie": "true"} if app == "radarr" else {"includeSeries": "true", "includeEpisode": "true"}
    rows = _get(url, key, "/api/v3/history/since", dict(date=date, **extra), timeout=20)
    return [r for r in rows or [] if isinstance(r, dict)]


def build_activity() -> Dict[str, Any]:
    apps = _apps()
    if not apps:
        return {"configured": False, "events": [], "health": [], "attention": [], "errors": []}
    lists, health, attention, errors = [], [], [], []
    for app, url, key in apps:
        name = app.capitalize()
        try:
            lists.append(ma.build_events(app, _history(app, url, key)))
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"{name} history: {type(exc).__name__}")
        try:
            health += ma.health_items(app, _get(url, key, "/api/v3/health", timeout=6))
        except (requests.RequestException, ValueError):
            errors.append(f"{name} health")
        try:
            attention += ma.attention_items(app, download_doctor._arr_queue(app, url, key))
        except (requests.RequestException, ValueError):
            errors.append(f"{name} queue")
    return {"configured": True, "events": ma.merge_events(*lists), "health": health, "attention": attention,
            "errors": errors, "complete": len(lists) == len(apps),
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def get_activity(force: bool = False) -> Dict[str, Any]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get("activity")
        if hit and not force and now - hit[0] < ACTIVITY_TTL:
            return hit[1]
    value = build_activity()
    with _lock:
        _cache["activity"] = (now, value)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ------------------------------------------------------------------ family notifications
def family_collect(config: Dict[str, Any], state: Dict[str, Any], now: Optional[datetime] = None, senders=None) -> List[str]:
    """Called on every alert tick. Sends "Ready to watch" messages for new first imports and
    returns their titles. Never raises: a broken feed must not stop the admin alerts."""
    fam = config.get("family") or {}
    fstate = state.setdefault("family", {})
    if not fam.get("enabled"):
        ma.family_tick(fam, fstate, None, 0, False)
        return []
    now = now or datetime.now().astimezone()
    try:
        data = get_activity()
    except Exception:  # noqa: BLE001
        data = {"configured": False}
    # A partial feed (one app unreachable) would mark nothing seen for that app and is
    # harmless; no feed at all must not start the "seen" baseline, or nothing is replayed.
    events = data.get("events") if data.get("configured") and data.get("complete") else None
    if events is None and "started" not in fstate:
        return []
    messages = ma.family_tick(fam, fstate, events, now.timestamp(), alerts.in_quiet_hours(config, now))
    sent = []
    for title, body in messages:
        results = alerts.deliver_family(config, alerts.Outgoing("info", title, body), senders=senders)
        error = "; ".join(f"{k}: {v}" for k, v in results.items() if v) or None
        fstate["last"] = {"at": now.isoformat(timespec="seconds"), "error": error}
        history = fstate.setdefault("history", [])
        history.insert(0, {"at": now.isoformat(timespec="seconds"), "title": title, "message": body, "error": error})
        del history[ma.FAMILY_HISTORY_LIMIT:]
        sent.append(title)
    return sent


# ------------------------------------------------------------------ routes
@media_activity_bp.route("/api/media/activity", methods=["GET"])
def media_activity():
    data = dict(get_activity(force=request.args.get("refresh") == "1"))
    data.pop("complete", None)
    data["events"] = [{k: v for k, v in e.items() if k != "at_ts"} for e in data.get("events") or []]
    return jsonify(data)

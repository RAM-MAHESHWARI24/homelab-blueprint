"""
Media activity feed and family notifications (media pipeline plan section 9.6). Pure functions:
no HTTP, no Flask, so the rules are easy to test.

The feed is built from Radarr's and Sonarr's own history (polled by widgets/media_activity.py)
rather than from webhooks: nothing has to be wired inside the apps, the media module never
needs the hub's address or token, and nothing is lost while the hub restarts.

  history records  ->  build_events()     one row per download, in its latest state:
                                          downloading, imported, replaced, failed
  /api/v3/health   ->  health_items()     warnings and errors the apps report
  /api/v3/queue    ->  attention_items()  downloads waiting for a manual import
  events           ->  family_tick()      "Ready to watch on the TV" for first imports only

Only whitelisted fields leave this module: grab records carry Prowlarr download URLs with an
API key in them, and those must never reach the browser or a notification.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

FEED_DAYS = 3
FEED_LIMIT = 40
REPLACE_WINDOW = 6 * 3600     # a deleted file this close to an import means the import replaced it
SETTLE_SECONDS = 180          # a season pack imports episode by episode; wait until it is done
FAMILY_SEEN_LIMIT = 400
FAMILY_HISTORY_LIMIT = 20

GRABBED, IMPORTED, FAILED, DELETED, IGNORED = "grabbed", "imported", "failed", "deleted", "ignored"

# History event types: Radarr and Sonarr send names; older builds and some filters use numbers.
_NAMES = {
    "grabbed": GRABBED,
    "downloadfolderimported": IMPORTED,
    "downloadfailed": FAILED,
    "moviefiledeleted": DELETED,
    "episodefiledeleted": DELETED,
    "downloadignored": IGNORED,
}
_NUMBERS = {
    "radarr": {1: GRABBED, 3: IMPORTED, 4: FAILED, 6: DELETED, 9: IGNORED},
    "sonarr": {1: GRABBED, 3: IMPORTED, 4: FAILED, 5: DELETED, 8: IGNORED},
}

NOT_A_LANGUAGE = {"", "unknown", "original", "any"}
ATTENTION_STATES = {"importpending", "importblocked", "failedpending"}


def event_kind(app: str, value: Any) -> Optional[str]:
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        return _NUMBERS.get(app, {}).get(int(value))
    return _NAMES.get(str(value or "").lower())


def parse_ts(value: Any) -> Optional[float]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _media_key(app: str, rec: Dict[str, Any]) -> Optional[int]:
    value = rec.get("movieId") if app == "radarr" else rec.get("episodeId")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _title(app: str, recs: List[Dict[str, Any]]) -> Tuple[str, int]:
    """'Dune (2021)', 'Show S02E05', 'Show S02 (10 episodes)' and the episode count."""
    rec = recs[0]
    if app == "radarr":
        movie = rec.get("movie") or {}
        name = movie.get("title") or rec.get("sourceTitle") or "A film"
        return (f"{name} ({movie['year']})" if movie.get("year") else str(name)), 0
    name = (rec.get("series") or {}).get("title") or rec.get("sourceTitle") or "A show"
    eps = sorted({(int(e["seasonNumber"]), int(e["episodeNumber"])) for e in (r.get("episode") or {} for r in recs)
                  if e.get("seasonNumber") is not None and e.get("episodeNumber") is not None})
    if len(eps) == 1:
        return f"{name} S{eps[0][0]:02d}E{eps[0][1]:02d}", 1
    seasons = sorted({s for s, _ in eps})
    if len(seasons) == 1:
        return f"{name} S{seasons[0]:02d}", len(eps)
    return str(name), len(eps)


def languages(recs: Iterable[Dict[str, Any]]) -> List[str]:
    seen: List[str] = []
    for r in recs:
        for lang in r.get("languages") or []:
            name = str((lang or {}).get("name") or "").strip()
            if name.lower() not in NOT_A_LANGUAGE and name not in seen:
                seen.append(name)
    return seen


def _quality(rec: Dict[str, Any]) -> Optional[str]:
    q = ((rec.get("quality") or {}).get("quality") or {}).get("name")
    return str(q) if q else None


def _indexer(recs: List[Dict[str, Any]]) -> Optional[str]:
    for r in recs:
        name = str((r.get("data") or {}).get("indexer") or "").strip()
        if name:
            return name[: -len(" (Prowlarr)")] if name.endswith(" (Prowlarr)") else name
    return None


def build_events(app: str, records: List[Dict[str, Any]], limit: int = FEED_LIMIT) -> List[Dict[str, Any]]:
    """One event per download (or per manual import without a download), newest first.
    The latest state wins: an import after a failure is 'imported', a grab with nothing after
    it is still downloading. An import next to a deleted file of the same film or episode
    replaced an older copy (an upgrade or a compact replacement): 'replaced'."""
    deletes: Dict[int, List[float]] = {}
    groups: Dict[str, List[Tuple[float, str, Dict[str, Any]]]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        kind = event_kind(app, rec.get("eventType"))
        ts = parse_ts(rec.get("date"))
        if kind is None or ts is None:
            continue
        if kind == DELETED:
            key = _media_key(app, rec)
            if key is not None:
                deletes.setdefault(key, []).append(ts)
            continue
        if kind == IGNORED:
            continue
        did = str(rec.get("downloadId") or "").upper()
        group = did or f"h{rec.get('id')}"
        groups.setdefault(group, []).append((ts, kind, rec))

    events: List[Dict[str, Any]] = []
    for group, rows in groups.items():
        rows.sort(key=lambda r: r[0])
        last_ts, last_kind, _ = rows[-1]
        imports = [r for ts, k, r in rows if k == IMPORTED]
        if imports:
            state = IMPORTED
            replaced = any(abs(ts - d) <= REPLACE_WINDOW
                           for ts, k, r in rows if k == IMPORTED
                           for d in deletes.get(_media_key(app, r) or -1, []))
            shown = imports
        elif last_kind == FAILED:
            state, replaced, shown = FAILED, False, [r for _, k, r in rows if k == FAILED]
        else:
            state, replaced, shown = GRABBED, False, [r for _, k, r in rows if k == GRABBED]
        if not shown:
            continue
        title, episodes = _title(app, shown)
        failed_msg = None
        if state == FAILED:
            failed_msg = str((shown[-1].get("data") or {}).get("message") or "").strip()[:160] or None
        events.append({
            "id": f"{app}:{group}",
            "app": app,
            "kind": "replaced" if replaced else ("downloading" if state == GRABBED else state),
            "title": title,
            "episodes": episodes,
            "at": _iso(last_ts),
            "at_ts": last_ts,
            "release": str(shown[-1].get("sourceTitle") or "")[:200] or None,
            "quality": _quality(shown[-1]),
            "languages": languages(shown),
            "indexer": _indexer([r for _, k, r in rows if k == GRABBED]),
            "message": failed_msg,
        })
    events.sort(key=lambda e: e["at_ts"], reverse=True)
    return events[:limit]


def merge_events(*lists: List[Dict[str, Any]], limit: int = FEED_LIMIT) -> List[Dict[str, Any]]:
    out = [e for lst in lists for e in lst]
    out.sort(key=lambda e: e["at_ts"], reverse=True)
    return out[:limit]


def health_items(app: str, rows: Any) -> List[Dict[str, Any]]:
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        level = str(r.get("type") or "").lower()
        if level not in ("warning", "error"):
            continue
        out.append({"app": app, "level": level, "source": str(r.get("source") or ""),
                    "message": str(r.get("message") or "").strip()[:240]})
    return out


def attention_items(app: str, queue: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Downloads the app will not import on its own (a manual import or a decision is needed)."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in queue or []:
        if not isinstance(r, dict):
            continue
        state = str(r.get("trackedDownloadState") or "").lower()
        status = str(r.get("trackedDownloadStatus") or "").lower()
        if state not in ATTENTION_STATES or status not in ("warning", "error"):
            continue
        groups.setdefault(str(r.get("downloadId") or r.get("id")).upper(), []).append(r)
    out = []
    for did, recs in groups.items():
        messages = [m for rec in recs for block in rec.get("statusMessages") or [] for m in (block or {}).get("messages") or []]
        title, episodes = _title(app, [dict(rec, sourceTitle=rec.get("title")) for rec in recs])
        out.append({"app": app, "download_id": did, "title": title, "episodes": episodes,
                    "state": recs[0].get("trackedDownloadState"),
                    "message": (str(messages[0]) if messages else "Needs a manual import in the app")[:240]})
    return out


# ------------------------------------------------------------------ family notifications
def family_line(event: Dict[str, Any]) -> str:
    """'Dune: Part Two (2024) · Hindi + English', 'Succession S02 (10 episodes) · English'."""
    title = event["title"]
    if event.get("episodes", 0) > 1:
        title = f"{title} ({event['episodes']} episodes)"
    langs = event.get("languages") or []
    return f"{title} · {' + '.join(langs)}" if langs else title


def family_wanted(event: Dict[str, Any], include_episodes: bool) -> bool:
    if event.get("kind") != IMPORTED:
        return False  # upgrades and compact replacements are not news to the family
    return include_episodes or event.get("app") != "sonarr"


def family_tick(config: Dict[str, Any], fstate: Dict[str, Any], events: Optional[List[Dict[str, Any]]],
                now_ts: float, quiet: bool) -> List[Tuple[str, str]]:
    """Updates `fstate` in place and returns the (title, body) messages to send now.

    fstate: started (ts), seen [event ids], queue [lines held during quiet hours].
    On first sight every event already in the feed counts as seen, so nothing old is replayed.
    An import is announced once it has settled (no new record for SETTLE_SECONDS), so a season
    pack is one message with its full episode count."""
    out: List[Tuple[str, str]] = []
    if not config.get("enabled"):
        fstate.pop("started", None)
        fstate["queue"] = []
        return out
    seen: List[str] = fstate.setdefault("seen", [])
    queue: List[str] = fstate.setdefault("queue", [])
    if events is None:
        events = []
    if "started" not in fstate:
        fstate["started"] = now_ts
        seen.extend(e["id"] for e in events if e["id"] not in seen)
        del seen[:-FAMILY_SEEN_LIMIT]
        return out
    include_episodes = bool(config.get("include_episodes", True))
    fresh = [e for e in sorted(events, key=lambda e: e["at_ts"])
             if e["id"] not in seen and e["at_ts"] >= fstate["started"] - SETTLE_SECONDS
             and now_ts - e["at_ts"] >= SETTLE_SECONDS and e.get("kind") in (IMPORTED, "replaced")]
    for e in fresh:
        seen.append(e["id"])
        if not family_wanted(e, include_episodes):
            continue
        line = family_line(e)
        if quiet:
            queue.append(line)
        else:
            out.append(("Ready to watch on the TV", line))
    del seen[:-FAMILY_SEEN_LIMIT]
    if not quiet and queue:
        if len(queue) == 1:
            out.insert(0, ("Ready to watch on the TV", queue[0]))
        else:
            out.insert(0, (f"Ready to watch on the TV: {len(queue)} new", "\n".join(f"- {q}" for q in queue)))
        queue.clear()
    return out

"""
Choose a better copy (hub roadmap item 4) and the blocklist view (item 5): pure rules.

The hub runs Radarr's or Sonarr's own release search (it never grabs) and ranks every result,
including the ones the app rejects for size or an equal score, by what the owner checked by
hand on 2026-12-08:

  1. a clean picture: the estimated picture bitrate at or above the floor for its resolution,
     codec and bit depth (library_insights.VIDEO_FLOORS_MBPS, the same rule as the "Low
     picture quality" list);
  2. the second language, when the file on disk has it;
  3. at least 4 seeders;
  4. then the smallest size per hour ("best value for size").

A release that can never be a good choice is listed but cannot be chosen: no seeders, a Junk or
Compat format (the TVs can't play it), several seasons in one, or standard definition. The
chosen release goes to the Download Doctor as a request; the hub keeps the full release only in
memory and gives the browser a token for it, so release guids (which can carry indexer keys)
never leave the server.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Optional

from core.library_insights import VIDEO_FLOORS_MBPS

GB = 1e9
AUDIO_MBPS = 0.4            # one audio track's guess (AAC 5.1 to DD+ 640k); a second language adds one
MIN_SEEDERS = 4             # the profile pack's minimum seeders
SHOWN = 20                  # candidates returned, best first
NOT_THIS_TITLE = ("unknown series", "unknown movie", "wrong season", "wrong movie")
IGNORED_REJECTIONS = ("existing file on disk", "not an upgrade", "not a custom format upgrade", "blocklisted")

_HEVC = re.compile(r"(x\.?265|h[ .]?265|hevc)", re.I)
_AV1 = re.compile(r"\bav1\b", re.I)
_AVC = re.compile(r"(x\.?264|h[ .]?264|\bavc\b)", re.I)
_TEN_BIT = re.compile(r"(10.?bit|hi10)", re.I)


def request_key(kind: str, title_id: int, season: Optional[int] = None) -> str:
    """The Doctor's key: "radarr:<movie id>" or "sonarr:<series id>:<season>"."""
    return f"radarr:{int(title_id)}" if kind == "movie" else f"sonarr:{int(title_id)}:{int(season or 0)}"


def token(key: str, release: Dict[str, Any]) -> str:
    raw = f"{key}|{release.get('title')}|{release.get('indexerId')}|{release.get('size')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def covered(release: Dict[str, Any], numbers: Iterable[int]) -> set:
    """Episodes a release holds; some whole-season releases are not flagged fullSeason."""
    if release.get("fullSeason"):
        return set(numbers)
    return set(release.get("mappedEpisodeNumbers") or release.get("episodeNumbers") or [])


def codec_of(release: Dict[str, Any]) -> Dict[str, Any]:
    """Codec family and bit depth from the custom formats and the title (there is no 10-bit format)."""
    title = str(release.get("title") or "")
    names = " ".join(str(cf.get("name", "")) for cf in release.get("customFormats") or [])
    ten = bool(_TEN_BIT.search(title))
    if _AV1.search(title):
        return {"family": "hevc10" if ten else "hevc8", "label": f"AV1 {'10' if ten else '8'}-bit"}
    if _HEVC.search(title) or "HEVC" in names:
        return {"family": "hevc10" if ten else "hevc8", "label": f"HEVC {'10' if ten else '8'}-bit"}
    if _AVC.search(title):
        return {"family": "avc", "label": "x264 8-bit"}
    return {"family": "avc", "label": "codec not named"}


def has_language(release: Dict[str, Any], language: str) -> bool:
    """The pack's `Lang · {language} ...` formats, or the language named in the title."""
    if not language:
        return False
    names = [str(cf.get("name", "")) for cf in release.get("customFormats") or []]
    return any(n.startswith(f"Lang · {language} ") for n in names) or language.lower() in str(release.get("title") or "").lower()


def tier_of(resolution: int) -> str:
    return "1080p" if resolution >= 1080 else ("720p" if resolution >= 720 else "")


def judge(release: Dict[str, Any], minutes: float, language: str = "") -> Dict[str, Any]:
    """One release's facts: picture bitrate against its floor, language, seeders, size per hour,
    the app's own objections and what (if anything) rules it out."""
    resolution = int(((release.get("quality") or {}).get("quality") or {}).get("resolution") or 0)
    codec = codec_of(release)
    tier = tier_of(resolution)
    size = float(release.get("size") or 0)
    lang = has_language(release, language)
    audio = AUDIO_MBPS * (2 if lang else 1)
    mbps = max(size * 8 / (minutes * 60) / 1e6 - audio, 0.0) if minutes > 0 and size > 0 else None
    floor = VIDEO_FLOORS_MBPS[tier][codec["family"]] if tier else None
    seeders = int(release.get("seeders") or 0)
    names = [str(cf.get("name", "")) for cf in release.get("customFormats") or []]
    app_says = [str(r) for r in release.get("rejections") or []
                if not str(r).lower().startswith(IGNORED_REJECTIONS) and "blocklisted" not in str(r).lower()]
    blocked = None
    if seeders == 0 and release.get("protocol", "torrent") == "torrent":
        blocked = "no seeders"
    elif any(n.startswith(("Junk · ", "Compat · ")) for n in names) or int(release.get("customFormatScore") or 0) < 0:
        blocked = "junk, or a format the TVs can't play"
    elif any("multi-season" in r.lower() for r in app_says):
        blocked = "holds several seasons"
    elif not tier:
        blocked = "standard definition"
    return {
        "resolution": resolution, "tier": tier or "SD", "codec": codec["label"], "family": codec["family"],
        "size_gb": round(size / GB, 2), "gb_per_hour": round(size / GB / (minutes / 60), 2) if minutes > 0 else None,
        "video_mbps": round(mbps, 2) if mbps is not None else None, "floor": floor,
        "clean": bool(floor and mbps is not None and mbps >= floor), "has_language": lang, "seeders": seeders,
        "app_says": app_says[:3], "blocked": blocked, "choosable": blocked is None,
    }


def rank(releases: List[Dict[str, Any]], key: str, minutes: float, numbers: List[int], language: str = "",
         need_language: bool = False) -> Dict[str, Any]:
    """Candidates best first. For a season only releases holding every episode on disk count
    (single episodes would need many grabs; the compact job already does that). Duplicates
    (same info hash, or same title and size) keep the one with most seeders."""
    seen: Dict[str, Dict[str, Any]] = {}
    season = int(key.split(":")[2]) if key.startswith("sonarr:") else None
    for r in releases:
        if not isinstance(r, dict) or not r.get("title"):
            continue
        # Seen live (Friends S05): "Natsume's Book of Friends S02" is a full season the app could
        # not map to this series ("Unknown Series"). Only releases of this title and season count.
        if any(str(x).lower().startswith(NOT_THIS_TITLE) for x in r.get("rejections") or []):
            continue
        if season is not None and r.get("mappedSeasonNumber") not in (None, season):
            continue
        if key.startswith("sonarr:") and numbers and not (set(numbers) <= covered(r, numbers) and len(covered(r, numbers)) >= 1):
            continue
        dup = str(r.get("infoHash") or "").upper() or f"{r.get('title')}|{r.get('size')}"
        if dup not in seen or int(r.get("seeders") or 0) > int(seen[dup].get("seeders") or 0):
            seen[dup] = r
    out = []
    for r in seen.values():
        facts = judge(r, minutes, language)
        notes = []
        if facts["blocked"]:
            notes.append(f"Can't be chosen: {facts['blocked']}")
        if facts["video_mbps"] is not None and facts["floor"]:
            notes.append(f"picture about {facts['video_mbps']:.1f} Mbps; clean needs {facts['floor']}")
        if need_language and not facts["has_language"]:
            notes.append(f"no {language} audio named")
        if 0 < facts["seeders"] < MIN_SEEDERS:
            notes.append(f"only {facts['seeders']} seeders")
        notes += [f"the app says: {s}" for s in facts["app_says"]]
        out.append(dict(facts, title=r.get("title"), indexer=r.get("indexer") or "", indexer_id=r.get("indexerId"),
                        info_hash=str(r.get("infoHash") or "").upper() or None, size=float(r.get("size") or 0),
                        token=token(key, r), notes=notes))
    out.sort(key=lambda c: (not c["choosable"], not c["clean"], bool(need_language and not c["has_language"]),
                            c["seeders"] < MIN_SEEDERS, c["gb_per_hour"] if c["gb_per_hour"] is not None else 1e9))
    if out and out[0]["choosable"] and out[0]["clean"]:
        out[0]["best"] = True
    return {"total": len(out), "candidates": out[:SHOWN]}


def blocklist_row(app: str, record: Dict[str, Any], seasons: Dict[int, int]) -> Optional[Dict[str, Any]]:
    """One blocklist entry for the dashboard, with the Doctor key a Retry would use.
    ``seasons`` maps Sonarr episode id -> season number."""
    if app == "radarr":
        movie = record.get("movie") or {}
        if not record.get("movieId"):
            return None
        title, key = f"{movie.get('title') or 'Film'} ({movie.get('year') or '?'})", request_key("movie", record["movieId"])
    else:
        series = record.get("series") or {}
        season = next((seasons[e] for e in record.get("episodeIds") or [] if e in seasons), None)
        if not record.get("seriesId") or season is None:
            return None
        title, key = f"{series.get('title') or 'Series'} S{season:02d}", request_key("series", record["seriesId"], season)
    return {"app": app, "id": record.get("id"), "key": key, "title": title, "release": record.get("sourceTitle") or "",
            "message": record.get("message") or "", "date": record.get("date"), "indexer": record.get("indexer") or ""}


def request_states(requests: Dict[str, Dict[str, Any]], doctor: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """What happened to each chosen copy: waiting for the Doctor, or its last result."""
    out = {}
    for key in set(requests) | set(doctor):
        req, done = requests.get(key) or {}, doctor.get(key) or {}
        if req and float(req.get("at") or 0) > float(done.get("taken") or 0):
            out[key] = {"release": req.get("title"), "state": "waiting", "detail": "Waiting for the Download Doctor's next run (within the hour)"}
        elif done:
            result = str(done.get("result") or "")
            state = "done" if result.startswith("replaced") else ("working" if result == "downloading" else
                                                                  "failed" if result.startswith(("failed", "verify failed", "not found", "grab failed")) else "note")
            out[key] = {"release": done.get("release"), "state": state, "detail": result, "updated": done.get("updated")}
    return out

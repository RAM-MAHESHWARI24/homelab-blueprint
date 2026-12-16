"""Unlinked media audit: compares /mnt/hdd/data/media/{movies,tv} with Radarr and Sonarr."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".wmv", ".mpg", ".mpeg"}
SKIP_MEDIA_DIRS = {".recycle", "_manual_cleanup"}

_ID_TAG_RE = re.compile(r"\{(?:tmdb|tvdb|imdb)-[^}]+\}", re.IGNORECASE)
_YEAR_RE = re.compile(r"\(\s*\d{4}\s*\)")
_EDITION_RE = re.compile(r"\b(?:extended|unrated|director'?s?\s+cut|theatrical|imax|remastered|edition)\b", re.IGNORECASE)
_SAMPLE_RE = re.compile(r"(?:^|[\W_])sample(?:[\W_]|$)", re.IGNORECASE)

ALERT_MIN_EXTRA_BYTES = 50_000_000
ALERT_MIN_FOLDER_BYTES = 10_000_000


def normalize_media_title(name: str) -> str:
    """Folds year tags, TMDb/TVDb suffixes, editions, and punctuation for drift matching."""
    text = _ID_TAG_RE.sub(" ", str(name or ""))
    text = _YEAR_RE.sub(" ", text)
    text = _EDITION_RE.sub(" ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return re.sub(r"\s+", " ", text)


def _norm_rel(path_str: str) -> str:
    return str(path_str or "").replace("\\", "/").lstrip("/").lower()


def _path_basename(raw_path: str) -> str:
    cleaned = str(raw_path or "").replace("\\", "/").rstrip("/")
    return PurePosixPath(cleaned).name if cleaned else ""


def local_media_inventory(hdd_data: str) -> Optional[Dict[str, Any]]:
    """Direct-read fallback matching homelab-storage-ops `media` schema when runnable unprivileged."""
    if not hdd_data:
        return None
    media_root = Path(hdd_data) / "media"
    libs = [media_root / "movies", media_root / "tv"]
    if not any(lib.is_dir() for lib in libs):
        return None
    out: Dict[str, Any] = {
        "present": True,
        "movies": {"folders": [], "tmm_dirs": [], "loose_videos": []},
        "tv": {"folders": [], "tmm_dirs": [], "loose_videos": []},
    }
    for lib in libs:
        if not lib.is_dir():
            continue
        bucket = "movies" if lib.name.lower() == "movies" else "tv"
        target = out[bucket]
        try:
            with os.scandir(lib) as it:
                entries = list(it)
        except OSError:
            return None
        for entry in entries:
            name = entry.name
            if name in SKIP_MEDIA_DIRS:
                continue
            if name == ".deletedByTMM" and entry.is_dir(follow_symlinks=False):
                sz = files = 0
                for root, _dirs, fns in os.walk(entry.path, followlinks=False):
                    for fn in fns:
                        try:
                            sz += (Path(root) / fn).lstat().st_size
                            files += 1
                        except OSError:
                            pass
                target["tmm_dirs"].append({"rel": f"{bucket}/{name}", "bytes": sz, "files": files})
                continue
            if name.startswith("."):
                continue
            if entry.is_file(follow_symlinks=False):
                if Path(name).suffix.lower() in VIDEO_EXT:
                    try:
                        target["loose_videos"].append({"rel": name, "bytes": entry.stat(follow_symlinks=False).st_size})
                    except OSError:
                        pass
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            seen_inodes = set()
            total_bytes = file_count = 0
            videos: List[Dict[str, Any]] = []
            base = Path(entry.path)
            for root, _dirs, fns in os.walk(base, followlinks=False):
                rp = Path(root)
                for fn in fns:
                    fp = rp / fn
                    try:
                        st = fp.lstat()
                    except OSError:
                        continue
                    ino_key = (st.st_dev, st.st_ino)
                    sz = st.st_size
                    if ino_key not in seen_inodes:
                        seen_inodes.add(ino_key)
                        total_bytes += sz
                    file_count += 1
                    if fp.suffix.lower() in VIDEO_EXT:
                        videos.append({"rel": fp.relative_to(base).as_posix(), "bytes": sz})
            target["folders"].append({
                "name": name,
                "bytes": total_bytes,
                "files": file_count,
                "videos": sorted(videos, key=lambda v: v["rel"]),
            })
        target["folders"].sort(key=lambda f: (-f["bytes"], f["name"]))
    return out


def _empty_norm_index(db_items: Iterable[Dict[str, Any]], is_empty_fn: Callable[[Dict[str, Any]], bool]) -> Dict[str, List[Dict[str, Any]]]:
    idx: Dict[str, List[Dict[str, Any]]] = {}
    for item in db_items:
        if not is_empty_fn(item):
            continue
        folder_name = _path_basename(item.get("path") or "")
        for cand in (folder_name, str(item.get("title") or "")):
            norm = normalize_media_title(cand)
            if norm:
                idx.setdefault(norm, []).append(item)
    return idx


def _audit_library(
    kind: str,
    lib_inv: Dict[str, Any],
    db_items: List[Dict[str, Any]],
    tracked_rels_fn: Callable[[Dict[str, Any]], Set[str]],
    is_empty_fn: Callable[[Dict[str, Any]], bool],
) -> List[Dict[str, Any]]:
    app_label = "Radarr" if kind == "movies" else "Sonarr"
    tracked_by_folder: Dict[str, Dict[str, Any]] = {}
    for item in db_items:
        base = _path_basename(item.get("path") or "")
        if base:
            tracked_by_folder[base.lower()] = item
    empty_norm = _empty_norm_index(db_items, is_empty_fn)
    findings: List[Dict[str, Any]] = []

    for tmm in lib_inv.get("tmm_dirs") or []:
        sz = int(tmm.get("bytes") or 0)
        findings.append({
            "key": f"tmm:{kind}",
            "library": kind,
            "kind": "tmm_leftover",
            "category": "TMM Leftover",
            "title": str(tmm.get("rel") or f"{kind}/.deletedByTMM"),
            "bytes": sz,
            "video_count": 0,
            "file_count": int(tmm.get("files") or 0),
            "files": [],
            "hint": "Leftover directory from tinyMediaManager. Keep TMM off /data/media and remove this folder.",
            "alert": True,
        })

    for lv in lib_inv.get("loose_videos") or []:
        rel = str(lv.get("rel") or "")
        sz = int(lv.get("bytes") or 0)
        findings.append({
            "key": f"loose:{kind}:{rel}",
            "library": kind,
            "kind": "loose_video",
            "category": "Loose Video",
            "title": f"{kind}/{rel}",
            "bytes": sz,
            "video_count": 1,
            "file_count": 1,
            "files": [rel],
            "hint": f"Loose video outside any title folder. Move into a staging folder and run {app_label} Manual Import.",
            "alert": True,
        })

    for folder in lib_inv.get("folders") or []:
        name = str(folder.get("name") or "")
        sz = int(folder.get("bytes") or 0)
        files_cnt = int(folder.get("files") or 0)
        videos = folder.get("videos") or []
        db_item = tracked_by_folder.get(name.lower())

        if db_item is None:
            if sz == 0 and files_cnt == 0 and not videos:
                continue
            norm = normalize_media_title(name)
            drift_matches = empty_norm.get(norm) or []
            if drift_matches:
                expected = _path_basename(drift_matches[0].get("path") or "")
                entity = "movie" if kind == "movies" else "series"
                findings.append({
                    "key": f"drift:{kind}:{name}",
                    "library": kind,
                    "kind": "folder_drift",
                    "category": "Folder Rename Drift",
                    "title": name,
                    "bytes": sz,
                    "video_count": len(videos),
                    "file_count": files_cnt,
                    "expected_folder": expected,
                    "files": [str(v.get("rel") or "") for v in videos[:20]],
                    "hint": (f"{app_label} expects '{expected}' (0 files) while {len(videos)} video(s) sit here. "
                             f"Edit the {entity} path in {app_label} without moving files, then Rescan."),
                    "alert": True,
                })
            else:
                findings.append({
                    "key": f"unlinked:{kind}:{name}",
                    "library": kind,
                    "kind": "unlinked_folder",
                    "category": f"Not in {app_label}",
                    "title": name,
                    "bytes": sz,
                    "video_count": len(videos),
                    "file_count": files_cnt,
                    "files": [str(v.get("rel") or "") for v in videos[:20]],
                    "hint": (f"No matching entry in {app_label}. Add the title and link this folder if wanted, "
                             "or delete if finished."),
                    "alert": bool(videos) or sz >= ALERT_MIN_FOLDER_BYTES,
                })
            continue

        tracked_rels = tracked_rels_fn(db_item)
        extras = [v for v in videos if _norm_rel(v.get("rel") or "") not in tracked_rels]
        if not extras:
            continue
        extra_bytes = sum(int(v.get("bytes") or 0) for v in extras)
        all_samples = all(_SAMPLE_RE.search(PurePosixPath(str(v.get("rel") or "")).name) for v in extras)
        category = "Sample Clip" if all_samples else "Extra / Untracked Videos"
        findings.append({
            "key": f"extra:{kind}:{name}",
            "library": kind,
            "kind": "extra_video",
            "category": category,
            "title": name,
            "bytes": extra_bytes,
            "video_count": len(extras),
            "file_count": len(extras),
            "files": [str(v.get("rel") or "") for v in extras[:20]],
            "hint": ("Sample file left behind after import; safe to delete." if all_samples
                     else f"Unlinked featurettes/extras inside tracked folder. Remove unwanted clips or link via {app_label} Manual Import."),
            "alert": all_samples or extra_bytes >= ALERT_MIN_EXTRA_BYTES,
        })

    return findings


def analyze_unlinked(
    inventory: Optional[Dict[str, Any]],
    radarr_movies: Optional[List[Dict[str, Any]]],
    sonarr_series: Optional[List[Dict[str, Any]]],
    sonarr_episode_files: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Cross-checks disk media inventory against Radarr and Sonarr DB state."""
    if not isinstance(inventory, dict) or not inventory.get("present"):
        return {
            "available": False,
            "reason": "Media library directories not reachable",
            "items": [],
            "alert_items": [],
            "count": 0,
            "total_bytes": 0,
        }

    findings: List[Dict[str, Any]] = []
    if radarr_movies is not None:
        findings += _audit_library(
            "movies",
            inventory.get("movies") or {},
            radarr_movies,
            lambda m: {_norm_rel((m.get("movieFile") or {}).get("relativePath") or "")} if (m.get("movieFile") or {}).get("relativePath") else set(),
            lambda m: not bool(m.get("hasFile")),
        )
    if sonarr_series is not None:
        ep_map = sonarr_episode_files or {}
        findings += _audit_library(
            "tv",
            inventory.get("tv") or {},
            sonarr_series,
            lambda s: {_norm_rel(e.get("relativePath") or "") for e in (ep_map.get(s.get("id")) or []) if e.get("relativePath")},
            lambda s: int((s.get("statistics") or {}).get("episodeFileCount") or 0) == 0,
        )

    findings.sort(key=lambda r: (0 if r["kind"] == "folder_drift" else 1, -int(r.get("bytes") or 0), r.get("title") or ""))
    alert_items = [r for r in findings if r.get("alert")]
    return {
        "available": True,
        "items": findings,
        "alert_items": alert_items,
        "count": len(findings),
        "total_bytes": sum(int(r.get("bytes") or 0) for r in findings),
    }

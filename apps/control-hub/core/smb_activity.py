"""
SMB activity: who is connected to the Samba shares and what they have open.

The TVs play straight from the share in Nova Video Player, so an open video
file on the share *is* playback. This module turns `smbstatus --json`
(Samba 4.17+) into three lists:

* ``clients``      - one row per share connection (share, client IP, name);
* ``now_playing``  - one row per open video file ("Living Room TV is playing
  Dune: Part Two (2024)");
* ``open_files``   - how many regular files each client has open.

A mapped drive with nothing open (a PC that keeps the share mounted) shows up
in ``clients`` only. That is what Sleep Guard defect D5 was about: an idle
mount is not activity.

Pure parsing lives in :func:`parse_smbstatus`; the sampler calls
:func:`sample` with the command runner. Device names come from a name source
that another widget registers (the TV auto-updater knows each TV's IP), so
this module never imports a widget.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional

VIDEO_EXTENSIONS = frozenset({
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".m2ts", ".mts",
    ".webm", ".wmv", ".mpg", ".mpeg", ".vob", ".iso", ".flv",
})

_EPISODE_RE = re.compile(r"\b[Ss](\d{1,3})[ ._-]?[Ee](\d{1,3})\b")
_SEASON_DIR_RE = re.compile(r"^(season|series|staffel|saison)\s*\d+$|^s\d{1,3}$|^specials$", re.IGNORECASE)
_YEAR_RE = re.compile(r"\((?:19|20)\d{2}\)")

SMBSTATUS = "/usr/bin/smbstatus"

_name_lock = threading.Lock()
_name_source: Optional[Callable[[], Dict[str, str]]] = None


def set_name_source(fn: Optional[Callable[[], Dict[str, str]]]) -> None:
    """Registers a callable returning ``{ip: friendly name}`` (the TV fleet)."""
    global _name_source
    with _name_lock:
        _name_source = fn


def device_names() -> Dict[str, str]:
    with _name_lock:
        fn = _name_source
    if fn is None:
        return {}
    try:
        names = fn() or {}
        return {str(k): str(v) for k, v in names.items() if k and v}
    except Exception:
        return {}


def _client_ip(raw: str) -> str:
    """Samba reports ``192.0.2.10`` in remote_machine and ``ipv4:192.0.2.10:51234``
    in hostname; IPv6 clients come as ``ipv6:[fe80::1]:51234`` or bare."""
    value = str(raw or "").strip()
    if value.startswith(("ipv4:", "ipv6:")):
        value = value[5:]
        if value.startswith("["):
            return value[1:value.find("]")] if "]" in value else value[1:]
        if value.count(":") == 1:
            value = value.rsplit(":", 1)[0]
    return value


def title_from_path(path: str) -> Dict[str, str]:
    """Turns a library path into something a person would say.

    ``/data/media/movies/Dune Part Two (2024)/Dune Part Two (2024) ... .mkv``
    -> ``Dune Part Two (2024)`` (movie);
    ``/data/media/tv/Slow Horses (2022)/Season 03/... S03E02 ... .mkv``
    -> ``Slow Horses (2022) S03E02`` (episode).
    """
    p = PurePosixPath(str(path).replace("\\", "/"))
    stem = p.stem
    parents = [part for part in p.parent.parts if part not in ("/", "")]
    m = _EPISODE_RE.search(p.name)
    if m:
        show = next((d for d in reversed(parents) if not _SEASON_DIR_RE.match(d)), "")
        code = f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
        return {"kind": "episode", "title": f"{show} {code}".strip() if show else code}
    parent = parents[-1] if parents else ""
    if parent and _YEAR_RE.search(parent):
        return {"kind": "movie", "title": parent}
    return {"kind": "video", "title": stem.replace(".", " ").strip() or p.name}


def _is_video(path: str) -> bool:
    return PurePosixPath(str(path)).suffix.lower() in VIDEO_EXTENSIONS


def _pid(server_id) -> str:
    if isinstance(server_id, dict):
        return str(server_id.get("pid", ""))
    return ""


def parse_smbstatus(data: dict, names: Optional[Dict[str, str]] = None,
                    is_file: Callable[[str], bool] = os.path.isfile) -> Dict[str, list]:
    """Parses ``smbstatus --json`` output.

    ``is_file`` filters out directory handles (Explorer and Nova both keep the
    folder they are browsing open); on the server it is ``os.path.isfile``.
    When the path cannot be checked (the hub runs unprivileged and the file is
    not readable), a video extension still counts as a file.
    """
    names = names or {}
    data = data if isinstance(data, dict) else {}
    sessions = data.get("sessions") or {}
    tcons = data.get("tcons") or {}
    files = data.get("open_files") or {}

    ip_by_pid: Dict[str, str] = {}
    for sess in sessions.values() if isinstance(sessions, dict) else []:
        if not isinstance(sess, dict):
            continue
        ip = _client_ip(sess.get("remote_machine") or sess.get("hostname"))
        pid = _pid(sess.get("server_id"))
        if pid and ip:
            ip_by_pid[pid] = ip
    for tcon in tcons.values() if isinstance(tcons, dict) else []:
        if isinstance(tcon, dict):
            pid = _pid(tcon.get("server_id"))
            ip = _client_ip(tcon.get("machine"))
            if pid and ip:
                ip_by_pid.setdefault(pid, ip)

    open_count: Dict[str, int] = {}
    playing: Dict[tuple, dict] = {}
    for key, entry in files.items() if isinstance(files, dict) else []:
        if not isinstance(entry, dict):
            continue
        svc = str(entry.get("service_path") or "")
        fname = str(entry.get("filename") or "")
        full = f"{svc.rstrip('/')}/{fname}" if svc and fname else str(key)
        video = _is_video(full)
        try:
            regular = is_file(full)
        except OSError:
            regular = False
        if not regular and not video:
            continue
        opens = entry.get("opens") or {}
        seen_ips = set()
        for op in opens.values() if isinstance(opens, dict) else []:
            if not isinstance(op, dict):
                continue
            ip = ip_by_pid.get(_pid(op.get("server_id")), "")
            if ip in seen_ips:
                continue
            seen_ips.add(ip)
            open_count[ip] = open_count.get(ip, 0) + 1
            if not video:
                continue
            mask = op.get("access_mask") if isinstance(op.get("access_mask"), dict) else {}
            info = title_from_path(full)
            playing[(ip, full)] = {
                "client_ip": ip,
                "name": names.get(ip) or ip or "Unknown device",
                "is_known_device": ip in names,
                "title": info["title"],
                "kind": info["kind"],
                "file": PurePosixPath(full).name,
                "opened_at": str(op.get("opened_at") or ""),
                "writing": bool(mask.get("WRITE_DATA") or mask.get("APPEND_DATA")),
            }

    by_ip: Dict[str, dict] = {}
    for tcon in tcons.values() if isinstance(tcons, dict) else []:
        if not isinstance(tcon, dict):
            continue
        share = str(tcon.get("service") or "")
        if not share or share.upper() == "IPC$":
            continue
        ip = ip_by_pid.get(_pid(tcon.get("server_id"))) or _client_ip(tcon.get("machine"))
        at = str(tcon.get("connected_at") or "")
        row = by_ip.setdefault(ip, {"ip": ip, "name": names.get(ip) or "", "shares": [],
                                    "connected_at": at, "open_files": open_count.get(ip, 0)})
        if share not in row["shares"]:
            row["shares"].append(share)
        if at and (not row["connected_at"] or at < row["connected_at"]):
            row["connected_at"] = at
    clients: List[dict] = []
    for row in sorted(by_ip.values(), key=lambda r: r["ip"]):
        row["shares"].sort()
        row["share"] = ", ".join(row["shares"])
        row["connected_at"] = row["connected_at"] or "Connected"
        clients.append(row)

    now_playing = sorted(playing.values(), key=lambda p: (p["name"], p["title"]))
    return {"clients": clients, "now_playing": now_playing}


def parse_smbstatus_shares(text: str) -> List[dict]:
    """Fallback for Samba builds without ``--json``: ``smbstatus -S`` rows, one per
    client. Open files are unknown here (``open_files`` is None)."""
    by_ip: Dict[str, dict] = {}
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("Service", "---", "Samba", "PID")):
            continue
        parts = stripped.split()
        if len(parts) >= 3 and parts[1].isdigit() and parts[0] != "IPC$":
            row = by_ip.setdefault(parts[2], {
                "ip": parts[2], "name": "", "shares": [],
                "connected_at": " ".join(parts[3:7]) if len(parts) >= 7 else "Connected",
                "open_files": None,
            })
            if parts[0] not in row["shares"]:
                row["shares"].append(parts[0])
    clients = []
    for row in sorted(by_ip.values(), key=lambda r: r["ip"]):
        row["shares"].sort()
        row["share"] = ", ".join(row["shares"])
        clients.append(row)
    return clients


def _run(args: Iterable[str]) -> Optional[str]:
    try:
        proc = subprocess.run(
            list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=5.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


JSON_RETRY_SEC = 300.0
_json_retry_at = 0.0


def sample(run: Callable[[Iterable[str]], Optional[str]] = _run,
           now: Callable[[], float] = time.monotonic) -> Dict[str, object]:
    """One poll: JSON first, then the ``-S`` text fallback (no open files).

    When ``--json`` fails (Samba older than 4.17, a sudoers file from before
    this change, or one slow answer while the server is busy) it is retried
    every 5 minutes, not every poll: often enough that one slow call does not
    hide what is playing for long, rarely enough that a refused sudo does not
    fill the auth log.
    """
    global _json_retry_at
    names = device_names()
    if now() >= _json_retry_at:
        out = run(["sudo", "-n", SMBSTATUS, "--json"])
        try:
            data = json.loads(out) if out else None
        except ValueError:
            data = None
        if isinstance(data, dict):
            _json_retry_at = 0.0
            parsed = parse_smbstatus(data, names)
            return {"open_files_supported": True, **parsed}
        _json_retry_at = now() + JSON_RETRY_SEC
    out = run(["sudo", "-n", SMBSTATUS, "-S"]) or ""
    clients = parse_smbstatus_shares(out)
    for c in clients:
        c["name"] = names.get(c["ip"], "")
    return {"open_files_supported": False, "clients": clients, "now_playing": []}

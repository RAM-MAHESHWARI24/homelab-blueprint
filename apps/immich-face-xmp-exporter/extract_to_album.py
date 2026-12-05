#!/usr/bin/env python3
"""
Extract photos & videos from configured phone Camera folders within a date/time
window (or between anchor filenames) into a new or existing category folder, then
trigger Noodle Gallery library scan and album auto-sync.

All paths, phone folders, categories, library IDs, and timezone offset are read from
album_folder_map.json (see album_folder_map.example.json). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR / "album_folder_map.json"
DEFAULT_SYNC_SCRIPT = SCRIPT_DIR / "sync_folder_albums.py"
DEFAULT_FACE_EXPORT_SCRIPT = SCRIPT_DIR / "export_faces_to_xmp.py"
DEFAULT_ENV_PATH = SCRIPT_DIR / ".env"

_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def parse_timezone_offset(offset_str: str | None) -> timezone:
    """Parse '+05:30', '-04:00', 'UTC', or None (falls back to local host offset)."""
    if not offset_str or offset_str.strip().lower() == "local":
        local_tz = datetime.now().astimezone().tzinfo
        if isinstance(local_tz, timezone):
            return local_tz
        offset = datetime.now().astimezone().utcoffset() or timedelta(0)
        return timezone(offset)
    val = offset_str.strip().upper()
    if val in ("UTC", "Z"):
        return timezone.utc
    match = _OFFSET_RE.match(val)
    if not match:
        raise ValueError(f"Invalid timezone_offset '{offset_str}'; expected e.g. '+05:30' or 'UTC'")
    sign = 1 if match.group(1) == "+" else -1
    hours, minutes = int(match.group(2)), int(match.group(3))
    if hours > 23 or minutes > 59:
        raise ValueError(f"Out-of-range timezone_offset '{offset_str}'")
    return timezone(sign * timedelta(hours=hours, minutes=minutes), name=val)


def sql_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def load_config(config_path: Path) -> dict[str, Any]:
    return json.loads(config_path.read_text(encoding="utf-8"))


def get_api_key(env_path: Path) -> str:
    key = os.environ.get("IMMICH_API_KEY", "").strip()
    if key:
        return key
    if env_path.is_file():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("IMMICH_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"IMMICH_API_KEY not found in environment or {env_path}")


def run_psql_json(config: dict[str, Any], sql: str) -> Any:
    cmd = [
        "docker",
        "exec",
        "-i",
        config["postgres_container"],
        "psql",
        "-U",
        config["postgres_user"],
        "-d",
        config["postgres_db"],
        "-t",
        "-A",
        "-v",
        "ON_ERROR_STOP=1",
    ]
    proc = subprocess.run(
        cmd,
        input=sql,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"PostgreSQL query failed: {proc.stderr.strip()}")
    raw = proc.stdout.strip()
    return json.loads(raw) if raw else []


def trigger_library_scan(base_url: str, api_key: str, library_id: str) -> None:
    url = f"{base_url.rstrip('/')}/api/libraries/{library_id}/scan"
    req = urllib.request.Request(url, method="POST", headers={"x-api-key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Scan failed for library {library_id}: HTTP {exc.code} {detail}"
        ) from exc


def sanitize_folder_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or cleaned in (".", ".."):
        raise ValueError(f"Invalid album/folder name: {name!r}")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or cleaned.startswith("."):
        raise ValueError(
            f"Folder name must not contain path separators, '..', or a leading dot: {name!r}"
        )
    return cleaned


def resolve_category(extractor_cfg: dict[str, Any], raw_category: str) -> tuple[str, dict[str, Any]]:
    categories = extractor_cfg.get("categories") or {}
    needle = raw_category.strip().lower()
    for key, info in categories.items():
        aliases = [key.lower()] + [str(a).lower() for a in info.get("aliases", [])]
        if needle in aliases:
            return key, info
    valid = ", ".join(sorted(categories.keys())) or "(none configured)"
    raise ValueError(f"Unknown category '{raw_category}'. Valid categories: {valid}")


def resolve_destination_path(dest_dir: Path, file_name: str, phone_key: str) -> Path:
    candidate = dest_dir / file_name
    if not candidate.exists():
        return candidate
    stem = Path(file_name).stem
    suffix = Path(file_name).suffix
    candidate = dest_dir / f"{stem}_{phone_key}{suffix}"
    counter = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem}_{phone_key}_{counter}{suffix}"
        counter += 1
    return candidate


def parse_boundary(
    config: dict[str, Any],
    value: str,
    is_end: bool,
    selected_prefixes: list[str],
    tz: timezone,
) -> tuple[datetime, bool]:
    """Parse YYYY-MM-DD[ HH:MM[:SS]] in configured timezone OR resolve anchor filename."""
    val = value.strip()
    dt_formats = [
        ("%Y-%m-%d %H:%M:%S", False),
        ("%Y-%m-%d %H:%M", False),
        ("%Y-%m-%dT%H:%M:%S", False),
        ("%Y-%m-%dT%H:%M", False),
        ("%Y-%m-%d", True),
    ]
    for fmt, date_only in dt_formats:
        try:
            dt = datetime.strptime(val, fmt)
            if date_only and is_end:
                dt = dt.replace(hour=23, minute=59, second=59)
            return dt.replace(tzinfo=tz).astimezone(timezone.utc), False
        except ValueError:
            continue

    prefix_json = json.dumps(selected_prefixes, ensure_ascii=False)
    sql = f"""
    WITH prefixes AS (
      SELECT elem AS p FROM jsonb_array_elements_text({sql_literal(prefix_json)}::jsonb) AS elem
    )
    SELECT COALESCE(json_agg(row_to_json(t)), '[]'::json)
    FROM (
      SELECT a."originalFileName" AS name, a."originalPath" AS path, a."fileCreatedAt" AS created_utc
      FROM asset a
      WHERE a."deletedAt" IS NULL
        AND a.visibility = 'timeline'
        AND a."originalFileName" = {sql_literal(val)}
        AND EXISTS (SELECT 1 FROM prefixes pr WHERE starts_with(a."originalPath", pr.p))
      ORDER BY a."fileCreatedAt" ASC
    ) t;
    """
    matches = run_psql_json(config, sql)
    assert isinstance(matches, list)
    if not matches:
        raise ValueError(
            f"Could not parse '{val}' as YYYY-MM-DD[ HH:MM[:SS]] and no matching "
            f"filename was found in the selected phone camera folders."
        )
    chosen = matches[-1] if is_end else matches[0]
    ts = datetime.fromisoformat(chosen["created_utc"].replace("Z", "+00:00"))
    return ts.astimezone(timezone.utc), True


def query_matching_assets(
    config: dict[str, Any],
    phone_folders: dict[str, dict[str, str]],
    start_utc: datetime,
    end_utc: datetime,
    selected_phones: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    phone_rows = [
        {
            "key": k,
            "label": phone_folders[k]["label"],
            "prefix": phone_folders[k]["path"].rstrip("/") + "/",
        }
        for k in selected_phones
    ]
    phones_json = json.dumps(phone_rows, ensure_ascii=False)
    start_iso = start_utc.isoformat()
    end_iso = end_utc.isoformat()

    sql = f"""
    WITH phones AS (
      SELECT elem->>'key' AS phone_key,
             elem->>'label' AS phone_label,
             elem->>'prefix' AS prefix
      FROM jsonb_array_elements({sql_literal(phones_json)}::jsonb) AS elem
    ),
    base AS (
      SELECT
        a.id,
        p.phone_key,
        p.phone_label,
        a."originalFileName" AS file_name,
        a."originalPath" AS path,
        a.type,
        lower(regexp_replace(a."originalFileName", '^.*\\.', '')) AS ext,
        a."fileCreatedAt" AS created_utc,
        EXISTS (
          SELECT 1
          FROM asset_face af
          JOIN person pe ON pe."personGroupId" = af."personGroupId"
          WHERE af."assetId" = a.id
            AND af."deletedAt" IS NULL
            AND pe.name IS NOT NULL
            AND pe.name <> ''
        ) AS has_named_faces
      FROM asset a
      JOIN phones p ON starts_with(a."originalPath", p.prefix)
      WHERE a."ownerId" = {sql_literal(config['owner_id'])}::uuid
        AND a."libraryId" IS NOT NULL
        AND a."deletedAt" IS NULL
        AND a.visibility = 'timeline'
    )
    SELECT json_build_object(
      'matched', COALESCE((
        SELECT json_agg(row_to_json(m) ORDER BY m.created_utc ASC, m.file_name ASC)
        FROM base m
        WHERE m.created_utc BETWEEN {sql_literal(start_iso)}::timestamptz AND {sql_literal(end_iso)}::timestamptz
      ), '[]'::json),
      'before', COALESCE((
        SELECT json_agg(row_to_json(b))
        FROM (
          SELECT phone_label, file_name, type, created_utc
          FROM base
          WHERE created_utc < {sql_literal(start_iso)}::timestamptz
          ORDER BY created_utc DESC
          LIMIT 3
        ) b
      ), '[]'::json),
      'after', COALESCE((
        SELECT json_agg(row_to_json(af))
        FROM (
          SELECT phone_label, file_name, type, created_utc
          FROM base
          WHERE created_utc > {sql_literal(end_iso)}::timestamptz
          ORDER BY created_utc ASC
          LIMIT 3
        ) af
      ), '[]'::json)
    );
    """
    res = run_psql_json(config, sql)
    assert isinstance(res, dict)
    return res["matched"], res["before"], res["after"]


def apply_ownership(path: Path, user: str, group: str) -> None:
    if not user and not group:
        return
    try:
        shutil.chown(str(path), user=user or None, group=group or None)
    except (LookupError, PermissionError, OSError):
        pass


def fmt_tz(iso_str: str, tz: timezone) -> str:
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(tz)
    return dt.strftime("%Y-%m-%d %H:%M:%S %Z")


def wait_for_indexing(
    config: dict[str, Any], dest_prefix: str, expected_min: int, timeout_s: int = 90
) -> int:
    deadline = time.monotonic() + timeout_s
    last_count = 0
    while time.monotonic() < deadline:
        sql = f"""
        SELECT count(*)
        FROM asset
        WHERE "ownerId" = {sql_literal(config['owner_id'])}::uuid
          AND "libraryId" IS NOT NULL
          AND "deletedAt" IS NULL
          AND visibility = 'timeline'
          AND starts_with("originalPath", {sql_literal(dest_prefix)});
        """
        cnt = int(run_psql_json(config, sql))
        last_count = cnt
        if cnt >= expected_min:
            return cnt
        time.sleep(2)
    return last_count


def build_preview_summary(
    matched: list[dict[str, Any]],
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    start_utc: datetime,
    end_utc: datetime,
    tz: timezone,
    pad_min: int,
    dest_dir: Path,
    album_name: str,
    spaces_label: str,
    selected_phone_labels: list[str],
) -> dict[str, Any]:
    by_phone: dict[str, dict[str, int]] = {}
    by_ext: dict[str, int] = {}
    named_face_assets = 0
    xmp_present = 0
    for item in matched:
        pl = item["phone_label"]
        by_phone.setdefault(pl, {"IMAGE": 0, "VIDEO": 0})
        by_phone[pl][item["type"]] = by_phone[pl].get(item["type"], 0) + 1
        by_ext[item["ext"]] = by_ext.get(item["ext"], 0) + 1
        if item.get("has_named_faces"):
            named_face_assets += 1
        if Path(item["path"] + ".xmp").is_file():
            xmp_present += 1

    return {
        "window_start": start_utc.astimezone(tz).isoformat(),
        "window_end": end_utc.astimezone(tz).isoformat(),
        "pad_minutes": pad_min,
        "target_folder": str(dest_dir),
        "target_album": album_name,
        "shared_spaces": spaces_label,
        "phones": selected_phone_labels,
        "total_matched": len(matched),
        "photos_count": sum(v.get("IMAGE", 0) for v in by_phone.values()),
        "videos_count": sum(v.get("VIDEO", 0) for v in by_phone.values()),
        "formats": dict(sorted(by_ext.items())),
        "named_face_assets": named_face_assets,
        "xmp_sidecars_on_disk": xmp_present,
        "by_phone": by_phone,
        "first_item": (
            {
                "file_name": matched[0]["file_name"],
                "timestamp": fmt_tz(matched[0]["created_utc"], tz),
                "phone": matched[0]["phone_label"],
            }
            if matched
            else None
        ),
        "last_item": (
            {
                "file_name": matched[-1]["file_name"],
                "timestamp": fmt_tz(matched[-1]["created_utc"], tz),
                "phone": matched[-1]["phone_label"],
            }
            if matched
            else None
        ),
        "nearest_before": [
            {
                "file_name": b["file_name"],
                "timestamp": fmt_tz(b["created_utc"], tz),
                "type": b["type"],
                "phone": b["phone_label"],
            }
            for b in reversed(before)
        ],
        "nearest_after": [
            {
                "file_name": a["file_name"],
                "timestamp": fmt_tz(a["created_utc"], tz),
                "type": a["type"],
                "phone": a["phone_label"],
            }
            for a in after
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Move photos & videos from configured phone Camera folders into a category folder and create/sync its Noodle Gallery album."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Path to album_folder_map.json")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH, help="Path to env file with IMMICH_API_KEY")
    parser.add_argument("--sync-script", type=Path, default=DEFAULT_SYNC_SCRIPT, help="Path to sync_folder_albums.py")
    parser.add_argument("--face-export-script", type=Path, default=DEFAULT_FACE_EXPORT_SCRIPT, help="Path to export_faces_to_xmp.py")
    parser.add_argument("--lock-file", type=Path, default=None, help="Optional flock path when running sync")
    parser.add_argument("--category", help="Parent category key defined in extractor.categories (e.g. trips, events, weddings)")
    parser.add_argument("--name", help="Name of the new folder / album")
    parser.add_argument("--from", dest="start", help="Start date/time (YYYY-MM-DD[ HH:MM[:SS]]) or anchor filename")
    parser.add_argument("--to", dest="end", help="End date/time (YYYY-MM-DD[ HH:MM[:SS]]) or anchor filename")
    parser.add_argument("--phones", default=None, help="Comma-separated phone keys or 'all' (default: all)")
    parser.add_argument("--pad-minutes", type=int, default=None, help="Extra minutes on each side (default: 2 for filenames, 0 for dates)")
    parser.add_argument("--apply", action="store_true", help="Move files, scan library, and sync album (without this, dry-run preview only)")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Emit structured JSON output")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    extractor_cfg = config.get("extractor") or {}
    phone_folders = extractor_cfg.get("phone_folders") or {}
    categories = extractor_cfg.get("categories") or {}
    if not phone_folders or not categories:
        raise RuntimeError(
            f"Config {args.config} is missing 'extractor.phone_folders' or 'extractor.categories'."
        )

    interactive = False
    if not (args.category and args.name and args.start and args.end):
        if sys.stdin.isatty() and not args.json_output:
            interactive = True
            cat_choices = " / ".join(categories.keys())
            phone_choices = ",".join(phone_folders.keys())
            print("=== Extract Phone Camera Photos & Videos into New Album ===\n")
            if not args.category:
                args.category = input(f"Parent category [{cat_choices}]: ").strip()
            if not args.name:
                args.name = input("New album/folder name: ").strip()
            if not args.start:
                args.start = input("Start date/time (YYYY-MM-DD[ HH:MM]) or filename: ").strip()
            if not args.end:
                args.end = input("End date/time   (YYYY-MM-DD[ HH:MM]) or filename: ").strip()
            if not args.phones:
                args.phones = input(f"Phones to include [all / {phone_choices}] (default: all): ").strip() or "all"
        else:
            parser.error("Provide --category, --name, --from, and --to (or run interactively in a TTY).")

    _, cat_info = resolve_category(extractor_cfg, args.category)
    folder_name = sanitize_folder_name(args.name)
    dest_dir = Path(cat_info["root"]) / folder_name
    dest_prefix = str(dest_dir).rstrip("/") + "/"
    album_name = f"{cat_info.get('album_prefix', '')}{folder_name}"
    spaces_label = str(cat_info.get("spaces", ""))
    tz = parse_timezone_offset(config.get("timezone_offset"))

    phones_raw = (args.phones or "all").strip().lower()
    if phones_raw == "all":
        selected_phones = list(phone_folders.keys())
    else:
        selected_phones = [p.strip() for p in phones_raw.split(",") if p.strip()]
        invalid = [p for p in selected_phones if p not in phone_folders]
        if invalid:
            raise ValueError(f"Unknown phone(s): {invalid}. Valid: {', '.join(phone_folders)}")

    selected_prefixes = [phone_folders[k]["path"].rstrip("/") + "/" for k in selected_phones]
    start_utc, start_was_file = parse_boundary(config, args.start, False, selected_prefixes, tz)
    end_utc, end_was_file = parse_boundary(config, args.end, True, selected_prefixes, tz)

    pad_min = args.pad_minutes if args.pad_minutes is not None else (2 if (start_was_file or end_was_file) else 0)
    if pad_min > 0:
        start_utc -= timedelta(minutes=pad_min)
        end_utc += timedelta(minutes=pad_min)

    if end_utc < start_utc:
        raise ValueError("End time is earlier than start time.")

    matched, before, after = query_matching_assets(config, phone_folders, start_utc, end_utc, selected_phones)
    preview = build_preview_summary(
        matched,
        before,
        after,
        start_utc,
        end_utc,
        tz,
        pad_min,
        dest_dir,
        album_name,
        spaces_label,
        [phone_folders[k]["label"] for k in selected_phones],
    )

    if not args.json_output:
        print("\n================ EXTRACTION PREVIEW ================")
        print(f"Window       : {preview['window_start']}  -->  {preview['window_end']}")
        if pad_min:
            print(f"Padding      : +/- {pad_min} minute(s)")
        print(f"Target Folder: {preview['target_folder']}")
        print(f"Target Album : {preview['target_album']}")
        print(f"Shared Spaces: {preview['shared_spaces']}")
        print(f"Phones       : {', '.join(preview['phones'])}")
        print("----------------------------------------------------")
        if not matched:
            print("Matched files: 0 (nothing to move)")
        else:
            print(
                f"Matched total: {preview['total_matched']} file(s) "
                f"({preview['photos_count']} photo(s), {preview['videos_count']} video(s))"
            )
            print("Formats      : " + ", ".join(f".{k}: {v}" for k, v in preview["formats"].items()))
            print(
                f"Face tags    : {preview['named_face_assets']} file(s) with named faces "
                f"({preview['xmp_sidecars_on_disk']} .xmp sidecar(s) on disk)"
            )
            print("Breakdown by phone:")
            for pl, counts in sorted(preview["by_phone"].items()):
                print(f"  - {pl}: {counts.get('IMAGE', 0)} photo(s), {counts.get('VIDEO', 0)} video(s)")
            print(f"First item   : {preview['first_item']['file_name']} ({preview['first_item']['timestamp']}) [{preview['first_item']['phone']}]")
            print(f"Last item    : {preview['last_item']['file_name']} ({preview['last_item']['timestamp']}) [{preview['last_item']['phone']}]")
        if preview["nearest_before"]:
            print("\nNearest files BEFORE window (NOT moved):")
            for b in preview["nearest_before"]:
                print(f"  - {b['file_name']} ({b['timestamp']}, {b['type']}) [{b['phone']}]")
        if preview["nearest_after"]:
            print("\nNearest files AFTER window (NOT moved):")
            for af in preview["nearest_after"]:
                print(f"  - {af['file_name']} ({af['timestamp']}, {af['type']}) [{af['phone']}]")
        print("====================================================\n")

    if not matched:
        if args.json_output:
            print(json.dumps({"ok": True, "applied": False, "preview": preview}, indent=2, ensure_ascii=False))
        return 0

    if not args.apply:
        if interactive:
            ans = input(f"Proceed with moving {len(matched)} file(s) to '{dest_dir}'? [y/N]: ").strip().lower()
            if ans not in ("y", "yes"):
                print("Aborted. No files were moved.")
                return 0
        else:
            if args.json_output:
                print(json.dumps({"ok": True, "applied": False, "preview": preview}, indent=2, ensure_ascii=False))
            else:
                print("DRY-RUN ONLY: Re-run with --apply to move these files and create/sync the album.")
            return 0

    needs_xmp_export = any(
        item.get("has_named_faces") and not Path(item["path"] + ".xmp").is_file()
        for item in matched
    )
    if needs_xmp_export and args.face_export_script.is_file():
        if not args.json_output:
            print("Exporting face tags to .xmp sidecars before moving...")
        subprocess.run([sys.executable, str(args.face_export_script)], timeout=300, check=True)

    existing_dest_count = int(
        run_psql_json(
            config,
            f"""
            SELECT count(*) FROM asset
            WHERE "ownerId" = {sql_literal(config['owner_id'])}::uuid
              AND "libraryId" IS NOT NULL AND "deletedAt" IS NULL
              AND visibility = 'timeline'
              AND starts_with("originalPath", {sql_literal(dest_prefix)});
            """,
        )
    )

    owner_user = str(extractor_cfg.get("owner_user") or "")
    owner_group = str(extractor_cfg.get("owner_group") or "")

    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(dest_dir, 0o775)
    except OSError:
        pass
    apply_ownership(dest_dir, owner_user, owner_group)

    moved_media = 0
    moved_xmp = 0
    skipped_missing = 0

    for item in matched:
        src = Path(item["path"])
        if not src.is_file():
            skipped_missing += 1
            continue
        dst = resolve_destination_path(dest_dir, src.name, item["phone_key"])
        shutil.move(str(src), str(dst))
        apply_ownership(dst, owner_user, owner_group)
        moved_media += 1

        src_xmp = Path(str(src) + ".xmp")
        if src_xmp.is_file():
            dst_xmp = Path(str(dst) + ".xmp")
            shutil.move(str(src_xmp), str(dst_xmp))
            apply_ownership(dst_xmp, owner_user, owner_group)
            moved_xmp += 1

    api_key = get_api_key(args.env_file)
    for lib_id in cat_info.get("library_ids", []):
        trigger_library_scan(config["api_base_url"], api_key, lib_id)

    expected = existing_dest_count + moved_media
    indexed = wait_for_indexing(config, dest_prefix, expected, timeout_s=90)

    sync_cmd = [
        sys.executable,
        str(args.sync_script),
        "--config",
        str(args.config),
        "--env-file",
        str(args.env_file),
    ]
    if args.json_output:
        sync_cmd.append("--json")
    else:
        sync_cmd.append("--verbose")
    if args.lock_file and shutil.which("flock"):
        sync_cmd = ["flock", "-w", "120", str(args.lock_file)] + sync_cmd

    sync_proc = subprocess.run(
        sync_cmd,
        capture_output=args.json_output,
        text=True,
        timeout=300,
        check=True,
    )

    result = {
        "ok": True,
        "applied": True,
        "moved_media": moved_media,
        "moved_xmp": moved_xmp,
        "skipped_missing": skipped_missing,
        "indexed": indexed,
        "expected": expected,
        "preview": preview,
    }
    if args.json_output:
        try:
            result["sync"] = json.loads(sync_proc.stdout)
        except ValueError:
            result["sync_raw"] = sync_proc.stdout.strip()
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(
            f"Moved {moved_media} media file(s)"
            + (f" + {moved_xmp} .xmp sidecar(s)" if moved_xmp else "")
            + f" to {dest_dir} (indexed {indexed}/{expected})."
        )
        print(f"Done! Album '{album_name}' is ready in {spaces_label}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

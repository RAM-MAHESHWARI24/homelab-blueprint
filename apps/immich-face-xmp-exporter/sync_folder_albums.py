#!/usr/bin/env python3
"""
Sync external-library folders into Noodle Gallery / Immich albums automatically.

Capabilities:
1. Auto-discovery: scans configured `watch_roots` in album_folder_map.json for any new
   non-empty child folders on disk (ignoring hidden `.dirs` like `.comments` and
   configured container directories), creates an album via the REST API, links it into
   configured Shared Space(s) and nested Space Folder(s), and persists it to the map.
2. Asset sync: finds active timeline assets under every mapped folder prefix (rolling up
   nested camera/device subfolders) not yet in the target album, and adds them via
   PUT /api/albums/:id/assets so Shared Spaces, thumbnails, face-matching jobs, and
   mobile sync checkpoints update cleanly.
3. Telemetry & catalog: optionally writes a Control Hub compatible `status.json` (0644,
   atomic) and a human-readable Markdown catalog table.

Standard library only (Python 3.10+).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR / "album_folder_map.json"
DEFAULT_ENV_PATH = SCRIPT_DIR / ".env"
BATCH_SIZE = 500
HISTORY_LIMIT = 30
API_TIMEOUT_SECONDS = 60
SQL_TIMEOUT_SECONDS = 30


def load_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def get_api_key(env_path: Path) -> str:
    key = os.environ.get("IMMICH_API_KEY", "").strip()
    if key:
        return key
    env_vals = load_env_file(env_path)
    key = env_vals.get("IMMICH_API_KEY", "").strip()
    if not key:
        raise RuntimeError(f"IMMICH_API_KEY not set in environment or {env_path}")
    return key


def api_request(
    base_url: str,
    api_key: str,
    method: str,
    path: str,
    body: Any = None,
) -> Any:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-api-key": api_key,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} calling {method} {url}: {detail}") from exc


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
        timeout=SQL_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"PostgreSQL query failed: {proc.stderr.strip()}")
    raw = proc.stdout.strip()
    return json.loads(raw) if raw else []


def sql_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def normalize_prefix(path_str: str) -> str:
    return path_str.rstrip("/") + "/"


def atomic_write_text(target: Path, content: str, mode: int | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    orig_stat = target.stat() if target.exists() else None
    tmp_path = target.with_name(f".{target.name}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    if mode is not None:
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
    elif orig_stat is not None:
        try:
            os.chown(tmp_path, orig_stat.st_uid, orig_stat.st_gid)
            os.chmod(tmp_path, orig_stat.st_mode & 0o777)
        except (OSError, AttributeError):
            pass
    os.replace(tmp_path, target)


def count_timeline_assets_for_prefixes(
    config: dict[str, Any], prefixes: list[str]
) -> dict[str, int]:
    if not prefixes:
        return {}
    payload = json.dumps(prefixes, ensure_ascii=False)
    owner_id = config["owner_id"]
    sql = f"""
    WITH candidates AS (
      SELECT elem AS folder_prefix
      FROM jsonb_array_elements_text({sql_literal(payload)}::jsonb) AS elem
    )
    SELECT COALESCE(json_object_agg(c.folder_prefix, cnt), '{{}}'::json)
    FROM (
      SELECT
        c.folder_prefix,
        (SELECT count(*) FROM asset ast
         WHERE ast."ownerId" = {sql_literal(owner_id)}::uuid
           AND ast."libraryId" IS NOT NULL
           AND ast."deletedAt" IS NULL
           AND ast.visibility = 'timeline'
           AND starts_with(ast."originalPath", c.folder_prefix)) AS cnt
      FROM candidates c
    ) c;
    """
    result = run_psql_json(config, sql)
    assert isinstance(result, dict)
    return {k: int(v) for k, v in result.items()}


def scan_candidate_folders(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Find unmapped direct child directories under configured watch_roots."""
    watch_roots = config.get("watch_roots", [])
    if not watch_roots:
        return []

    mapped_prefixes = {normalize_prefix(a["folder_prefix"]) for a in config["albums"]}
    candidates: list[dict[str, Any]] = []

    for root in watch_roots:
        root_dir = Path(root["root_path"])
        if not root_dir.is_dir():
            continue
        ignored = set(root.get("ignore_subdirs", []))
        for child in sorted(root_dir.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir():
                continue
            if child.name.startswith(".") or child.name in ignored:
                continue
            prefix = normalize_prefix(str(child))
            if prefix in mapped_prefixes:
                continue
            candidates.append(
                {
                    "folder_name": child.name,
                    "folder_prefix": prefix,
                    "album_name": f"{root['name_prefix']}{child.name}",
                    "spaces": root.get("spaces", []),
                }
            )
    return candidates


def discover_new_folders(
    config: dict[str, Any],
    config_path: Path,
    api_key: str,
    dry_run: bool,
    now: str,
    quiet: bool = False,
) -> list[dict[str, Any]]:
    candidates = scan_candidate_folders(config)
    if not candidates:
        return []

    counts = count_timeline_assets_for_prefixes(
        config, [c["folder_prefix"] for c in candidates]
    )
    non_empty = [c for c in candidates if counts.get(c["folder_prefix"], 0) > 0]
    if not non_empty:
        return []

    discovered_items: list[dict[str, Any]] = []
    for item in non_empty:
        asset_cnt = counts[item["folder_prefix"]]
        space_labels = [s["label"] for s in item["spaces"]]
        if dry_run:
            if not quiet:
                print(
                    f"[{now}] DRY-RUN DISCOVER: would create album '{item['album_name']}' "
                    f"for {item['folder_prefix']} ({asset_cnt} asset(s)) -> {', '.join(space_labels)}"
                )
            discovered_items.append(
                {
                    "album_name": item["album_name"],
                    "folder_prefix": item["folder_prefix"],
                    "asset_count": asset_cnt,
                    "spaces": space_labels,
                }
            )
            continue

        created = api_request(
            config["api_base_url"],
            api_key,
            "POST",
            "/api/albums",
            {"albumName": item["album_name"]},
        )
        assert isinstance(created, dict)
        album_id = created["id"]

        for sp in item["spaces"]:
            query = ""
            if sp.get("folder_id"):
                query = "?" + urllib.parse.urlencode({"folderId": sp["folder_id"]})
            api_request(
                config["api_base_url"],
                api_key,
                "PUT",
                f"/api/shared-spaces/{sp['space_id']}/albums/{album_id}{query}",
            )

        config["albums"].append(
            {
                "album_id": album_id,
                "album_name": item["album_name"],
                "folder_prefix": item["folder_prefix"],
                "spaces": space_labels,
            }
        )
        discovered_items.append(
            {
                "album_id": album_id,
                "album_name": item["album_name"],
                "folder_prefix": item["folder_prefix"],
                "asset_count": asset_cnt,
                "spaces": space_labels,
            }
        )
        if not quiet:
            print(
                f"[{now}] DISCOVERED & CREATED '{item['album_name']}' ({album_id}) "
                f"for {item['folder_prefix']} -> {', '.join(space_labels)}"
            )

    if not dry_run and discovered_items:
        config["albums"].sort(key=lambda a: a["album_name"].lower())
        atomic_write_text(
            config_path,
            json.dumps(config, indent=2, ensure_ascii=False) + "\n",
        )

    return discovered_items


def fetch_missing_assets(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return missing timeline assets per mapped album in a single DB query."""
    payload = json.dumps(
        [
            {
                "album_id": entry["album_id"],
                "album_name": entry["album_name"],
                "folder_prefix": normalize_prefix(entry["folder_prefix"]),
            }
            for entry in config["albums"]
        ],
        ensure_ascii=False,
    )
    owner_id = config["owner_id"]
    sql = f"""
    WITH mapping AS (
      SELECT
        (elem->>'album_id')::uuid AS album_id,
        elem->>'album_name' AS album_name,
        elem->>'folder_prefix' AS folder_prefix
      FROM jsonb_array_elements({sql_literal(payload)}::jsonb) AS elem
    ),
    live_albums AS (
      SELECT
        m.album_id,
        COALESCE(a."albumName", m.album_name) AS album_name,
        m.folder_prefix,
        (a.id IS NOT NULL) AS album_exists
      FROM mapping m
      LEFT JOIN album a ON a.id = m.album_id AND a."deletedAt" IS NULL
    ),
    missing AS (
      SELECT
        la.album_id,
        la.album_name,
        la.folder_prefix,
        la.album_exists,
        array_agg(ast.id ORDER BY ast."fileCreatedAt" ASC, ast.id ASC)
          FILTER (WHERE ast.id IS NOT NULL) AS missing_ids
      FROM live_albums la
      LEFT JOIN asset ast
        ON la.album_exists
        AND ast."ownerId" = {sql_literal(owner_id)}::uuid
        AND ast."libraryId" IS NOT NULL
        AND ast."deletedAt" IS NULL
        AND ast.visibility = 'timeline'
        AND starts_with(ast."originalPath", la.folder_prefix)
        AND NOT EXISTS (
          SELECT 1
          FROM album_asset aa
          WHERE aa."albumId" = la.album_id
            AND aa."assetId" = ast.id
        )
      GROUP BY la.album_id, la.album_name, la.folder_prefix, la.album_exists
    )
    SELECT COALESCE(json_agg(row_to_json(missing) ORDER BY album_name), '[]'::json)
    FROM missing;
    """
    result = run_psql_json(config, sql)
    assert isinstance(result, list)
    return result


def fetch_catalog_stats(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return live album counts, folder counts, and full nested Shared Space paths."""
    payload = json.dumps(
        [
            {
                "album_id": entry["album_id"],
                "album_name": entry["album_name"],
                "folder_prefix": normalize_prefix(entry["folder_prefix"]),
            }
            for entry in config["albums"]
        ],
        ensure_ascii=False,
    )
    owner_id = config["owner_id"]
    sql = f"""
    WITH RECURSIVE folder_paths AS (
      SELECT id, "spaceId", name::text AS full_path
      FROM shared_space_album_folder
      WHERE "parentId" IS NULL
      UNION ALL
      SELECT f.id, f."spaceId", fp.full_path || ' > ' || f.name::text
      FROM shared_space_album_folder f
      JOIN folder_paths fp ON fp.id = f."parentId"
    ),
    mapping AS (
      SELECT
        (elem->>'album_id')::uuid AS album_id,
        elem->>'album_name' AS album_name,
        elem->>'folder_prefix' AS folder_prefix
      FROM jsonb_array_elements({sql_literal(payload)}::jsonb) AS elem
    )
    SELECT COALESCE(json_agg(row_to_json(t) ORDER BY t.album_name), '[]'::json)
    FROM (
      SELECT
        m.album_id,
        COALESCE(a."albumName", m.album_name) AS album_name,
        m.folder_prefix,
        (a.id IS NOT NULL) AS album_exists,
        (SELECT count(*) FROM album_asset aa WHERE aa."albumId" = m.album_id) AS in_album,
        (SELECT count(*) FROM asset ast
         WHERE ast."ownerId" = {sql_literal(owner_id)}::uuid
           AND ast."libraryId" IS NOT NULL
           AND ast."deletedAt" IS NULL
           AND ast.visibility = 'timeline'
           AND starts_with(ast."originalPath", m.folder_prefix)) AS in_folder_db,
        (SELECT COALESCE(json_agg(s.name || COALESCE(' > ' || fp.full_path, '') ORDER BY s.name), '[]'::json)
         FROM shared_space_album ssa
         JOIN shared_space s ON s.id = ssa."spaceId"
         LEFT JOIN folder_paths fp ON fp.id = ssa."folderId"
         WHERE ssa."albumId" = m.album_id) AS spaces
      FROM mapping m
      LEFT JOIN album a ON a.id = m.album_id AND a."deletedAt" IS NULL
    ) t;
    """
    result = run_psql_json(config, sql)
    assert isinstance(result, list)
    return result


def add_assets_via_api(
    base_url: str, api_key: str, album_id: str, asset_ids: list[str]
) -> tuple[int, int, list[str]]:
    added = 0
    duplicates = 0
    errors: list[str] = []

    for idx in range(0, len(asset_ids), BATCH_SIZE):
        batch = asset_ids[idx : idx + BATCH_SIZE]
        resp_data = api_request(
            base_url, api_key, "PUT", f"/api/albums/{album_id}/assets", {"ids": batch}
        )
        assert isinstance(resp_data, list)
        for item in resp_data:
            if item.get("success"):
                added += 1
            elif item.get("error") == "duplicate":
                duplicates += 1
            else:
                errors.append(f"{item.get('id')}:{item.get('error')}")

    return added, duplicates, errors


def write_catalog_markdown(
    config: dict[str, Any], rows: list[dict[str, Any]], out_path: Path
) -> None:
    watch_roots = config.get("watch_roots", [])
    lines = [
        "# Noodle Gallery Album-to-Folder Mapping",
        "",
        f"> Auto-generated catalog ({len(rows)} albums, {len(watch_roots)} auto-discovery roots).",
        "",
        "## Auto-Discovery Category Roots",
        "",
        "| Parent Folder on Disk | New Album Prefix | Auto-Linked Shared Spaces |",
        "| :--- | :--- | :--- |",
    ]
    for root in watch_roots:
        spaces = ", ".join(s["label"] for s in root.get("spaces", []))
        lines.append(f"| `{root['root_path']}` | `{root['name_prefix']}<Folder>` | {spaces} |")

    lines.extend(
        [
            "",
            "## Mapped Albums",
            "",
            "| # | Album Name | Source Folder | Shared Spaces | Assets |",
            "| ---: | :--- | :--- | :--- | ---: |",
        ]
    )
    for idx, row in enumerate(rows, start=1):
        spaces = ", ".join(row["spaces"]) if row["spaces"] else "None"
        album_name = row["album_name"].replace("|", "\\|")
        prefix_md = row["folder_prefix"].replace("|", "\\|")
        lines.append(
            f"| {idx} | {album_name} | `{prefix_md}` | {spaces} | {row['in_album']} |"
        )
    lines.append("")
    atomic_write_text(out_path, "\n".join(lines))


def update_status_file(status_path: Path, run_summary: dict[str, Any]) -> None:
    """Atomically write Control Hub compatible status.json (0644) with run history."""
    existing: dict[str, Any] = {}
    if status_path.is_file():
        try:
            loaded = json.loads(status_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}

    history = existing.get("history", [])
    if not isinstance(history, list):
        history = []

    if (
        run_summary["albums_created"] > 0
        or run_summary["assets_added"] > 0
        or run_summary["errors"] > 0
        or not history
    ):
        history.insert(
            0,
            {
                "timestamp": run_summary["last_run"],
                "status": run_summary["status"],
                "albums_created": run_summary["albums_created"],
                "assets_added": run_summary["assets_added"],
                "albums_touched": run_summary["albums_touched"],
                "errors": run_summary["errors"],
            },
        )
        history = history[:HISTORY_LIMIT]

    payload = {
        **run_summary,
        "history": history,
    }
    atomic_write_text(
        status_path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n", mode=0o644
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Auto-discover new folders and sync external-library assets into Noodle Gallery albums."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to album_folder_map.json",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_PATH,
        help="Path to env file containing IMMICH_API_KEY",
    )
    parser.add_argument(
        "--catalog-path",
        type=Path,
        default=None,
        help="Optional Markdown catalog path to refresh when new albums/assets are synced",
    )
    parser.add_argument(
        "--status-file",
        type=Path,
        default=None,
        help="Optional status.json path for dashboard telemetry (written atomically, 0644)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report new folders and missing assets without modifying anything",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Print the album-to-folder mapping table with current counts and exit",
    )
    parser.add_argument(
        "--write-catalog",
        type=Path,
        help="Write a Markdown catalog table of all mapped albums to the given path and exit",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit machine-readable JSON summary to stdout",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Log even when zero new folders or assets are found",
    )
    args = parser.parse_args(argv)

    config = json.loads(args.config.read_text(encoding="utf-8"))
    catalog_path = args.catalog_path or (
        Path(config["catalog_path"]) if config.get("catalog_path") else None
    )
    status_path = args.status_file or (
        Path(config["status_file"]) if config.get("status_file") else None
    )

    if args.list or args.write_catalog:
        rows = fetch_catalog_stats(config)
        if args.write_catalog:
            write_catalog_markdown(config, rows, args.write_catalog)
            if not args.json_output:
                print(f"Wrote catalog ({len(rows)} albums) to {args.write_catalog}")
        if args.json_output:
            print(json.dumps({"albums": rows, "watch_roots": config.get("watch_roots", [])}, indent=2))
            return 0
        if args.list:
            for idx, row in enumerate(rows, start=1):
                spaces = ", ".join(row["spaces"]) if row["spaces"] else "None"
                print(
                    f"{idx:2d}. {row['album_name']}  <--  {row['folder_prefix']}  "
                    f"[album={row['in_album']}, folder={row['in_folder_db']}]  ({spaces})"
                )
        return 0

    now_utc = datetime.now(timezone.utc)
    now_str = now_utc.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    api_key = "" if args.dry_run else get_api_key(args.env_file)

    discovered = discover_new_folders(
        config, args.config, api_key, args.dry_run, now_str, quiet=args.json_output
    )

    rows = fetch_missing_assets(config)
    pending = [r for r in rows if r.get("missing_ids")]
    missing_albums = [r for r in rows if not r.get("album_exists")]

    if not args.json_output:
        for r in missing_albums:
            print(
                f"[{now_str}] WARN: mapped album missing in DB: {r['album_name']} ({r['album_id']})",
                file=sys.stderr,
            )

    synced_albums: list[dict[str, Any]] = []
    total_added = 0
    total_errors = 0

    for row in pending:
        ids = row["missing_ids"]
        album_name = row["album_name"]
        album_id = row["album_id"]
        if args.dry_run:
            if not args.json_output:
                print(
                    f"[{now_str}] DRY-RUN: would add {len(ids)} asset(s) to '{album_name}' "
                    f"from {row['folder_prefix']}"
                )
            total_added += len(ids)
            synced_albums.append({"album_id": album_id, "album_name": album_name, "added": len(ids)})
            continue

        added, duplicates, errors = add_assets_via_api(
            config["api_base_url"], api_key, album_id, ids
        )
        total_added += added
        total_errors += len(errors)
        synced_albums.append(
            {
                "album_id": album_id,
                "album_name": album_name,
                "added": added,
                "duplicates": duplicates,
                "errors": len(errors),
            }
        )
        if not args.json_output:
            msg = (
                f"[{now_str}] SYNCED '{album_name}': +{added} added"
                + (f", {duplicates} already present" if duplicates else "")
                + (f", {len(errors)} errors ({errors[:3]})" if errors else "")
            )
            print(msg)

    if not args.dry_run and catalog_path and (discovered or total_added > 0):
        catalog_rows = fetch_catalog_stats(config)
        write_catalog_markdown(config, catalog_rows, catalog_path)

    summary = {
        "status": "error" if total_errors else "ok",
        "dry_run": args.dry_run,
        "last_run": now_utc.isoformat(),
        "albums_mapped": len(config["albums"]),
        "watch_roots_count": len(config.get("watch_roots", [])),
        "albums_created": len(discovered),
        "albums_touched": len(synced_albums),
        "assets_added": total_added,
        "errors": total_errors,
        "missing_albums": [r["album_name"] for r in missing_albums],
        "discovered": discovered,
        "synced": synced_albums,
    }

    if not args.dry_run and status_path:
        update_status_file(status_path, summary)

    if args.json_output:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    elif not pending and not discovered:
        if args.verbose or args.dry_run:
            print(
                f"[{now_str}] Up to date: 0 new folders, 0 new assets across {len(rows)} mapped albums."
            )
    else:
        action = "DRY-RUN total" if args.dry_run else "Total synced"
        print(
            f"[{now_str}] {action}: {len(discovered)} new album(s), "
            f"{total_added} asset(s) across {len(pending)} album(s)."
        )

    return 1 if total_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

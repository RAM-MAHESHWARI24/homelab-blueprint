#!/usr/bin/env python3
"""
Unit tests for sync_folder_albums.py and extract_to_album.py (stdlib only).
Covers auto-discovery, batch API syncing, status.json history, timezone parsing,
path-traversal rejection, cross-phone filename collisions, and dry-run/apply flows.
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import extract_to_album  # noqa: E402
import sync_folder_albums  # noqa: E402


class TestSyncFolderAlbums(unittest.TestCase):
    def test_scan_candidate_folders_skips_mapped_ignored_and_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trips = root / "Trips"
            events = root / "Events"
            (trips / "Existing Trip").mkdir(parents=True)
            (trips / "Brand New Trip").mkdir(parents=True)
            (trips / ".comments").mkdir(parents=True)
            (events / "Weddings").mkdir(parents=True)
            (events / "Birthday 2025").mkdir(parents=True)

            cfg = {
                "albums": [
                    {
                        "album_id": "alb-1",
                        "album_name": "Trips / Existing Trip",
                        "folder_prefix": str(trips / "Existing Trip") + "/",
                        "spaces": [],
                    }
                ],
                "watch_roots": [
                    {
                        "root_path": str(trips) + "/",
                        "name_prefix": "Trips / ",
                        "ignore_subdirs": [],
                        "spaces": [{"space_id": "sp-1", "folder_id": "fld-1", "label": "Family > Trips"}],
                    },
                    {
                        "root_path": str(events) + "/",
                        "name_prefix": "Events / ",
                        "ignore_subdirs": ["Weddings"],
                        "spaces": [{"space_id": "sp-1", "folder_id": "fld-2", "label": "Family > Events"}],
                    },
                ],
            }

            candidates = sync_folder_albums.scan_candidate_folders(cfg)
            names = [c["album_name"] for c in candidates]
            self.assertEqual(names, ["Trips / Brand New Trip", "Events / Birthday 2025"])

    def test_discover_new_folders_creates_links_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trips = root / "Trips"
            new_trip = trips / "Alps 2025"
            empty_trip = trips / "Empty Folder"
            new_trip.mkdir(parents=True)
            empty_trip.mkdir(parents=True)

            cfg_path = root / "album_folder_map.json"
            cfg = {
                "owner_id": "00000000-0000-0000-0000-000000000001",
                "api_base_url": "http://127.0.0.1:2283",
                "postgres_container": "immich_postgres",
                "postgres_user": "postgres",
                "postgres_db": "immich",
                "albums": [],
                "watch_roots": [
                    {
                        "root_path": str(trips) + "/",
                        "name_prefix": "Trips / ",
                        "ignore_subdirs": [],
                        "spaces": [
                            {"space_id": "sp-fam", "folder_id": "fld-trips", "label": "Family > Trips"},
                            {"space_id": "sp-all", "folder_id": "fld-all-trips", "label": "All > Trips"},
                        ],
                    }
                ],
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            api_calls: list[tuple[str, str, object]] = []

            def fake_api(_base: str, _key: str, method: str, path: str, body: object = None) -> object:
                api_calls.append((method, path, body))
                if method == "POST" and path == "/api/albums":
                    return {"id": "new-album-uuid"}
                return None

            counts = {
                str(new_trip) + "/": 14,
                str(empty_trip) + "/": 0,
            }

            with mock.patch.object(sync_folder_albums, "count_timeline_assets_for_prefixes", return_value=counts), \
                 mock.patch.object(sync_folder_albums, "api_request", side_effect=fake_api):
                created = sync_folder_albums.discover_new_folders(
                    cfg, cfg_path, "secret-key", dry_run=False, now="2026-01-01 00:00:00 UTC", quiet=True
                )

            self.assertEqual(len(created), 1)
            self.assertEqual(created[0]["album_id"], "new-album-uuid")
            self.assertEqual(created[0]["album_name"], "Trips / Alps 2025")
            self.assertEqual(
                [c[:2] for c in api_calls],
                [
                    ("POST", "/api/albums"),
                    ("PUT", "/api/shared-spaces/sp-fam/albums/new-album-uuid?folderId=fld-trips"),
                    ("PUT", "/api/shared-spaces/sp-all/albums/new-album-uuid?folderId=fld-all-trips"),
                ],
            )
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["albums"]), 1)
            self.assertEqual(saved["albums"][0]["album_id"], "new-album-uuid")

    def test_add_assets_via_api_chunks_batches(self) -> None:
        asset_ids = [f"id-{i}" for i in range(620)]
        batch_sizes: list[int] = []

        def fake_api(_base: str, _key: str, _method: str, _path: str, body: dict) -> list[dict]:
            ids = body["ids"]
            batch_sizes.append(len(ids))
            out = []
            for idx, aid in enumerate(ids):
                if idx == 0:
                    out.append({"id": aid, "success": False, "error": "duplicate"})
                else:
                    out.append({"id": aid, "success": True})
            return out

        with mock.patch.object(sync_folder_albums, "api_request", side_effect=fake_api):
            added, dupes, errors = sync_folder_albums.add_assets_via_api(
                "http://127.0.0.1:2283", "key", "alb-1", asset_ids
            )

        self.assertEqual(batch_sizes, [500, 120])
        self.assertEqual(added, 618)
        self.assertEqual(dupes, 2)
        self.assertEqual(errors, [])

    def test_update_status_file_tracks_history_and_caps_at_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            status_path = Path(tmp) / "status.json"
            for i in range(35):
                sync_folder_albums.update_status_file(
                    status_path,
                    {
                        "status": "ok",
                        "last_run": f"2026-01-01T00:{i:02d}:00+00:00",
                        "albums_mapped": 10,
                        "watch_roots_count": 3,
                        "albums_created": 0,
                        "albums_touched": 1,
                        "assets_added": 2,
                        "errors": 0,
                    },
                )
            data = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(len(data["history"]), sync_folder_albums.HISTORY_LIMIT)
            self.assertEqual(data["history"][0]["timestamp"], "2026-01-01T00:34:00+00:00")

    def test_write_catalog_markdown_escapes_pipes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "CATALOG.md"
            cfg = {
                "watch_roots": [
                    {
                        "root_path": "/mnt/photos/Trips/",
                        "name_prefix": "Trips / ",
                        "spaces": [{"label": "Family > Trips"}],
                    }
                ]
            }
            rows = [
                {
                    "album_name": "Trips / A | B",
                    "folder_prefix": "/mnt/photos/Trips/A | B/",
                    "spaces": ["Family > Trips"],
                    "in_album": 42,
                }
            ]
            sync_folder_albums.write_catalog_markdown(cfg, rows, out)
            text = out.read_text(encoding="utf-8")
            self.assertIn("Trips / A \\| B", text)
            self.assertIn("42", text)


class TestExtractToAlbum(unittest.TestCase):
    def test_parse_timezone_offset(self) -> None:
        ist = extract_to_album.parse_timezone_offset("+05:30")
        self.assertEqual(ist.utcoffset(None).total_seconds(), 5.5 * 3600)
        utc = extract_to_album.parse_timezone_offset("UTC")
        self.assertEqual(utc, timezone.utc)
        with self.assertRaises(ValueError):
            extract_to_album.parse_timezone_offset("INVALID")

    def test_sanitize_folder_name_blocks_traversal(self) -> None:
        self.assertEqual(extract_to_album.sanitize_folder_name("  Summer 2025  "), "Summer 2025")
        for bad in ("", ".", "..", "../escape", "a/b", "a\\b", ".hidden"):
            with self.assertRaises(ValueError):
                extract_to_album.sanitize_folder_name(bad)

    def test_resolve_category_aliases(self) -> None:
        cfg = {
            "categories": {
                "trips": {"aliases": ["trip"], "root": "/tmp/Trips"},
                "weddings": {"aliases": ["wedding"], "root": "/tmp/Weddings"},
            }
        }
        key, info = extract_to_album.resolve_category(cfg, "TRIP")
        self.assertEqual(key, "trips")
        self.assertEqual(info["root"], "/tmp/Trips")
        with self.assertRaises(ValueError):
            extract_to_album.resolve_category(cfg, "unknown")

    def test_resolve_destination_path_handles_cross_phone_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            (dest / "IMG_0001.jpg").write_bytes(b"first")
            p1 = extract_to_album.resolve_destination_path(dest, "IMG_0001.jpg", "bob")
            self.assertEqual(p1.name, "IMG_0001_bob.jpg")
            p1.write_bytes(b"second")
            p2 = extract_to_album.resolve_destination_path(dest, "IMG_0001.jpg", "bob")
            self.assertEqual(p2.name, "IMG_0001_bob_2.jpg")

    def test_parse_boundary_date_and_filename(self) -> None:
        ist = extract_to_album.parse_timezone_offset("+05:30")
        start_utc, is_file = extract_to_album.parse_boundary({}, "2025-02-13", False, [], ist)
        self.assertFalse(is_file)
        self.assertEqual(start_utc, datetime(2025, 2, 12, 18, 30, 0, tzinfo=timezone.utc))

        end_utc, is_file = extract_to_album.parse_boundary({}, "2025-02-14", True, [], ist)
        self.assertFalse(is_file)
        self.assertEqual(end_utc, datetime(2025, 2, 14, 18, 29, 59, tzinfo=timezone.utc))

        fake_row = [{"name": "20250213_114002.jpg", "path": "/a/20250213_114002.jpg", "created_utc": "2025-02-13T06:10:03+00:00"}]
        with mock.patch.object(extract_to_album, "run_psql_json", return_value=fake_row):
            ts, was_file = extract_to_album.parse_boundary({}, "20250213_114002.jpg", False, ["/a/"], ist)
        self.assertTrue(was_file)
        self.assertEqual(ts, datetime(2025, 2, 13, 6, 10, 3, tzinfo=timezone.utc))

    def test_apply_moves_media_and_xmp_and_handles_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            alice_cam = root / "Phones" / "Alice" / "Camera"
            bob_cam = root / "Phones" / "Bob" / "Camera"
            trips_root = root / "Trips"
            alice_cam.mkdir(parents=True)
            bob_cam.mkdir(parents=True)
            trips_root.mkdir(parents=True)

            # Create same-named photo on two phones + XMP sidecars
            (alice_cam / "IMG_100.jpg").write_bytes(b"alice-photo")
            (alice_cam / "IMG_100.jpg.xmp").write_text("<xmp>alice</xmp>", encoding="utf-8")
            (bob_cam / "IMG_100.jpg").write_bytes(b"bob-photo")
            (bob_cam / "IMG_100.jpg.xmp").write_text("<xmp>bob</xmp>", encoding="utf-8")

            cfg_path = root / "album_folder_map.json"
            env_path = root / ".env"
            env_path.write_text("IMMICH_API_KEY=test-key\n", encoding="utf-8")
            cfg = {
                "owner_id": "00000000-0000-0000-0000-000000000001",
                "api_base_url": "http://127.0.0.1:2283",
                "postgres_container": "immich_postgres",
                "postgres_user": "postgres",
                "postgres_db": "immich",
                "timezone_offset": "+05:30",
                "albums": [],
                "watch_roots": [],
                "extractor": {
                    "phone_folders": {
                        "alice": {"label": "Alice", "path": str(alice_cam) + "/"},
                        "bob": {"label": "Bob", "path": str(bob_cam) + "/"},
                    },
                    "categories": {
                        "trips": {
                            "aliases": ["trip"],
                            "root": str(trips_root),
                            "library_ids": ["lib-1"],
                            "album_prefix": "Trips / ",
                            "spaces": "Family > Trips",
                        }
                    },
                },
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            matched = [
                {
                    "id": "a1",
                    "phone_key": "alice",
                    "phone_label": "Alice",
                    "file_name": "IMG_100.jpg",
                    "path": str(alice_cam / "IMG_100.jpg"),
                    "type": "IMAGE",
                    "ext": "jpg",
                    "created_utc": "2025-02-13T06:10:03+00:00",
                    "has_named_faces": True,
                },
                {
                    "id": "b1",
                    "phone_key": "bob",
                    "phone_label": "Bob",
                    "file_name": "IMG_100.jpg",
                    "path": str(bob_cam / "IMG_100.jpg"),
                    "type": "IMAGE",
                    "ext": "jpg",
                    "created_utc": "2025-02-13T06:15:00+00:00",
                    "has_named_faces": True,
                },
            ]

            fake_sync = mock.Mock(returncode=0, stdout=json.dumps({"status": "ok", "albums_created": 1, "assets_added": 2}))

            buf = io.StringIO()
            with mock.patch.object(extract_to_album, "query_matching_assets", return_value=(matched, [], [])), \
                 mock.patch.object(extract_to_album, "run_psql_json", return_value=0), \
                 mock.patch.object(extract_to_album, "trigger_library_scan") as scan_mock, \
                 mock.patch.object(extract_to_album, "wait_for_indexing", return_value=2), \
                 mock.patch.object(extract_to_album.subprocess, "run", return_value=fake_sync), \
                 redirect_stdout(buf):
                rc = extract_to_album.main([
                    "--config", str(cfg_path),
                    "--env-file", str(env_path),
                    "--category", "trips",
                    "--name", "Weekend Trip",
                    "--from", "2025-02-13",
                    "--to", "2025-02-14",
                    "--apply",
                    "--json",
                ])

            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertTrue(out["applied"])
            self.assertEqual(out["moved_media"], 2)
            self.assertEqual(out["moved_xmp"], 2)
            scan_mock.assert_called_once_with("http://127.0.0.1:2283", "test-key", "lib-1")

            dest = trips_root / "Weekend Trip"
            self.assertEqual((dest / "IMG_100.jpg").read_bytes(), b"alice-photo")
            self.assertEqual((dest / "IMG_100.jpg.xmp").read_text(encoding="utf-8"), "<xmp>alice</xmp>")
            self.assertEqual((dest / "IMG_100_bob.jpg").read_bytes(), b"bob-photo")
            self.assertEqual((dest / "IMG_100_bob.jpg.xmp").read_text(encoding="utf-8"), "<xmp>bob</xmp>")


if __name__ == "__main__":
    unittest.main()

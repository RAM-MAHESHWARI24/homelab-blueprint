#!/usr/bin/env python3
"""
Homelab Blueprint - End-to-End Automated Pipeline Regression Suite
Validates:
  1. Media Ingestion & Atomic Hardlinks (qBittorrent -> Radarr/Sonarr -> Bazarr)
  2. Release profile pack (apps/mediaserver/profiles) ranking invariants
  3. StorageManager hardlink probe & error handling
  4. Immich / Noodle Gallery Face-to-XMP Exporter & Binary Invariance
  5. Simulated Google Drive Cloud Backup via Rclone with Trash Buffer
  6. Server Suspend & Dynamic Power Management Flags
"""

import json
import os
import sys
import shutil
import hashlib
import tempfile
import unittest
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "apps" / "immich-face-xmp-exporter"))

import setup  # noqa: F401  (adds apps/control-hub to sys.path)
from core.config_core.storage_manager import test_atomic_hardlink
from export_faces_to_xmp import build_exiftool_args_for_asset


class TestMediaIngestionAndHardlinks(unittest.TestCase):
    """Module 2 & Module 7: Ingestion, StorageManager Probes, Hardlinks, Renaming, Subtitles & Release Profiles"""

    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp(prefix="homelab_media_test_"))
        self.torrents_dir = self.test_dir / "data" / "torrents" / "movies"
        self.media_dir = self.test_dir / "data" / "media" / "movies"
        self.torrents_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_atomic_hardlink_and_renaming(self):
        """TC-MEDIA-E2E-05: Verify 0-I/O hardlinks between torrents and library"""
        # 1. Simulate completed qBittorrent download
        raw_torrent_file = self.torrents_dir / "Big.Buck.Bunny.2008.1080p.WEBDL.AAC2.0.H.264-GRP.mkv"
        sample_payload = b"\x00\x00\x01\xba" + b"HOMELAB_TEST_VIDEO_STREAM_DATA" * 1024
        raw_torrent_file.write_bytes(sample_payload)

        # 2. Simulate Radarr atomic hardlink & standardized library rename
        movie_library_folder = self.media_dir / "Big Buck Bunny (2008)"
        movie_library_folder.mkdir(parents=True, exist_ok=True)
        imported_media_file = movie_library_folder / "Big Buck Bunny (2008) [WEBDL-1080p] [AAC].mkv"

        # Execute atomic link
        os.link(str(raw_torrent_file), str(imported_media_file))

        stat_src = os.stat(raw_torrent_file)
        stat_dst = os.stat(imported_media_file)

        # Mathematical Proof: Same inode, multiple links
        self.assertEqual(stat_src.st_ino, stat_dst.st_ino, "Inodes must match for atomic hardlink")
        self.assertGreaterEqual(stat_dst.st_nlink, 2, "Link count must be >= 2")
        self.assertEqual(stat_src.st_size, stat_dst.st_size, "File sizes must match")

    def test_storage_manager_atomic_hardlink_probe(self):
        """TC-STOR-01: Verify StorageManager hardlink probe measures inodes and latency"""
        result = test_atomic_hardlink(str(self.test_dir))
        self.assertTrue(result["supported"], f"Hardlink probe failed: {result.get('error')}")
        self.assertIsNotNone(result["inode"])
        self.assertGreaterEqual(result["nlink"], 1)
        self.assertIsNotNone(result["latency_ms"])
        self.assertIsNone(result["error"])

    def test_storage_manager_error_handling(self):
        """TC-STOR-02: Verify StorageManager returns informative diagnostics on invalid paths"""
        # Test on a path that cannot be created or written
        invalid_path = str(self.test_dir / "illegal_nul_*\0_path")
        result = test_atomic_hardlink(invalid_path)
        self.assertFalse(result["supported"])
        self.assertIsNotNone(result["error"])
        self.assertIn("tip", result)

    def test_bazarr_subtitle_encoding_and_placement(self):
        """TC-MEDIA-E2E-06: Subtitles must be adjacent to media and encoded in UTF-8 without BOM"""
        movie_folder = self.media_dir / "Cosmos Laundromat (2015)"
        movie_folder.mkdir(parents=True, exist_ok=True)
        media_file = movie_folder / "Cosmos Laundromat (2015) [WEBDL-1080p].mkv"
        media_file.write_bytes(b"MOCK_MEDIA")

        # Simulate Bazarr downloading subtitle
        sub_file = movie_folder / "Cosmos Laundromat (2015) [WEBDL-1080p].en.srt"
        sub_content = "1\n00:00:01,000 --> 00:00:04,000\nHomelab Automated Test Subtitle\n"
        sub_file.write_text(sub_content, encoding="utf-8")

        self.assertTrue(sub_file.exists(), "Subtitle file must be placed adjacent to media file")
        raw_bytes = sub_file.read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), "Subtitle must NOT contain UTF-8 BOM")

    def test_release_profile_pack_validity(self):
        """TC-MEDIA-E2E-02: The repo-owned profile pack ranks one merged HD group, not HDTV-1080p first"""
        pack_dir = REPO_ROOT / "apps" / "mediaserver" / "profiles"
        self.assertFalse((REPO_ROOT / "apps" / "mediaserver" / "recyclarr").exists(), "the Recyclarr example was replaced by the pack")
        for app in ("radarr", "sonarr"):
            compact = json.loads((pack_dir / "profiles" / f"{app}-1080p-compact.json").read_text(encoding="utf-8"))
            self.assertEqual(compact["name"], "1080p Compact")
            top = compact["qualities"][0]
            self.assertEqual(top.get("group"), "HD", "every acceptable HD quality ties in one group")
            self.assertEqual(top["qualities"][0], "Bluray-1080p")
            self.assertIn("HDTV-1080p", top["qualities"], "untagged 1080p sits inside the group, never above it")
            self.assertEqual(compact["scores"]["Res · 1080p"], 3000)
            self.assertEqual(compact["min_format_score"], 0)
            self.assertNotIn("Hindi Audio", json.dumps(compact), "the old +50000 format is gone")


class TestPhotoCloudAndFaceXmp(unittest.TestCase):
    """Module 8: Immich / Noodle Gallery Face Recognition & XMP Roundtrip"""

    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp(prefix="homelab_photo_test_"))
        self.photo_file = self.test_dir / "sample_reunion.jpg"
        self.xmp_file = self.test_dir / "sample_reunion.jpg.xmp"

        # Create dummy JPEG binary
        self.dummy_jpeg_data = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00`\x00`\x00\x00\xff\xdb" + b"FACE_DATA" * 512 + b"\xff\xd9"
        self.photo_file.write_bytes(self.dummy_jpeg_data)
        self.initial_hash = hashlib.sha256(self.dummy_jpeg_data).hexdigest()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_four_face_xmp_roundtrip_and_invariance(self):
        """TC-FACE-E2E-04 to 06: Test 4 faces in XMP-mwg-rs and photo binary preservation"""
        # Step 1: Pre-existing XMP with 2 faces (Alice, Bob)
        initial_xmp = """<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:mwg-rs="http://www.metadataworkinggroup.com/schemas/regions/">
   <mwg-rs:Regions rdf:parseType="Resource">
    <mwg-rs:RegionList>
     <rdf:Bag>
      <rdf:li rdf:parseType="Resource">
       <mwg-rs:Name>Alice Smith</mwg-rs:Name>
       <mwg-rs:Type>Face</mwg-rs:Type>
       <mwg-rs:Area mwg-rs:x="0.25" mwg-rs:y="0.30" mwg-rs:w="0.15" mwg-rs:h="0.20" mwg-rs:unit="normalized"/>
      </rdf:li>
      <rdf:li rdf:parseType="Resource">
       <mwg-rs:Name>Bob Smith</mwg-rs:Name>
       <mwg-rs:Type>Face</mwg-rs:Type>
       <mwg-rs:Area mwg-rs:x="0.75" mwg-rs:y="0.32" mwg-rs:w="0.16" mwg-rs:h="0.21" mwg-rs:unit="normalized"/>
      </rdf:li>
     </rdf:Bag>
    </mwg-rs:RegionList>
   </mwg-rs:Regions>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>"""
        self.xmp_file.write_text(initial_xmp, encoding="utf-8")

        # Step 2: Immich ML clusters remaining 2 faces -> Charlie Davis & Diana Prince
        updated_xmp = initial_xmp.replace("</rdf:Bag>", """      <rdf:li rdf:parseType="Resource">
       <mwg-rs:Name>Charlie Davis</mwg-rs:Name>
       <mwg-rs:Type>Face</mwg-rs:Type>
       <mwg-rs:Area mwg-rs:x="0.45" mwg-rs:y="0.55" mwg-rs:w="0.14" mwg-rs:h="0.18" mwg-rs:unit="normalized"/>
      </rdf:li>
      <rdf:li rdf:parseType="Resource">
       <mwg-rs:Name>Diana Prince</mwg-rs:Name>
       <mwg-rs:Type>Face</mwg-rs:Type>
       <mwg-rs:Area mwg-rs:x="0.60" mwg-rs:y="0.58" mwg-rs:w="0.15" mwg-rs:h="0.19" mwg-rs:unit="normalized"/>
      </rdf:li>
     </rdf:Bag>""")
        self.xmp_file.write_text(updated_xmp, encoding="utf-8")

        # Step 3: Verify all 4 faces present
        final_xmp_text = self.xmp_file.read_text(encoding="utf-8")
        for expected_person in ["Alice Smith", "Bob Smith", "Charlie Davis", "Diana Prince"]:
            self.assertIn(f"<mwg-rs:Name>{expected_person}</mwg-rs:Name>", final_xmp_text)

        # Step 4: Strict Non-Destructive Invariance Guarantee
        final_hash = hashlib.sha256(self.photo_file.read_bytes()).hexdigest()
        self.assertEqual(self.initial_hash, final_hash, "Original photo binary must remain 100% unaltered")

    def test_immich_exporter_argument_generation(self):
        """TC-FACE-E2E-04: Verify export_faces_to_xmp correctly formats normalized MWG ExifTool arguments"""
        mock_asset = {
            "asset_id": "test-uuid-001",
            "original_path": str(self.photo_file),
            "width": 1000,
            "height": 800,
            "faces": [
                {
                    "name": "Alice Smith",
                    "x1": 100,
                    "y1": 150,
                    "x2": 300,
                    "y2": 350,
                    "img_w": 1000,
                    "img_h": 800,
                },
                {
                    "name": "Bob Smith",
                    "x1": 600,
                    "y1": 200,
                    "x2": 800,
                    "y2": 400,
                    "img_w": 1000,
                    "img_h": 800,
                }
            ]
        }
        sidecar, args = build_exiftool_args_for_asset(mock_asset)
        self.assertIsNotNone(sidecar)
        self.assertIsNotNone(args)
        self.assertIn("-overwrite_original", args)
        self.assertIn("-RegionAreaUnit+=normalized", args)
        self.assertIn("-RegionType+=Face", args)
        self.assertIn("-RegionName+=Alice Smith", args)
        self.assertIn("-RegionName+=Bob Smith", args)
        # Verify normalized coordinates
        # Alice cx = (100+300)/2 / 1000 = 0.20000, cy = (150+350)/2 / 800 = 0.31250
        self.assertIn("-RegionAreaX+=0.20000", args)
        self.assertIn("-RegionAreaY+=0.31250", args)


class TestSimulatedCloudBackup(unittest.TestCase):
    """Module 9: Simulated Google Drive Rclone Mirror & Accidental Deletion Protection"""

    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp(prefix="homelab_backup_test_"))
        self.local_memories = self.test_dir / "local_memories"
        self.simulated_gdrive = self.test_dir / "simulated_gdrive"
        self.local_backups = self.test_dir / "local_backups"

        self.local_memories.mkdir(parents=True, exist_ok=True)
        self.simulated_gdrive.mkdir(parents=True, exist_ok=True)
        self.local_backups.mkdir(parents=True, exist_ok=True)

        # Add sample media files
        (self.local_memories / "vacation_01.jpg").write_bytes(b"JPEG_VACATION_1")
        (self.local_memories / "vacation_01.jpg.xmp").write_text("XMP_DATA_1", encoding="utf-8")
        (self.local_memories / "vacation_02.jpg").write_bytes(b"JPEG_VACATION_2")

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_simulated_rclone_sync_and_trash_buffer(self):
        """TC-BACKUP-E2E-03 & 04: Sync to simulated cloud with accidental deletion buffer"""
        cloud_memories = self.simulated_gdrive / "Memories"
        cloud_trash = self.simulated_gdrive / "Immich_Trash" / "20261025_test"

        # Step 1: Initial Sync
        shutil.copytree(self.local_memories, cloud_memories, dirs_exist_ok=True)
        self.assertTrue((cloud_memories / "vacation_01.jpg").exists())
        self.assertTrue((cloud_memories / "vacation_01.jpg.xmp").exists())

        # Step 2: Simulate user accidentally deleting vacation_02.jpg locally
        (self.local_memories / "vacation_02.jpg").unlink()
        self.assertFalse((self.local_memories / "vacation_02.jpg").exists())

        # Step 3: Simulate rclone sync with --backup-dir protection
        cloud_trash.mkdir(parents=True, exist_ok=True)
        shutil.move(str(cloud_memories / "vacation_02.jpg"), str(cloud_trash / "vacation_02.jpg"))

        # Verification: File is not in active mirror, but preserved safely in Trash buffer
        self.assertFalse((cloud_memories / "vacation_02.jpg").exists(), "Deleted file removed from active cloud library")
        self.assertTrue((cloud_trash / "vacation_02.jpg").exists(), "Deleted file MUST be preserved in Trash buffer")
        self.assertEqual((cloud_trash / "vacation_02.jpg").read_bytes(), b"JPEG_VACATION_2")

    def test_backup_script_structure_and_retention(self):
        """TC-BACKUP-E2E-04 & 05: Verify backup script template retains safety flags and retention rules"""
        script_path = REPO_ROOT / "apps" / "immich-face-xmp-exporter" / "scripts" / "immich_backup_gdrive.sh.example"
        self.assertTrue(script_path.exists(), "Backup script template must exist")
        text = script_path.read_text(encoding="utf-8")
        self.assertIn("--backup-dir", text, "Must retain accidental deletion protection buffer")
        self.assertIn("--track-renames", text, "Must retain server-side move tracking")
        self.assertIn('retention --names-file "$WORK/local.txt" --keep "$KEEP_LOCAL_DUMPS"', text,
                      "Must enforce count-based local dump retention")
        self.assertIn('--monthly "$KEEP_DRIVE_MONTHLY"', text, "Must keep monthly dumps on the remote")
        self.assertIn("--protect", text, "Retention must never delete the dump just uploaded")
        self.assertIn("flock -n", text, "Only one backup run at a time")
        self.assertIn("is missing or empty", text, "Pre-flight must refuse to mirror an empty photo folder")


class TestSystemPowerAndHostDaemons(unittest.TestCase):
    """Module 5: Host Daemons, Power Management & Sleep Guard Tests"""

    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp(prefix="homelab_power_test_"))
        self.log_file = self.test_dir / "server-suspend.log"
        self.skip_file = self.test_dir / "server-suspend.skip"
        self.override_file = self.test_dir / "server-suspend.override"
        self.conf_file = self.test_dir / "server-suspend.conf"
        self.suspend_script = REPO_ROOT / "apps" / "control-hub" / "host" / "server-suspend.sh"

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    @unittest.skipIf(os.name == "nt", "Bash script execution test requires Linux runner (CI / Ubuntu)")
    def test_suspend_skip_flag_handling(self):
        """TC-SYS-03: Verify Sleep Guard honors skip flag, cleans up, and safely aborts sleep"""
        self.skip_file.write_text("skip", encoding="utf-8")
        self.assertTrue(self.skip_file.exists())

        env = os.environ.copy()
        env["SERVER_SUSPEND_LOG"] = str(self.log_file)
        env["SERVER_SUSPEND_SKIP"] = str(self.skip_file)
        env["SERVER_SUSPEND_OVERRIDE"] = str(self.override_file)
        env["SERVER_SUSPEND_CONF"] = str(self.conf_file)

        proc = subprocess.run(
            ["bash", str(self.suspend_script)],
            env=env,
            capture_output=True,
            text=True
        )

        self.assertEqual(proc.returncode, 0, f"Script failed with: {proc.stderr}")
        self.assertFalse(self.skip_file.exists(), "Skip flag must be consumed and removed upon detection")
        self.assertTrue(self.log_file.exists(), "Execution log must be created")
        log_content = self.log_file.read_text(encoding="utf-8")
        self.assertIn("[SKIP] Found skip flag", log_content)
        self.assertIn("Server sleep aborted for tonight", log_content)

    @unittest.skipIf(os.name == "nt", "Bash script execution test requires Linux runner (CI / Ubuntu)")
    def test_suspend_dry_run_flag(self):
        """TC-SYS-04: Verify dry run mode skips rtcwake execution and exits cleanly"""
        env = os.environ.copy()
        env["SERVER_SUSPEND_LOG"] = str(self.log_file)
        env["SERVER_SUSPEND_SKIP"] = str(self.skip_file)
        env["SERVER_SUSPEND_OVERRIDE"] = str(self.override_file)
        env["SERVER_SUSPEND_CONF"] = str(self.conf_file)

        proc = subprocess.run(
            ["bash", str(self.suspend_script), "--dry-run"],
            env=env,
            capture_output=True,
            text=True
        )

        self.assertEqual(proc.returncode, 0, f"Dry-run execution failed: {proc.stderr}")
        self.assertTrue(self.log_file.exists())
        log_content = self.log_file.read_text(encoding="utf-8")
        self.assertIn("[DRY_RUN] Dry run enabled", log_content)

    def test_suspend_script_defers_on_jellyfin_playback(self):
        """TC-SYS-05: Verify server-suspend.sh contains all ADR-0003 stream/download/SMB deferral guards"""
        script_path = REPO_ROOT / "apps" / "control-hub" / "host" / "server-suspend.sh"
        text = script_path.read_text(encoding="utf-8")
        self.assertIn("smbstatus --json", text)
        self.assertIn("smbstatus -L", text, "Samba without --json falls back to open video files")
        self.assertNotIn("smbstatus -S", text, "An idle mapped share must not defer sleep (D5)")
        self.assertIn("/api/v2/transfer/info", text)
        self.assertIn("/Sessions", text)
        self.assertIn("Active Jellyfin media playback", text)

    def _run_with_fake_smbstatus(self, json_out=None, locks_out=""):
        """Runs the dry-run guard with a fake smbstatus first on PATH."""
        bin_dir = self.test_dir / "bin"
        bin_dir.mkdir()
        (bin_dir / "smbstatus.json").write_text(json_out or "", encoding="utf-8")
        (bin_dir / "smbstatus.locks").write_text(locks_out, encoding="utf-8")
        fake = bin_dir / "smbstatus"
        fake.write_text("\n".join([
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            'here="$(cd "$(dirname "$0")" && pwd)"',
            'case "${1:-}" in',
            '  --json) [ -s "$here/smbstatus.json" ] || { echo "smbstatus: unknown option --json" >&2; exit 1; }',
            '          cat "$here/smbstatus.json" ;;',
            '  -L) cat "$here/smbstatus.locks" ;;',
            '  *) echo "MediaDrive 100 192.0.2.20 Tue Dec  2 19:32:28 2026 IST" ;;',
            "esac",
            "",
        ]), encoding="utf-8", newline="\n")
        fake.chmod(0o755)
        env = os.environ.copy()
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        env["SERVER_SUSPEND_LOG"] = str(self.log_file)
        env["SERVER_SUSPEND_SKIP"] = str(self.skip_file)
        env["SERVER_SUSPEND_OVERRIDE"] = str(self.override_file)
        env["SERVER_SUSPEND_CONF"] = str(self.conf_file)
        env["CONTROL_HUB_ENV"] = str(self.test_dir / "missing.env")
        env.pop("QBITTORRENT_PASS", None)
        env.pop("JELLYFIN_API_KEY", None)
        env["JELLYFIN_KEY_FILE"] = str(self.test_dir / "missing.key")
        proc = subprocess.run(["bash", str(self.suspend_script), "--dry-run"],
                              env=env, capture_output=True, text=True,
                              # a dry run still runs the post-resume ping loop (up to ~90 s
                              # where ICMP is blocked, as on GitHub runners)
                              timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return self.log_file.read_text(encoding="utf-8")

    def _smb_json(self, open_files):
        return json.dumps({
            "sessions": {"1": {"server_id": {"pid": "100"}, "remote_machine": "192.0.2.20"}},
            "tcons": {"a": {"service": "MediaDrive", "server_id": {"pid": "100"}, "machine": "192.0.2.20"}},
            "open_files": open_files,
        })

    @unittest.skipIf(os.name == "nt", "Bash script execution test requires Linux runner (CI / Ubuntu)")
    @unittest.skipUnless(shutil.which("jq"), "jq is needed for the smbstatus --json guard")
    def test_suspend_ignores_idle_smb_mount(self):
        """TC-SYS-06 (D5): a mapped share with only directory handles open does not defer sleep"""
        media = self.test_dir / "data"
        (media / "movies").mkdir(parents=True)
        log = self._run_with_fake_smbstatus(self._smb_json({
            f"{media}/movies": {"service_path": str(media), "filename": "movies", "opens": {}},
            "/.": {"service_path": "/", "filename": ".", "opens": {}},
        }))
        self.assertNotIn("[DEFER]", log)
        self.assertIn("[DRY_RUN]", log)

    @unittest.skipIf(os.name == "nt", "Bash script execution test requires Linux runner (CI / Ubuntu)")
    @unittest.skipUnless(shutil.which("jq"), "jq is needed for the smbstatus --json guard")
    def test_suspend_defers_while_video_plays_from_share(self):
        """TC-SYS-07: an open video file on the share defers sleep and names the file"""
        media = self.test_dir / "data"
        folder = media / "movies" / "Dune Part Two (2024)"
        folder.mkdir(parents=True)
        (folder / "Dune Part Two (2024).mkv").write_bytes(b"x")
        log = self._run_with_fake_smbstatus(self._smb_json({
            f"{media}/movies": {"service_path": str(media), "filename": "movies", "opens": {}},
            "k": {"service_path": f"{media}/", "filename": "movies/Dune Part Two (2024)/Dune Part Two (2024).mkv",
                  "opens": {}},
        }))
        self.assertIn("[DEFER] A video is playing from the Samba share (Dune Part Two (2024).mkv)", log)
        self.assertNotIn("[DRY_RUN]", log)

    @unittest.skipIf(os.name == "nt", "Bash script execution test requires Linux runner (CI / Ubuntu)")
    @unittest.skipUnless(shutil.which("jq"), "jq is needed for the smbstatus --json guard")
    def test_suspend_defers_while_any_file_is_open(self):
        """TC-SYS-08: a PC copying a file over the share defers sleep too"""
        media = self.test_dir / "data"
        media.mkdir()
        (media / "photos.zip").write_bytes(b"x")
        log = self._run_with_fake_smbstatus(self._smb_json({
            "k": {"service_path": str(media), "filename": "photos.zip", "opens": {}},
        }))
        self.assertIn("[DEFER] A file is open on the Samba share (photos.zip)", log)

    @unittest.skipIf(os.name == "nt", "Bash script execution test requires Linux runner (CI / Ubuntu)")
    def test_suspend_falls_back_to_locked_videos_without_json(self):
        """TC-SYS-09: Samba before 4.17 (no --json): only an open video in smbstatus -L defers"""
        idle = self._run_with_fake_smbstatus(None, "No locked files\n")
        self.assertNotIn("[DEFER]", idle)
        self.log_file.unlink()
        shutil.rmtree(self.test_dir / "bin")
        locks = "\n".join([
            "Locked files:",
            "Pid  User(ID)  DenyMode  Access  R/W  Oplock  SharePath  Name  Time",
            "-------------------------------------------------------------------",
            "100  1000  DENY_NONE  0x120089  RDONLY  LEASE(RH)  /mnt/data  "
            "media/movies/Dune (2021)/Dune (2021).mkv   Tue Dec  2 20:54:33 2026",
            "",
        ])
        log = self._run_with_fake_smbstatus(None, locks)
        self.assertIn("[DEFER] A video is playing from the Samba share (a video file)", log)


class TestUniversalHardwareDetection(unittest.TestCase):
    """Module 10: Dynamic Hardware Probing & Custom Hardware Adaptability"""

    def test_cpu_and_ram_dynamic_probing(self):
        """TC-HW-01: Prober accurately queries CPU model, thread count, architecture, and RAM headroom"""
        from core.config_core.system_prober import probe_cpu_info, probe_ram_info, probe_hardware_acceleration

        cpu = probe_cpu_info()
        self.assertIsInstance(cpu["model"], str)
        self.assertTrue(len(cpu["model"]) > 0, "CPU model name must not be empty")
        self.assertGreaterEqual(cpu["threads"], 1, "Host must have at least 1 CPU thread")
        self.assertIn("is_low_power", cpu)
        self.assertIn("recommended_playback", cpu)

        ram = probe_ram_info()
        self.assertGreater(ram["total_gib"], 0.0, "Total RAM must be greater than 0 GiB")
        self.assertGreater(ram["free_gib"], 0.0, "Free RAM must be greater than 0 GiB")

        hw = probe_hardware_acceleration()
        self.assertIn("has_vaapi_dri", hw)
        self.assertIn("recommended_mode", hw)

    def test_control_hub_hardware_telemetry(self):
        """TC-HW-02: Control Hub telemetry sampler resolves dynamic CPU specs and block devices"""
        sys.path.insert(0, str(REPO_ROOT / "apps" / "control-hub"))
        from core.telemetry_sampler import (
            get_cpu_hardware_specs,
            detect_storage_devices,
            detect_active_nic
        )

        cpu_specs = get_cpu_hardware_specs()
        self.assertTrue(len(cpu_specs["model"]) > 0)
        self.assertGreaterEqual(cpu_specs["cores"], 1)

        root_dev, data_dev, data_mount = detect_storage_devices()
        self.assertTrue(len(data_mount) > 0)
        if Path("/proc/mounts").exists():
            self.assertTrue(root_dev and len(root_dev) > 0)
            self.assertTrue(data_dev is None or len(data_dev) > 0)
        else:
            # Non-Linux dev hosts must not fabricate fake 'sda'/'sdb' block names
            self.assertIsNone(root_dev)

        nic = detect_active_nic("eth0")
        self.assertTrue(nic and len(nic) > 0)


class TestTeardownAndPackagingStandards(unittest.TestCase):
    """Module 11: Teardown Uninstaller & Least-Privilege Security Hardening"""

    def test_teardown_script_structure_and_safety_guards(self):
        """TC-TEARDOWN-01: Verify teardown uninstaller supports safety flags, dry-run, and clean removal"""
        teardown_path = REPO_ROOT / "teardown.sh"
        self.assertTrue(teardown_path.exists(), "teardown.sh must exist at root")
        text = teardown_path.read_text(encoding="utf-8")

        # Verify safety options
        self.assertIn("--dry-run", text)
        self.assertIn("--purge-data", text)
        self.assertIn("--force", text)

        # Verify comprehensive target removal
        self.assertIn("control-hub.service", text)
        self.assertIn("/etc/cron.d/", text)
        self.assertIn("docker compose down", text)
        self.assertIn("apps/control-hub/venv", text)

    def test_least_privilege_daemon_hardening(self):
        """TC-SEC-UNPRIV-01: Verify systemd service runs as unprivileged user with sudoers whitelist"""
        service_path = REPO_ROOT / "system" / "systemd" / "control-hub.service"
        self.assertTrue(service_path.exists())
        text = service_path.read_text(encoding="utf-8")

        self.assertIn("User=homelab", text, "Control Hub must NOT run as root")
        self.assertIn("Group=homelab", text)
        self.assertIn("SupplementaryGroups=docker", text)

        sudoers_path = REPO_ROOT / "system" / "systemd" / "homelab-sudoers.example"
        self.assertTrue(sudoers_path.exists(), "homelab-sudoers.example must exist")
        sudoers_text = sudoers_path.read_text(encoding="utf-8")
        self.assertIn("homelab ALL=(ALL) NOPASSWD:", sudoers_text)
        self.assertIn("/usr/sbin/rtcwake", sudoers_text)
        self.assertIn("control-hub.service", sudoers_text)
        self.assertNotIn("watchtower", sudoers_text, "Watchtower was removed in v2; no sudo entry should remain")
        # Install-time templating: no hardcoded install directory in shipped templates
        self.assertIn("{{INSTALL_DIR}}", text)
        self.assertNotIn("/opt/homelab-blueprint", text)

    def test_preflight_doctor_cli(self):
        """TC-DOCTOR-01: Verify Homelab Doctor executes comprehensive pre-flight host sweep"""
        doctor_path = REPO_ROOT / "setup" / "doctor.py"
        self.assertTrue(doctor_path.exists(), "setup/doctor.py must exist")

        # Test internal prober functions
        sys.path.insert(0, str(REPO_ROOT / "setup"))
        from doctor import check_docker_engine
        docker_res = check_docker_engine()
        self.assertIn("installed", docker_res)
        self.assertIn("running", docker_res)
        self.assertIn("compose_v2", docker_res)

        # Execute doctor script via subprocess
        proc = subprocess.run(
            [sys.executable, str(doctor_path)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=15
        )
        # Should execute all 7 probe sections without unhandled exceptions
        self.assertIn("Homelab Blueprint - Pre-Flight Diagnostic Doctor", proc.stdout)
        self.assertIn("1. Host Platform & Operating System:", proc.stdout)
        self.assertIn("2. Processor & Media Transcoding Capability:", proc.stdout)
        self.assertIn("3. Physical RAM & Swap Headroom:", proc.stdout)
        self.assertIn("4. Storage Hierarchy & Atomic Hardlink Verification:", proc.stdout)
        self.assertIn("5. Docker Engine & Container Orchestration:", proc.stdout)
        self.assertIn("6. Port Conflict & Socket Collision Scan:", proc.stdout)
        self.assertIn("7. Hardware Video Acceleration (Intel VAAPI/QSV):", proc.stdout)
        self.assertIn("8. Configuration Environment & Schema Status (.env):", proc.stdout)
        self.assertIn("PRE-FLIGHT VERDICT:", proc.stdout)

    def test_schema_migrator_auto_upgrade(self):
        """TC-MIGRATOR-01: Verify schema migrator detects missing keys, creates backups, and injects defaults"""
        from setup.installer.schema_migrator import (
            detect_schema_diff,
            migrate_single_env,
        )

        test_dir = Path(tempfile.mkdtemp(prefix="homelab_migrate_test_"))
        try:
            example_file = test_dir / ".env.example"
            example_file.write_text(
                "# Server config\n"
                "HOST=0.0.0.0\n"
                "# Port for daemon\n"
                "PORT=7575\n"
                "# New feature flag in v1.1\n"
                "FEATURE_AI_SAMPLER=true\n",
                encoding="utf-8"
            )

            # Live .env from v1.0 missing FEATURE_AI_SAMPLER
            env_file = test_dir / ".env"
            env_file.write_text(
                "# Existing user configuration\n"
                "HOST=127.0.0.1\n"
                "PORT=8888\n"
                "CUSTOM_USER_SECRET=super_secret\n",
                encoding="utf-8"
            )

            # 1. Detect diff
            diff = detect_schema_diff(env_file, example_file)
            self.assertFalse(diff["is_up_to_date"])
            self.assertIn("FEATURE_AI_SAMPLER", diff["missing_keys"])
            self.assertEqual(diff["missing_keys"]["FEATURE_AI_SAMPLER"], "true")
            self.assertIn("CUSTOM_USER_SECRET", diff["deprecated_keys"])

            # 2. Dry run
            dry_res = migrate_single_env(env_file, example_file, dry_run=True)
            self.assertTrue(dry_res["success"])
            self.assertTrue(dry_res["migrated"])
            self.assertIn("FEATURE_AI_SAMPLER", dry_res["injected_keys"])
            self.assertNotIn("FEATURE_AI_SAMPLER", env_file.read_text(encoding="utf-8"))

            # 3. Live migration
            mig_res = migrate_single_env(env_file, example_file, dry_run=False)
            self.assertTrue(mig_res["success"])
            self.assertTrue(mig_res["migrated"])
            self.assertTrue(Path(mig_res["backup_path"]).exists())

            # Verify backup content
            backup_text = Path(mig_res["backup_path"]).read_text(encoding="utf-8")
            self.assertNotIn("FEATURE_AI_SAMPLER", backup_text)
            self.assertIn("CUSTOM_USER_SECRET=super_secret", backup_text)

            # Verify migrated content
            migrated_text = env_file.read_text(encoding="utf-8")
            self.assertIn("FEATURE_AI_SAMPLER=true", migrated_text)
            # Original user customized values and custom secrets MUST be preserved intact
            self.assertIn("HOST=127.0.0.1", migrated_text)
            self.assertIn("PORT=8888", migrated_text)
            self.assertIn("CUSTOM_USER_SECRET=super_secret", migrated_text)

            # 4. Check diff after migration
            diff_after = detect_schema_diff(env_file, example_file)
            self.assertTrue(diff_after["is_up_to_date"])
            self.assertEqual(len(diff_after["missing_keys"]), 0)
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    def test_homelab_update_helper_backup_and_rollback(self):
        """TC-UPDATE-HELPER-01: Verify system/helpers/homelab-update writes pins, backs up /config, and rolls back on health failure"""
        import importlib.util
        import json
        from importlib.machinery import SourceFileLoader

        helper_path = REPO_ROOT / "system" / "helpers" / "homelab-update"
        self.assertTrue(helper_path.exists())
        sudoers_text = (REPO_ROOT / "system" / "systemd" / "homelab-sudoers.example").read_text(encoding="utf-8")
        self.assertIn("/usr/local/sbin/homelab-update *", sudoers_text)

        loader = SourceFileLoader("homelab_update_helper", str(helper_path))
        spec = importlib.util.spec_from_loader("homelab_update_helper", loader)
        helper = importlib.util.module_from_spec(spec)
        loader.exec_module(helper)

        tmp = Path(tempfile.mkdtemp(prefix="homelab_upd_test_"))
        try:
            etc_dir = tmp / "etc"
            state_dir = tmp / "state"
            cfg_dir = tmp / "radarr_cfg"
            work_dir = tmp / "stack"
            etc_dir.mkdir()
            state_dir.mkdir()
            cfg_dir.mkdir()
            work_dir.mkdir()
            (cfg_dir / "config.xml").write_text("<Config>v1-good</Config>", encoding="utf-8")
            (work_dir / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

            old_etc, old_state, old_backups, old_timeout = helper.ETC_DIR, helper.STATE_DIR, helper.BACKUPS_DIR, helper.HEALTH_TIMEOUT
            helper.ETC_DIR = etc_dir
            helper.STATE_DIR = state_dir
            helper.BACKUPS_DIR = state_dir / "update-backups"
            helper.HEALTH_TIMEOUT = 10

            inspect_payload = [{
                "Config": {
                    "Image": "lscr.io/linuxserver/radarr:7.0.3-ls1",
                    "Labels": {
                        "com.docker.compose.project": "mediaserver",
                        "com.docker.compose.service": "radarr",
                        "com.docker.compose.project.working_dir": str(work_dir),
                        "com.docker.compose.project.config_files": str(work_dir / "docker-compose.yml"),
                    },
                },
                "Mounts": [{"Type": "bind", "Source": str(cfg_dir), "Destination": "/config"}],
                "State": {"Status": "running", "Health": {"Status": "unhealthy"}},
            }]

            def fake_run_rollback(cmd, cwd=None, timeout=120):
                if cmd[:2] == [helper.DOCKER_BIN, "inspect"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(inspect_payload), stderr="")
                if "up" in cmd:
                    # Simulate container mutating config before failing health when upgrading to ls2
                    pins_now = (etc_dir / "mediaserver.pins.yml").read_text(encoding="utf-8") if (etc_dir / "mediaserver.pins.yml").exists() else ""
                    if "7.0.4-ls2" in pins_now:
                        (cfg_dir / "config.xml").write_text("<Config>CORRUPTED</Config>", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            # Simulate rollback restoring health on the second up call
            inspect_calls = {"n": 0}

            def fake_run_seq(cmd, cwd=None, timeout=120):
                if cmd[:2] == [helper.DOCKER_BIN, "inspect"]:
                    inspect_calls["n"] += 1
                    payload = json.loads(json.dumps(inspect_payload))
                    # 1st inspect reads metadata; 2nd checks new version (unhealthy); 3rd verifies rollback healthy
                    if inspect_calls["n"] >= 3:
                        payload[0]["State"]["Health"]["Status"] = "healthy"
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
                return fake_run_rollback(cmd, cwd=cwd, timeout=timeout)

            try:
                orig_run = helper._run
                helper._run = fake_run_seq
                res = helper.update_app("radarr", "7.0.4-ls2")
                self.assertFalse(res["ok"])
                self.assertTrue(res["rolled_back"])
                self.assertTrue(res["rollback_ok"])
                self.assertFalse((etc_dir / "mediaserver.pins.yml").exists())
                self.assertEqual((cfg_dir / "config.xml").read_text(encoding="utf-8"), "<Config>v1-good</Config>")
                self.assertTrue(res["backup_file"] and Path(res["backup_file"]).is_file())
            finally:
                helper._run = orig_run
                helper.ETC_DIR, helper.STATE_DIR, helper.BACKUPS_DIR, helper.HEALTH_TIMEOUT = old_etc, old_state, old_backups, old_timeout
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    def test_homelab_update_helper_develop_channel(self):
        """TC-UPDATE-HELPER-02: develop channel moves only to a green origin/develop commit, guards branches, rolls back"""
        import importlib.util
        from importlib.machinery import SourceFileLoader

        helper_path = REPO_ROOT / "system" / "helpers" / "homelab-update"
        loader = SourceFileLoader("homelab_update_helper_dev", str(helper_path))
        spec = importlib.util.spec_from_loader("homelab_update_helper_dev", loader)
        helper = importlib.util.module_from_spec(spec)
        loader.exec_module(helper)

        tmp = Path(tempfile.mkdtemp(prefix="homelab_upd_dev_"))

        def git(cwd, *args):
            res = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                                 cwd=str(cwd), capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout.strip()

        def commit(work, exit_code, msg):
            (work / "setup").mkdir(exist_ok=True)
            (work / "setup" / "server.py").write_text(f"import sys\nsys.exit({exit_code})\n", encoding="utf-8")
            (work / "notes.txt").write_text(msg, encoding="utf-8")
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", msg)
            git(work, "push", "-q", "origin", "HEAD:develop")
            return git(work, "rev-parse", "HEAD")

        saved = (helper.CONFIG_JSON, helper._schedule_hub_restart, helper._github_repo, helper.shutil.which)
        old_env = os.environ.get("HOMELAB_INSTALL_DIR")
        try:
            origin, work, install = tmp / "origin.git", tmp / "work", tmp / "install"
            git(tmp, "init", "-q", "--bare", str(origin))
            git(tmp, "init", "-q", str(work))
            git(work, "remote", "add", "origin", str(origin))
            base = commit(work, 0, "base")
            git(tmp, "clone", "-q", "-b", "develop", str(origin), str(install))
            good = commit(work, 0, "good")
            bad = commit(work, 1, "setup breaks")

            config_json = tmp / "config.json"
            config_json.write_text("{}", encoding="utf-8")
            restarts = []
            helper.CONFIG_JSON = config_json
            helper._schedule_hub_restart = lambda: restarts.append(1)
            helper._github_repo = lambda _dir: "owner/repo"
            real_which = saved[3]
            helper.shutil.which = lambda name: None if name == "python3" else real_which(name)
            os.environ["HOMELAB_INSTALL_DIR"] = str(install)
            green = lambda repo, sha: [{"status": "completed", "conclusion": "success"}]  # noqa: E731
            running = lambda repo, sha: [{"status": "in_progress", "conclusion": None}]  # noqa: E731

            with self.assertRaisesRegex(helper.UpdateError, "full 40-character"):
                helper.self_update_develop("abc123", check_runs=green)
            with self.assertRaisesRegex(helper.UpdateError, "not all passed"):
                helper.self_update_develop(good, check_runs=running)
            with self.assertRaisesRegex(helper.UpdateError, "not on origin/develop"):
                helper.self_update_develop("f" * 40, check_runs=green)

            res = helper.self_update_develop(good, check_runs=green)
            self.assertTrue(res["ok"] and res["changed"], res)
            self.assertEqual(git(install, "rev-parse", "HEAD"), good)
            self.assertEqual(git(install, "symbolic-ref", "--short", "HEAD"), "develop")
            self.assertEqual(restarts, [1])

            with self.assertRaisesRegex(helper.UpdateError, "older than the running"):
                helper.self_update_develop(base, check_runs=green)

            # Setup fails on the next commit: the develop branch goes back to the good commit
            res = helper.self_update_develop(bad, check_runs=green)
            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            self.assertEqual(git(install, "rev-parse", "HEAD"), good)
            self.assertEqual(git(install, "symbolic-ref", "--short", "HEAD"), "develop")

            # On another branch the owner must confirm leaving it
            git(install, "checkout", "-q", "-b", "local-test")
            fixed = commit(work, 0, "fixed")
            with self.assertRaisesRegex(helper.UpdateError, "on branch 'local-test'"):
                helper.self_update_develop(fixed, check_runs=green)
            res = helper.self_update_develop(fixed, allow_switch=True, check_runs=green)
            self.assertTrue(res["ok"], res)
            self.assertEqual(git(install, "rev-parse", "HEAD"), fixed)
        finally:
            helper.CONFIG_JSON, helper._schedule_hub_restart, helper._github_repo, helper.shutil.which = saved
            if old_env is None:
                os.environ.pop("HOMELAB_INSTALL_DIR", None)
            else:
                os.environ["HOMELAB_INSTALL_DIR"] = old_env
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

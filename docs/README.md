# Homelab Blueprint - Documentation Hub & Runbook Portal 📚🧭

> Central engineering knowledge base, operational runbooks, architectural specifications, and hardware guides for the **Homelab Blueprint** monorepo.

---

## 📑 Table of Contents
1. [Documentation Architecture & Philosophy](#-documentation-architecture--philosophy)
2. [Role-Based Reading Paths](#-role-based-reading-paths)
3. [Master Runbook & Guide Catalog](#-master-runbook--guide-catalog)
   * [Foundation, Storage & Networking](#1-foundation-storage--networking)
   * [Hardware Acceleration & Power Management](#2-hardware-acceleration--power-management)
   * [Day-to-Day Operations & Control Hub](#3-day-to-day-operations--control-hub)
   * [Photo Cloud, Facial AI & Metadata Synchronization](#4-photo-cloud-facial-ai--metadata-synchronization)
   * [AI Pairing, Standards & Automated Testing](#5-ai-pairing-standards--automated-testing)
4. [Architecture Decision Records (ADRs)](#-architecture-decision-records-adrs)
5. [Component README Directory Map](#-component-readme-directory-map)
6. [Troubleshooting & Emergency Playbooks](#-troubleshooting--emergency-playbooks)

---

## 🧭 Documentation Architecture & Philosophy

This repository adheres to the **Diátaxis framework**, categorizing technical documentation into four distinct learning objectives:

```
                  PRACTICAL (Action-Oriented)
                              │
               Tutorials      │     How-To Guides
            (Getting Started) │   (Problem-Solving)
                              │
LEARNING ─────────────────────┼───────────────────── WORKING
(Acquisition)                 │                     (Application)
                              │
               Explanation    │       Reference
              (Architecture)  │     (Information)
                              │
                 THEORETICAL (Knowledge-Oriented)
```

1. **Tutorials (Getting Started):** Step-by-step onboarding walkthroughs for new clusters (`setup/README.md`).
2. **How-To Guides:** Goal-oriented execution recipes for specific tasks (e.g. configuring VAAPI/QSV transcode, deploying Tailscale).
3. **Reference:** Complete, authoritative specifications (e.g. port matrix, environment variables, permission standards).
4. **Explanation / Architecture:** Big-picture design principles (e.g. atomic hardlink storage hierarchy, ACPI S3 sleep economics).

---

## 👥 Role-Based Reading Paths

Find the most efficient entry point based on your current task:

```
┌───────────────────────────────────┬────────────────────────────────────────────────────────┐
│ Persona / Objective               │ Recommended Reading Path                               │
├───────────────────────────────────┼────────────────────────────────────────────────────────┤
│ 🚀 First-Time Deployer            │ 1. Root README.md                                      │
│    "I want to bootstrap my server"│ 2. setup/README.md                                     │
│                                   │ 3. docs/STORAGE_AND_HARDLINKS.md                       │
├───────────────────────────────────┼────────────────────────────────────────────────────────┤
│ 🛠️ System Administrator          │ 1. docs/PORT_BINDINGS_AND_CONFLICTS.md                 │
│    "I want to manage services,    │ 2. docs/NETPLAN_STATIC_IP_QUIRKS.md                    │
│     ports, power, and backups"    │ 3. docs/POWER_MANAGEMENT_RTCWAKE.md                    │
│                                   │ 4. system/README.md                                    │
├───────────────────────────────────┼────────────────────────────────────────────────────────┤
│ 🎬 Media & Hardware Enthusiast    │ 1. docs/HARDWARE_ACCELERATION_VAAPI_QSV.md             │
│    "I want 4K transcode & 0-I/O"  │ 2. docs/HASWELL_DIRECT_PLAY_GUIDE.md                   │
│                                   │ 3. apps/mediaserver/README.md                          │
├───────────────────────────────────┼────────────────────────────────────────────────────────┤
│ 📸 Photo Archivist & AI Explorer  │ 1. docs/NOODLE_GALLERY_AND_IMMICH_GUIDE.md             │
│    "I want mobile backup, portable│ 2. apps/noodle-gallery/README.md                       │
│     face tags & cloud disaster DR"│ 3. https://github.com/RAM-MAHESHWARI24/noodle-gallery-tools│
├───────────────────────────────────┼────────────────────────────────────────────────────────┤
│ 🤖 AI Coding Assistant / Engineer │ 1. docs/AI_AGENT_INSTRUCTIONS.md                       │
│    "I want dense system context   │ 2. docs/adr/README.md                                  │
│     and test specifications"      │ 3. testing/README.md                                   │
└───────────────────────────────────┴────────────────────────────────────────────────────────┘
```

---

## 📚 Master Runbook & Guide Catalog

### 1. Foundation, Storage & Networking

* **[Storage Architecture & 0-I/O Hardlinks](STORAGE_AND_HARDLINKS.md)**
  * *Why it matters:* Explains how a single `/data` ext4 mount enables instantaneous, zero-disk-space hardlinks between qBittorrent and Radarr/Sonarr, preventing disk thrashing and duplicate storage.
* **[Media Library Linking, Hygiene & Space Optimization](MEDIA_LIBRARY_INTEGRITY.md)**
  * *Why it matters:* Explains why unlinked/orphaned folders happen (folder format drift, tinyMediaManager/NFO writers, manual drops, bonus featurettes), how to re-link them without re-downloading, and guardrails to prevent it.
* **[Docker Permissions: PUID, PGID & Umask](DOCKER_PERMISSIONS_PUID_PGID.md)**
  * *Why it matters:* Definitive guide to user mapping (`PUID=1000`, `PGID=1000`), `umask 002`, and avoiding `Permission Denied` errors across shared container volumes.
* **[Port Bindings & Network Matrix](PORT_BINDINGS_AND_CONFLICTS.md)**
  * *Why it matters:* Authoritative directory of all active TCP/UDP ports across the 13 homelab services, collision avoidance, and socket conflict prevention.
* **[Safe Netplan Static IP](NETPLAN_STATIC_IP_QUIRKS.md)**
  * *Why it matters:* Covers Ubuntu Netplan v2 configuration, YAML formatting quirks, and the revert-timer flow (backup, apply, confirm from the new address) that prevents SSH lockout.
* **[Networking: Tailscale & Samba](NETWORKING_TAILSCALE_SAMBA.md)**
  * *Why it matters:* Tailscale mesh subnet routing for secure remote access without port forwarding, paired with the opt-in Samba shares (`Media` and `Photos`), and how to get from a slow relay to a direct connection.
* **[Case Study: Tailscale Through Carrier-Grade NAT (Excitel and Airtel)](TAILSCALE_CGNAT_EXCITEL_CASE_STUDY.md)**
  * *Why it matters:* Why a port forward did not help behind Excitel's shared address, how UDP port `3478` made the connection direct, the measurements, and what is still unproven.
* **[Tailscale Remote HTTPS & Phone Tailnet Setup](TAILSCALE_REMOTE_HTTPS.md)**
  * *Why it matters:* One-command `tailscale serve` HTTPS reverse proxy with automatic MagicDNS certificates and iOS/Android phone onboarding.
* **[Gigabit LAN Diagnostics](GIGABIT_LAN_DIAGNOSTICS.md)**
  * *Why it matters:* Troubleshooting PHY auto-negotiation, bad Cat5e/Cat6 patch cables, and isolating 100 Mbps Ethernet link drops.

### 2. Hardware Acceleration & Power Management

* **[Hardware Acceleration (VAAPI & Intel QuickSync)](HARDWARE_ACCELERATION_VAAPI_QSV.md)**
  * *Why it matters:* Complete setup for Intel `/dev/dri` render nodes, group permissions (`render`/`video`), low-power tone mapping, and driver selection across Gen 7 to Gen 14 CPUs.
* **[Low-Power Direct Play Guide](HASWELL_DIRECT_PLAY_GUIDE.md)**
  * *Why it matters:* Optimization handbook for budget mini-PCs (Haswell Gen 4, Skylake, N100) to achieve 100% Direct Play and avoid transcoding bottlenecks.
* **[Release Profiles and Dual Audio](MEDIA_RELEASE_PROFILES.md)**
  * *Why it matters:* How Radarr and Sonarr rank releases, the `1080p Compact` and `1080p Family` profiles, changing the second language, moving from Recyclarr, a "why isn't it downloading?" checklist, and the seeding policy.
* **[Download Doctor](DOWNLOAD_DOCTOR.md)**
  * *Why it matters:* Stuck downloads (metadata stuck, dead swarms, stalled forever) are replaced through Radarr/Sonarr so the next-best release is grabbed; sleep-aware strikes, safety rails, a watch-only first week, a daily upgrade sweep and monthly blocklist pruning.
* **[Playing over SMB with Nova Video Player](SMB_PLAYBACK_WITH_NOVA.md)**
  * *Why it matters:* Watching the library on Android TVs from the Samba share: NFO metadata owned by Radarr/Sonarr, preferred audio and subtitle language, which codecs to allow, resume files and naming.
* **[Power Management & RTC Wake](POWER_MANAGEMENT_RTCWAKE.md)**
  * *Why it matters:* Deep-dive into automated ACPI S3 Suspend-to-RAM (~1.2W) at midnight, CMOS hardware RTC wakeup alarms at 06:00 AM, and active download/SMB safety checks.

### 3. Day-to-Day Operations & Control Hub

* **[Installing v2 on an Existing Server](INSTALL_ON_EXISTING_SERVER.md)**
  * *Why it matters:* Backup, reuse of an existing Immich database password/version, cut-over/rollback, and upgrading or syncing host helpers on an already-installed v2 server.
* **[Control Hub Alerts: Channels and Setup](CONTROL_HUB_ALERTS.md)**
  * *Why it matters:* What triggers an alert and step-by-step setup for ntfy (public, account or self-hosted with a password), Telegram, Discord and email, with quiet hours and error fixes.
* **[Control Hub media cards](../apps/control-hub/README.md)**
  * *Why it matters:* What the Apps and Overview cards show for the media pipeline: the download queue and Download Doctor, release profiles and drift, library insights and the indexer scoreboard, the request tracker ("why isn't it downloading?") and cleanup suggestions, the activity feed, and what each TV is playing.
* **[Control Hub Configuration Center](CONTROL_HUB_CONFIGURATION_CENTER.md)**
  * *Why it matters:* Architectural guide to the 5-view Operations Console at `:7575`, real-time 13-service port polling, live `os.link` storage testing, 120-second Netplan static IP confirmation, and AI Copilot diagnostics.
* **[Control Hub Improvement & De-AI Redesign Plan](../Control%20Hub%20Improvement%20Plan.md)**
  * *Why it matters:* Complete audit history, Pivot Phases A–C Hallmark `Console` redesign, Phase 1–4 feature delivery through `v2.2.0`, and post-release operational next steps.
* **[Control Hub Visual History](CONTROL_HUB_VISUAL_HISTORY.md)**
  * *Why it matters:* Side-by-side automated Playwright captures tracking every Control Hub UI revision across `Overview` (Dark & Light) and `Apps` through `v2.2.0`.
* **[Master Verification & Test Report](HOMELAB_VERIFICATION_AND_TEST_REPORT.md)**
  * *Why it matters:* Complete test documentation including 13 visual proof screenshots, risk matrices, and deployment verification artifacts.
* **[Early Setup Wizard Test Results](SETUP_WIZARD_TEST_RESULTS.md)**
  * *Why it matters:* Historical validation log of the zero-dependency onboarding wizard browser interactions and dry-run execution results.

### 4. Photo Cloud, Facial AI & Metadata Synchronization

* **[Noodle Gallery & Immich Architecture Runbook](NOODLE_GALLERY_AND_IMMICH_GUIDE.md)**
  * *Why it matters:* Production engineering guide for Noodle Gallery and Immich, VectorChord acceleration, Metadata Working Group (`mwg-rs`) face bounding box normalization, batch ExifTool mechanics, and Google Drive cloud mirroring.
* **[Noodle Gallery Component Stack](../apps/noodle-gallery/README.md)**
  * *Why it matters:* Turn-key Docker Compose deployment guide, hardware transcoding overlays, and storage topography for the photo gallery stack.
* **[Noodle Gallery Tools Standalone Repo](https://github.com/RAM-MAHESHWARI24/noodle-gallery-tools)**
  * *Why it matters:* Dedicated open-source repository containing the standalone Face-to-XMP Exporter, Shared Space Face Sync, and automated cloud backup scripts for existing Immich deployments.

### 5. AI Pairing, Standards & Automated Testing

* **[Releasing and the Module Repositories](RELEASING.md)**
  * *Why it matters:* How a release is cut, how each module folder is published to its own read-only repository, the split workflow's dry run, deploy keys, and what the module contract enforces.
* **[v2 Test Report](V2_TEST_REPORT.md)**
  * *Why it matters:* How v2 was tested end to end (CI real install and a browser-driven install on a fresh VM), the results with stored evidence, and every bug those tests found.
* **[Three-Tier Gatekeeping & Defect Prevention Architecture](THREE_TIER_PROTECTION_AND_GATEKEEPING_ARCHITECTURE.md)**
  * *Why it matters:* Industry-standard 3-tier defense-in-depth model (Local Pre-Commit, Local Pre-Push, Remote Branch Protection & CI) enforcing zero syntax errors, credential protection, documentation integrity, and schema verification before code reaches production.
* **[Industry Standards & Engineering Maturity Model](STANDARDS_AND_MATURITY_MODEL.md)**
  * *Why it matters:* Audit of industry standards (SemVer, CIS, 12-Factor, SLSA, OpenAPI), our current implementation, and actionable roadmap for public packaging.
* **[AI Coding Agent Master Operating Standards](../AGENTS.md)**
  * *Why it matters:* Foundational rules for AI coding assistants on how to code, how to document, architectural invariants, and mandatory verification gates.
* **[AI Agent Master Instructions](AI_AGENT_INSTRUCTIONS.md)**
  * *Why it matters:* High-density architectural cheatsheet tailored for LLMs and autonomous coding assistants (token-optimized, zero fluff).
* **[Master Testing Plan & Test Harness](../testing/README.md)**
  * *Why it matters:* End-to-end regression specifications, cross-platform hardware emulation guidelines, and GitHub Actions CI matrix documentation.
* **[Automated VM E2E Testing Architecture & Plan](VM_E2E_TESTING_PLAN.md)**
  * *Why it matters:* Complete specification for isolated Hardware-in-the-Loop ephemeral VM testing, unattended bootstrap, and offline Torznab mock simulation.
* **[VM E2E Pipeline Verification & Simulation Report](VM_E2E_TESTING_REPORT.md)**
  * *Why it matters:* Definitive test report verifying live 6-container media ingestion, atomic zero-I/O hardlink proof (st_ino identity), image caching, and multi-tier hardware benchmarking.

---

## 🏛️ Architecture Decision Records (ADRs)

Key architectural choices are recorded with their problem context and trade-offs in **[`docs/adr/`](adr/README.md)**:

* **[ADR-0001: Single ext4 Mount for Atomic 0-I/O Hardlinks](adr/0001-single-mount-atomic-hardlinks.md)**
* **[ADR-0002: Zero-Dependency Standard-Library-Only Setup Wizard](adr/0002-zero-dependency-setup-wizard.md)**
* **[ADR-0003: ACPI S3 Suspend-to-RAM with RTC Wake vs Continuous Idle](adr/0003-acpi-s3-sleep-guard-power-automation.md)**
* **[ADR-0004: Repo-Owned Release Profiles Replace Recyclarr](adr/0004-repo-owned-release-profiles.md)**
* **[ADR-0005: A Native Download Doctor Replaces Stuck Downloads Through the Apps](adr/0005-download-doctor.md)**

---

## 🗺️ Component README Directory Map

Every primary module in this monorepo includes a dedicated, colocated `README.md` providing local architecture, environment flags, and component execution instructions:

```
├── README.md                                # Root Project Overview & Portal
├── AGENTS.md                                # AI Coding Agent Operating Standards & Rules
├── ARCHITECTURE.md                          # Full Monorepo Architecture & Hardware Tiers
├── setup/README.md                          # Phase 1 Zero-Dependency Setup Wizard
├── apps/
│   ├── control-hub/README.md                # 5-View Operations Console & Host Telemetry Daemon
│   ├── mediaserver/README.md                # Docker Compose Media Stack (Jellyfin, *arrs, qBit)
│   ├── noodle-gallery/README.md             # Photo Cloud, PostgreSQL VectorChord & Face Recognition
│   ├── tv-autoupdater/README.md             # Smart TV Fleet ADB Wireless App Synchronizer
│   └── immich-face-xmp-exporter/README.md   # Non-Destructive Bidirectional Face XMP Sidecar Sync
├── system/README.md                         # Host Systemd Services, Cron Jobs & Sleep Daemons
└── testing/README.md                        # Master QA Verification Plan & CI Automation
```

---

## 🚨 Troubleshooting & Emergency Playbooks

| Symptom / Failure | Diagnostic Command | Remediation Guide |
| :--- | :--- | :--- |
| **Media takes 2x disk space / slow copy** | `ls -l /data/media/movies` (check link count) | [Storage & Hardlinks Guide](STORAGE_AND_HARDLINKS.md) |
| **Jellyfin 100% CPU on 4K playback** | `ls -l /dev/dri` & inspect Jellyfin logs | [Hardware Acceleration Guide](HARDWARE_ACCELERATION_VAAPI_QSV.md) |
| **Lost SSH access after static IP edit** | Wait for the revert timer (120 s) to restore the old address | [Safe Netplan Guide](NETPLAN_STATIC_IP_QUIRKS.md) |
| **Permission Denied creating files in Docker** | `id` (verify PUID/PGID matches `1000:1000`) | [Docker Permissions Guide](DOCKER_PERMISSIONS_PUID_PGID.md) |
| **Server didn't sleep or woke unexpectedly** | `journalctl -u control-hub` & inspect sleep logs | [Power Management Guide](POWER_MANAGEMENT_RTCWAKE.md) |
| **Port conflict on server startup** | Run live port prober in Control Hub `:7575` | [Port Bindings Guide](PORT_BINDINGS_AND_CONFLICTS.md) |
| **System pre-flight or Docker failure** | `./setup.sh --doctor` (8-dimension probe) | [Setup Wizard Guide](../setup/README.md) |
| **Outdated `.env` after updating repo** | `./setup.sh --migrate` (automated upgrade) | [Maturity Model](STANDARDS_AND_MATURITY_MODEL.md) |
| **Clean stack reset or uninstallation** | `./teardown.sh --dry-run` (safe teardown) | [Root Guide](../README.md) |
| **Remote access or SMB over Tailscale is slow** | `tailscale ping <server>` (`DERP` means relayed) | [Networking: Tailscale & Samba](NETWORKING_TAILSCALE_SAMBA.md#slow-remote-playback-direct-vs-relayed-connections) |
| **Network speeds capped at 100 Mbps** | `ethtool <nic>` (check Speed & Duplex) | [Gigabit LAN Diagnostics](GIGABIT_LAN_DIAGNOSTICS.md) |


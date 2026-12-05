/**
 * Widget: Photos Hub (Per-User Storage, ML Schedule & Queue, Face Export, Folder Health)
 * Auto-hides when no photo service, ML schedule, or photo paths exist.
 */

import { $, setCardSummary } from "../shared/dom.js";
import { ENDPOINTS, HOSTNAME } from "../config.js";
import { escapeHtml } from "../shared/formatters.js";
import { showToast } from "../shared/toast.js";

const photosHealthPanel = $("photos-health-panel");
const photosOfflineBadge = $("photos-offline-badge");
const btnPhotosRefresh = $("btn-photos-refresh");

const photosMlBadge = $("photos-ml-badge");
const btnMlToggle = $("btn-ml-toggle");
const photosMlLastEvent = $("photos-ml-last-event");
const mlScheduleForm = $("ml-schedule-form");
const mlStartInput = $("ml-start-time");
const mlStopInput = $("ml-stop-time");
const mlEnabledCheckbox = $("ml-schedule-enabled");
const btnMlSaveSchedule = $("btn-ml-save-schedule");
const photosMlQueueTbody = $("photos-ml-queue-tbody");

const photosXmpBadge = $("photos-xmp-badge");
const photosXmpLastRun = $("photos-xmp-last-run");
const photosXmpWritten = $("photos-xmp-written");
const photosXmpErrors = $("photos-xmp-errors");
const photosXmpSummary = $("photos-xmp-summary");
const photosUsersTbody = $("photos-users-tbody");

const photosOfflineSummary = $("photos-offline-summary");
const photosFoldersTbody = $("photos-folders-tbody");

// Overview Quick-Action Shortcut
const btnOverviewCreateAlbum = $("btn-overview-create-album");

// Card A: Folder-to-Album Auto-Sync
const photosAlbumsSection = $("photos-albums-section");
const photosAlbumsBadge = $("photos-albums-badge");
const btnAlbumsSyncNow = $("btn-albums-sync-now");
const albumsSyncSpinner = $("albums-sync-spinner");
const albumsSyncBtnLabel = $("albums-sync-btn-label");
const albumsKpiMapped = $("albums-kpi-mapped");
const albumsKpiRoots = $("albums-kpi-roots");
const albumsKpiLastRun = $("albums-kpi-last-run");
const albumsKpiSchedule = $("albums-kpi-schedule");
const albumsWarningCallout = $("albums-warning-callout");
const albumsScheduleForm = $("albums-schedule-form");
const albumsScheduleInterval = $("albums-schedule-interval");
const albumsScheduleEnabled = $("albums-schedule-enabled");
const btnAlbumsSaveSchedule = $("btn-albums-save-schedule");
const albumsActivityWrap = $("albums-activity-wrap");
const albumsRecentHistory = $("albums-recent-history");
const albumsCatalogCount = $("albums-catalog-count");
const albumsCatalogSearch = $("albums-catalog-search");
const albumsSpaceFilters = $("albums-space-filters");
const albumsCatalogTbody = $("albums-catalog-tbody");

// Card B: Guided Create Album Wizard
const photosAlbumExtractBox = $("photos-album-extract-box");
const albumExtractTzBadge = $("album-extract-tz-badge");
const albumExtractTzLabel = $("album-extract-tz-label");
const albumExtractStepBadge = $("album-extract-step-badge");
const albumExtractLiveStatus = $("album-extract-live-status");
const albumExtractForm = $("album-extract-form");
const albumExtractCategories = $("album-extract-categories");
const albumExtractName = $("album-extract-name");
const albumExtractNameError = $("album-extract-name-error");
const albumExtractPathPreview = $("album-extract-path-preview");
const btnExtractModeDatetime = $("btn-extract-mode-datetime");
const btnExtractModeFilename = $("btn-extract-mode-filename");
const albumExtractDatetimeFields = $("album-extract-datetime-fields");
const albumExtractFilenameFields = $("album-extract-filename-fields");
const albumExtractDateOnly = $("album-extract-date-only");
const albumExtractFromDt = $("album-extract-from-dt");
const albumExtractToDt = $("album-extract-to-dt");
const albumExtractFromFile = $("album-extract-from-file");
const albumExtractToFile = $("album-extract-to-file");
const albumExtractPadMinutes = $("album-extract-pad-minutes");
const albumExtractPhones = $("album-extract-phones");
const btnAlbumExtractPreview = $("btn-album-extract-preview");
const albumPreviewSpinner = $("album-preview-spinner");
const albumPreviewBtnLabel = $("album-preview-btn-label");
const albumExtractStep2 = $("album-extract-step2");
const albumPreviewHeadline = $("album-preview-headline");
const albumPreviewFaces = $("album-preview-faces");
const albumPreviewPhonesTbody = $("album-preview-phones-tbody");
const albumPreviewBoundaries = $("album-preview-boundaries");
const btnAlbumExtractBack = $("btn-album-extract-back");
const btnAlbumExtractConfirm = $("btn-album-extract-confirm");
const albumExtractProgress = $("album-extract-progress");
const albumExtractJobMsg = $("album-extract-job-msg");
const albumExtractOpenGallery = $("album-extract-open-gallery");
const btnAlbumExtractReset = $("btn-album-extract-reset");

let lastMlRunning = false;
let mlDirty = false;
let albumsScheduleDirty = false;
let albumSyncInFlight = false;
let albumCatalogData = [];
let albumSpaceFilter = "all";
let albumExtractorMeta = null;
let albumHelperAvailable = false;
let albumGalleryPort = 2283;
let extractTimeMode = "datetime";
let lastExtractPayload = null;
let lastExtractPreview = null;
let activeJobPollTimer = null;
let renderedCategorySig = "";
let renderedPhoneSig = "";

function formatBytes(bytes) {
  if (typeof bytes !== "number" || Number.isNaN(bytes) || bytes < 0) return "Unknown";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  const digits = idx === 0 ? 0 : (val >= 100 ? 1 : 2);
  return `${val.toFixed(digits)} ${units[idx]}`;
}

function formatGb(gb) {
  if (typeof gb !== "number" || Number.isNaN(gb)) return "Unknown";
  return gb >= 1024 ? `${(gb / 1024).toFixed(2)} TB` : `${gb.toFixed(1)} GB`;
}

function isEditingSchedule() {
  if (!mlScheduleForm) return false;
  if (mlDirty) return true;
  const active = document.activeElement;
  return Boolean(active && mlScheduleForm.contains(active));
}

function renderMlSection(ml, tzAbbr) {
  const safeMl = ml || {};
  lastMlRunning = Boolean(safeMl.running);

  if (photosMlBadge) {
    if (!safeMl.installed) {
      photosMlBadge.className = "badge badge-neutral";
      photosMlBadge.textContent = "Not Installed";
    } else if (safeMl.running) {
      photosMlBadge.className = "badge badge-status-synced";
      photosMlBadge.textContent = "Running (AI)";
    } else {
      photosMlBadge.className = "badge badge-neutral";
      photosMlBadge.textContent = "Stopped";
    }
  }

  if (btnMlToggle) {
    btnMlToggle.disabled = !safeMl.can_control;
    btnMlToggle.textContent = safeMl.running ? "Stop ML Now" : "Start ML Now";
  }

  const sched = safeMl.schedule || {};
  if (!isEditingSchedule()) {
    if (mlStartInput && sched.start_time) mlStartInput.value = sched.start_time;
    if (mlStopInput && sched.stop_time) mlStopInput.value = sched.stop_time;
    if (mlEnabledCheckbox && typeof sched.enabled === "boolean") {
      mlEnabledCheckbox.checked = sched.enabled;
    }
  }
  if (btnMlSaveSchedule) {
    btnMlSaveSchedule.disabled = !sched.exists && !safeMl.installed;
  }

  if (photosMlLastEvent) {
    const schedLine = sched.start_time && sched.stop_time
      ? (sched.enabled
        ? `Scheduled ${sched.start_time} to ${sched.stop_time} ${tzAbbr || ""}`
        : `Schedule paused (was ${sched.start_time} to ${sched.stop_time} ${tzAbbr || ""})`)
      : "No ML cron file found";
    const eventText = safeMl.last_event ? ` | Last: ${safeMl.last_event}` : "";
    photosMlLastEvent.textContent = `${schedLine.trim()}${eventText}`;
  }

  if (photosMlQueueTbody) {
    const q = safeMl.queue || {};
    const rows = [];

    if (typeof q.pending_faces === "number" || typeof q.pending_metadata === "number") {
      if (typeof q.pending_faces === "number") {
        rows.push(`
          <tr>
            <td>Face Recognition Backlog (DB)</td>
            <td class="num-col font-mono">${Number(q.pending_faces).toLocaleString()}</td>
            <td class="num-col"><span class="badge ${q.pending_faces > 0 ? "badge-info" : "badge-status-synced"}">${q.pending_faces > 0 ? "Pending" : "Caught up"}</span></td>
          </tr>
        `);
      }
      if (typeof q.pending_metadata === "number") {
        rows.push(`
          <tr>
            <td>Metadata Extraction Backlog (DB)</td>
            <td class="num-col font-mono">${Number(q.pending_metadata).toLocaleString()}</td>
            <td class="num-col"><span class="badge ${q.pending_metadata > 0 ? "badge-info" : "badge-status-synced"}">${q.pending_metadata > 0 ? "Pending" : "Caught up"}</span></td>
          </tr>
        `);
      }
    }

    const bullQueues = Array.isArray(q.queues) ? q.queues : [];
    const activeOrBusy = bullQueues.filter((item) => item.active > 0 || item.waiting > 0 || item.delayed > 0 || item.failed > 0);
    if (q.redis_available && activeOrBusy.length > 0) {
      activeOrBusy.forEach((item) => {
        const queued = item.waiting + item.active + item.delayed;
        const badgeCls = item.failed > 0 ? "badge-status-error" : (item.active > 0 ? "badge-status-syncing" : "badge-info");
        const statusTxt = item.failed > 0 ? `${item.failed} failed` : (item.active > 0 ? `${item.active} running` : `${queued} queued`);
        rows.push(`
          <tr>
            <td>${escapeHtml(item.label)} (BullMQ)</td>
            <td class="num-col font-mono">${queued.toLocaleString()}</td>
            <td class="num-col"><span class="badge ${badgeCls}">${escapeHtml(statusTxt)}</span></td>
          </tr>
        `);
      });
    } else if (q.redis_available && rows.length === 0) {
      rows.push(`<tr><td>Redis Job Queues</td><td class="num-col font-mono">0</td><td class="num-col"><span class="badge badge-status-synced">Idle</span></td></tr>`);
    }

    photosMlQueueTbody.innerHTML = rows.length
      ? rows.join("")
      : `<tr><td colspan="3" class="text-muted">Job queue unavailable (database/Redis offline).</td></tr>`;
  }
}

function renderFaceExportSection(faceExport) {
  const fx = faceExport || {};
  if (photosXmpBadge) {
    if (fx.status === "ok") {
      photosXmpBadge.className = "badge badge-status-synced";
      photosXmpBadge.textContent = "Up to Date";
    } else if (fx.status === "warning") {
      photosXmpBadge.className = "badge badge-status-error";
      photosXmpBadge.textContent = "Warnings";
    } else {
      photosXmpBadge.className = "badge badge-neutral";
      photosXmpBadge.textContent = fx.installed ? "Not Run Yet" : "Not Installed";
    }
  }
  if (photosXmpLastRun) photosXmpLastRun.textContent = fx.last_run || "Never";
  if (photosXmpWritten) {
    if (typeof fx.files_written === "number") {
      const cachedTxt = typeof fx.cached_skipped === "number" ? ` (${Number(fx.cached_skipped).toLocaleString()} cached)` : "";
      photosXmpWritten.textContent = `${Number(fx.files_written).toLocaleString()} written${cachedTxt}`;
    } else if (typeof fx.cached_skipped === "number") {
      photosXmpWritten.textContent = `${Number(fx.cached_skipped).toLocaleString()} cached`;
    } else {
      photosXmpWritten.textContent = "Unknown";
    }
  }
  if (photosXmpErrors) {
    photosXmpErrors.textContent = fx.errors > 0 ? `${fx.errors} (${fx.error_detail || "check log"})` : "0 errors";
  }
  if (photosXmpSummary) {
    photosXmpSummary.textContent = fx.summary || "";
    photosXmpSummary.hidden = !fx.summary;
  }
}

function renderUsersTable(users) {
  if (!photosUsersTbody) return;
  const rows = Array.isArray(users) ? users : [];
  if (!rows.length) {
    photosUsersTbody.innerHTML = `<tr><td colspan="3" class="text-muted">Per-user storage unavailable until Photo DB answers.</td></tr>`;
    return;
  }
  photosUsersTbody.innerHTML = rows.map((u) => {
    const used = formatBytes(u.used_bytes);
    const quota = typeof u.quota_bytes === "number" && u.quota_bytes > 0 ? ` / ${formatBytes(u.quota_bytes)}` : "";
    const assetsCount = typeof u.assets === "number" ? Number(u.assets).toLocaleString() : "0";
    return `
      <tr>
        <td>${escapeHtml(u.name || "User")}</td>
        <td class="num-col font-mono">${assetsCount}</td>
        <td class="num-col font-mono">${escapeHtml(used + quota)}</td>
      </tr>
    `;
  }).join("");
}

function renderFoldersHealth(storageHealth, library, libraries) {
  const lib = library || {};
  const offlineCount = typeof lib.offline_assets === "number" ? lib.offline_assets : null;

  if (photosOfflineBadge) {
    if (offlineCount === null) {
      photosOfflineBadge.className = "badge badge-neutral";
      photosOfflineBadge.textContent = "DB Unavailable";
    } else if (offlineCount === 0) {
      photosOfflineBadge.className = "badge badge-status-synced";
      photosOfflineBadge.textContent = "0 Offline Assets";
    } else {
      photosOfflineBadge.className = "badge badge-status-error";
      photosOfflineBadge.textContent = `${Number(offlineCount).toLocaleString()} Offline`;
    }
  }

  if (photosOfflineSummary) {
    const unreadable = storageHealth && typeof storageHealth.unreadable_total === "number" ? storageHealth.unreadable_total : 0;
    const offlineTxt = offlineCount === null ? "Offline count unavailable" : `${Number(offlineCount).toLocaleString()} offline assets`;
    photosOfflineSummary.textContent = unreadable > 0
      ? `${offlineTxt} | ${unreadable} unreadable path(s)`
      : `${offlineTxt} | Readability OK`;
  }

  if (!photosFoldersTbody) return;
  const folders = Array.isArray(storageHealth?.folders) ? storageHealth.folders : [];
  const extLibs = Array.isArray(libraries) ? libraries : [];
  const htmlRows = folders.map((f) => {
    const freeStr = typeof f.free_gb === "number"
      ? `${formatGb(f.free_gb)} free${typeof f.total_gb === "number" ? ` / ${formatGb(f.total_gb)}` : ""}`
      : (f.exists ? "Unknown" : "Missing");
    const statusCls = f.status === "healthy"
      ? "badge-status-synced"
      : (f.status === "partial" ? "badge-info" : "badge-status-error");
    return `
      <tr>
        <td>
          <strong>${escapeHtml(f.label)}</strong>
          <code class="photos-path-code font-mono">${escapeHtml(f.path)}</code>
        </td>
        <td class="num-col font-mono">${escapeHtml(freeStr)}</td>
        <td class="num-col"><span class="badge ${statusCls}">${escapeHtml(f.message)}</span></td>
      </tr>
    `;
  });

  if (!htmlRows.length && !extLibs.length) {
    photosFoldersTbody.innerHTML = `<tr><td colspan="3" class="text-muted">No photo upload or external library folders configured.</td></tr>`;
    return;
  }

  extLibs.forEach((ext) => {
    const firstPath = Array.isArray(ext.paths) && ext.paths.length ? ext.paths[0] : "";
    const alreadyShown = folders.some((f) => f.path === firstPath);
    if (!alreadyShown && firstPath) {
      const extOffline = Number(ext.offline_assets || 0);
      htmlRows.push(`
        <tr>
          <td>
            <strong>Library: ${escapeHtml(ext.name)}</strong>
            <code class="photos-path-code font-mono">${escapeHtml(firstPath)}</code>
          </td>
          <td class="num-col font-mono">${Number(ext.assets || 0).toLocaleString()} assets</td>
          <td class="num-col"><span class="badge ${extOffline > 0 ? "badge-status-error" : "badge-status-synced"}">${extOffline > 0 ? `${extOffline} offline` : "Online"}</span></td>
        </tr>
      `);
    }
  });

  photosFoldersTbody.innerHTML = htmlRows.join("");
}

export async function fetchPhotosOverview(force = false) {
  try {
    const url = force ? `${ENDPOINTS.photosOverview}?refresh=true` : ENDPOINTS.photosOverview;
    const res = await fetch(url);
    const data = await res.json();

    if (photosHealthPanel) {
      photosHealthPanel.hidden = data.installed === false;
    }
    if (data.installed === false) return true;

    const lib = data.library || {};
    const peopleCount = typeof lib.named_people === "number" ? `${lib.named_people} people` : null;
    const assetCount = typeof lib.total_assets === "number" ? `${Number(lib.total_assets).toLocaleString()} assets` : null;
    const mlLabel = data.ml?.running ? "ML running" : "ML stopped";
    const summaryParts = [assetCount, peopleCount, mlLabel].filter(Boolean);
    setCardSummary("photos-health-panel", summaryParts.join(" · ") || "Photo library & ML telemetry");

    renderMlSection(data.ml, data.tz_abbr);
    renderFaceExportSection(data.face_export);
    renderUsersTable(data.users);
    renderFoldersHealth(data.storage_health, lib, data.libraries);
    return true;
  } catch (err) {
    console.error("Error fetching photos overview:", err);
    return false;
  }
}

async function handleToggleMl() {
  if (!btnMlToggle) return;
  const action = lastMlRunning ? "stop" : "start";
  btnMlToggle.disabled = true;
  try {
    const res = await fetch(ENDPOINTS.photosMlAction, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    const data = await res.json();
    if (res.ok && data.ok) {
      showToast("Machine Learning", data.message || `ML ${action} complete.`, "success");
    } else {
      showToast("ML Control", data.error || "Could not update ML container.", "warning");
    }
    await fetchPhotosOverview(false);
  } catch (_) {
    showToast("Error", "Could not reach ML control endpoint.", "danger");
  } finally {
    btnMlToggle.disabled = false;
  }
}

async function handleSaveSchedule(ev) {
  ev.preventDefault();
  if (!mlStartInput || !mlStopInput) return;
  const startTime = (mlStartInput.value || "").trim();
  const stopTime = (mlStopInput.value || "").trim();
  const enabled = mlEnabledCheckbox ? mlEnabledCheckbox.checked : true;

  if (btnMlSaveSchedule) btnMlSaveSchedule.disabled = true;
  try {
    const res = await fetch(ENDPOINTS.photosMlSchedule, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled, start_time: startTime, stop_time: stopTime }),
    });
    const data = await res.json();
    if (res.ok && data.ok) {
      mlDirty = false;
      showToast("ML Schedule Saved", data.message || "Schedule updated.", "success");
      await fetchPhotosOverview(false);
    } else {
      showToast("Schedule Error", data.error || "Could not save ML schedule.", "warning");
    }
  } catch (_) {
    showToast("Error", "Failed to save ML schedule.", "danger");
  } finally {
    if (btnMlSaveSchedule) btnMlSaveSchedule.disabled = false;
  }
}

export function setupPhotosHub() {
  if (btnPhotosRefresh) {
    btnPhotosRefresh.addEventListener("click", () => {
      fetchPhotosOverview(true);
      fetchPhotoAlbumsStatus();
    });
  }
  if (btnMlToggle) {
    btnMlToggle.addEventListener("click", handleToggleMl);
  }
  if (mlScheduleForm) {
    [mlStartInput, mlStopInput, mlEnabledCheckbox].forEach((el) => {
      if (el) el.addEventListener("change", () => { mlDirty = true; });
    });
    mlScheduleForm.addEventListener("submit", handleSaveSchedule);
  }

  setupPhotoAlbumsWidgets();
}

// ============================================================================
// Folder-to-Album Auto-Sync & Guided Create Album Wizard
// ============================================================================

function announceExtractStatus(text) {
  if (albumExtractLiveStatus) {
    albumExtractLiveStatus.textContent = text;
  }
}

function formatRelativeIso(isoStr) {
  if (!isoStr) return "Never";
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return String(isoStr);
  const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
  if (diffSec < 60) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return dt.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function formatShortTimestamp(isoStr) {
  if (!isoStr) return "";
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return String(isoStr);
  return dt.toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function isEditingAlbumSchedule() {
  if (!albumsScheduleForm) return false;
  if (albumsScheduleDirty) return true;
  const active = document.activeElement;
  return Boolean(active && albumsScheduleForm.contains(active));
}

function renderAlbumCatalogTable() {
  if (!albumsCatalogTbody) return;
  const query = (albumsCatalogSearch?.value || "").trim().toLowerCase();
  const filtered = albumCatalogData.filter((item) => {
    if (albumSpaceFilter !== "all") {
      const spaces = Array.isArray(item.spaces) ? item.spaces : [];
      const matchesSpace = spaces.some((s) => s.toLowerCase().startsWith(albumSpaceFilter.toLowerCase()));
      if (!matchesSpace) return false;
    }
    if (!query) return true;
    return (
      (item.album_name || "").toLowerCase().includes(query)
      || (item.folder_prefix || "").toLowerCase().includes(query)
      || (item.spaces || []).some((s) => s.toLowerCase().includes(query))
    );
  });

  if (albumsCatalogCount) {
    albumsCatalogCount.textContent = `(${filtered.length} of ${albumCatalogData.length})`;
  }

  if (!filtered.length) {
    albumsCatalogTbody.innerHTML = `<tr><td colspan="3" class="text-muted">No mapped albums match this filter.</td></tr>`;
    return;
  }

  albumsCatalogTbody.innerHTML = filtered.map((item) => {
    const spaces = Array.isArray(item.spaces) ? item.spaces : [];
    const chips = spaces.length
      ? spaces.map((sp) => `<span class="badge badge-neutral album-space-chip">${escapeHtml(sp)}</span>`).join(" ")
      : `<span class="text-muted">Library only</span>`;
    return `
      <tr>
        <td><strong>${escapeHtml(item.album_name || "Untitled")}</strong></td>
        <td><code class="photos-path-code font-mono">${escapeHtml(item.folder_prefix || "")}</code></td>
        <td><div class="album-space-chips">${chips}</div></td>
      </tr>
    `;
  }).join("");
}

function renderSpaceFilterPills(spaceFilters) {
  if (!albumsSpaceFilters) return;
  const filters = ["all", ...(Array.isArray(spaceFilters) ? spaceFilters : [])];
  if (!filters.includes(albumSpaceFilter)) albumSpaceFilter = "all";

  albumsSpaceFilters.innerHTML = filters.map((space) => {
    const isAll = space === "all";
    const active = albumSpaceFilter === space;
    return `<button type="button" class="pill-btn${active ? " active" : ""}" data-space-filter="${escapeHtml(space)}" aria-pressed="${active ? "true" : "false"}">${escapeHtml(isAll ? "All Spaces" : space)}</button>`;
  }).join("");

  albumsSpaceFilters.querySelectorAll("[data-space-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      albumSpaceFilter = btn.getAttribute("data-space-filter") || "all";
      albumsSpaceFilters.querySelectorAll("[data-space-filter]").forEach((b) => {
        const isActive = (b.getAttribute("data-space-filter") || "all") === albumSpaceFilter;
        b.classList.toggle("active", isActive);
        b.setAttribute("aria-pressed", isActive ? "true" : "false");
      });
      renderAlbumCatalogTable();
    });
  });
}

function renderRecentAlbumHistory(history) {
  if (!albumsActivityWrap || !albumsRecentHistory) return;
  const items = Array.isArray(history) ? history : [];
  if (!items.length) {
    albumsActivityWrap.hidden = true;
    return;
  }
  const interesting = items.filter((h) => (h.albums_created || 0) > 0 || (h.assets_added || 0) > 0 || (h.errors || 0) > 0);
  const shown = (interesting.length ? interesting : items).slice(0, 5);
  albumsActivityWrap.hidden = false;
  albumsRecentHistory.innerHTML = shown.map((entry) => {
    const when = formatShortTimestamp(entry.timestamp);
    const parts = [];
    if (entry.albums_created > 0) parts.push(`+${entry.albums_created} new album${entry.albums_created === 1 ? "" : "s"}`);
    if (entry.assets_added > 0) parts.push(`+${entry.assets_added} asset${entry.assets_added === 1 ? "" : "s"}`);
    if (entry.errors > 0) parts.push(`${entry.errors} error${entry.errors === 1 ? "" : "s"}`);
    const summary = parts.length ? parts.join(", ") : "Up to date (0 changes)";
    const stateCls = entry.errors > 0 || entry.status === "error" ? "is-error" : "is-ok";
    return `
      <li class="audit-trail-item">
        <span class="audit-trail-label"><span class="status-dot ${stateCls}" aria-hidden="true"></span> ${escapeHtml(summary)}</span>
        <span class="audit-trail-meta font-mono">${escapeHtml(when)}</span>
      </li>
    `;
  }).join("");
}

function getSelectedCategoryKey() {
  const checked = albumExtractCategories?.querySelector('input[name="album-extract-category"]:checked');
  return checked ? checked.value : "";
}

function validateAlbumNameInput() {
  if (!albumExtractName) return { valid: false, value: "" };
  const raw = (albumExtractName.value || "").trim();
  let err = "";
  if (raw) {
    if (/[\\/]|(\.\.)|^\./.test(raw)) {
      err = "Folder name cannot contain '/', '\\\\', '..', or start with '.'.";
    } else if (raw.length > 120) {
      err = "Folder name must be 120 characters or fewer.";
    }
  }
  if (albumExtractNameError) {
    albumExtractNameError.textContent = err;
    albumExtractNameError.hidden = !err;
  }
  albumExtractName.setAttribute("aria-invalid", err ? "true" : "false");
  updatePathPreview(raw, err);
  return { valid: Boolean(raw) && !err, value: raw, error: err };
}

function updatePathPreview(nameVal, errMsg) {
  if (!albumExtractPathPreview) return;
  if (!nameVal || errMsg || !albumExtractorMeta) {
    albumExtractPathPreview.hidden = true;
    return;
  }
  const catKey = getSelectedCategoryKey();
  const cat = (albumExtractorMeta.categories || []).find((c) => c.key === catKey);
  if (!cat) {
    albumExtractPathPreview.hidden = true;
    return;
  }
  const folder = `${(cat.root || "").replace(/\/+$/, "")}/${nameVal}/`;
  const album = `${cat.album_prefix || ""}${nameVal}`;
  albumExtractPathPreview.textContent = `Folder: ${folder} · Album: ${album}`;
  albumExtractPathPreview.hidden = false;
}

function renderExtractorConfig(extractor) {
  if (!photosAlbumExtractBox) return;
  const available = Boolean(extractor && extractor.available);
  photosAlbumExtractBox.hidden = !available;
  if (btnOverviewCreateAlbum) {
    btnOverviewCreateAlbum.hidden = !available;
  }
  if (!available) return;

  albumExtractorMeta = extractor;
  const tzText = extractor.tz_abbr || extractor.timezone_offset || "Local";
  if (albumExtractTzBadge) albumExtractTzBadge.textContent = `TZ: ${tzText}`;
  if (albumExtractTzLabel) albumExtractTzLabel.textContent = `(${tzText})`;

  const categories = Array.isArray(extractor.categories) ? extractor.categories : [];
  const catSig = categories.map((c) => `${c.key}:${c.root}:${c.spaces}`).join("|");
  if (albumExtractCategories && catSig !== renderedCategorySig) {
    renderedCategorySig = catSig;
    albumExtractCategories.innerHTML = categories.map((cat, idx) => `
      <label class="album-cat-card">
        <input type="radio" name="album-extract-category" value="${escapeHtml(cat.key)}" ${idx === 0 ? "checked" : ""} />
        <span class="album-cat-body">
          <strong class="album-cat-title">${escapeHtml(cat.label)}</strong>
          <span class="album-cat-spaces">${escapeHtml(cat.spaces || cat.album_prefix || cat.root)}</span>
        </span>
      </label>
    `).join("");
    albumExtractCategories.querySelectorAll('input[name="album-extract-category"]').forEach((radio) => {
      radio.addEventListener("change", () => validateAlbumNameInput());
    });
  }

  const phones = Array.isArray(extractor.phones) ? extractor.phones : [];
  const phoneSig = phones.map((p) => `${p.key}:${p.label}`).join("|");
  if (albumExtractPhones && phoneSig !== renderedPhoneSig) {
    renderedPhoneSig = phoneSig;
    albumExtractPhones.innerHTML = phones.map((phone) => `
      <label class="toggle-chip album-phone-chip">
        <input type="checkbox" name="album-extract-phone" value="${escapeHtml(phone.key)}" checked />
        <span>${escapeHtml(phone.label)}</span>
      </label>
    `).join("");
  }

  validateAlbumNameInput();
}

export async function fetchPhotoAlbumsStatus() {
  try {
    const res = await fetch(ENDPOINTS.photosAlbumsStatus);
    if (!res.ok) return false;
    const data = await res.json();

    if (typeof data.gallery_port === "number" && data.gallery_port > 0) {
      albumGalleryPort = data.gallery_port;
    }
    albumHelperAvailable = Boolean(data.helper_available);

    if (!data.installed) {
      if (photosAlbumsSection) photosAlbumsSection.hidden = true;
      if (btnOverviewCreateAlbum) btnOverviewCreateAlbum.hidden = true;
      return true;
    }

    if (photosHealthPanel) photosHealthPanel.hidden = false;
    if (photosAlbumsSection) photosAlbumsSection.hidden = false;

    const syncing = Boolean(data.syncing) || albumSyncInFlight;
    if (photosAlbumsBadge) {
      if (syncing) {
        photosAlbumsBadge.className = "badge badge-status-syncing";
        photosAlbumsBadge.textContent = "Syncing...";
      } else if (data.status === "warning") {
        photosAlbumsBadge.className = "badge badge-status-error";
        photosAlbumsBadge.textContent = "Warning";
      } else if (data.status === "synced") {
        photosAlbumsBadge.className = "badge badge-status-synced";
        photosAlbumsBadge.textContent = "Synced";
      } else {
        photosAlbumsBadge.className = "badge badge-neutral";
        photosAlbumsBadge.textContent = "Idle";
      }
    }

    if (btnAlbumsSyncNow) {
      btnAlbumsSyncNow.disabled = syncing || !albumHelperAvailable;
    }
    if (albumsSyncSpinner) albumsSyncSpinner.style.display = syncing ? "inline-block" : "none";
    if (albumsSyncBtnLabel) albumsSyncBtnLabel.textContent = syncing ? "Syncing..." : "Sync Now";

    if (albumsKpiMapped) albumsKpiMapped.textContent = Number(data.albums_mapped || 0).toLocaleString();
    if (albumsKpiRoots) albumsKpiRoots.textContent = Number(data.watch_roots_count || 0).toLocaleString();
    if (albumsKpiLastRun) albumsKpiLastRun.textContent = formatRelativeIso(data.last_run);

    const sched = data.schedule || {};
    if (albumsKpiSchedule) albumsKpiSchedule.textContent = sched.label || "Not scheduled";

    if (!isEditingAlbumSchedule()) {
      if (albumsScheduleInterval && sched.interval_minutes) {
        albumsScheduleInterval.value = String(sched.interval_minutes);
      }
      if (albumsScheduleEnabled && typeof sched.enabled === "boolean") {
        albumsScheduleEnabled.checked = sched.enabled;
      }
    }
    if (btnAlbumsSaveSchedule) {
      btnAlbumsSaveSchedule.disabled = !albumHelperAvailable;
    }

    if (albumsWarningCallout) {
      const missing = Array.isArray(data.missing_albums) ? data.missing_albums : [];
      const warnings = [];
      if (missing.length) warnings.push(`Missing in database: ${missing.slice(0, 3).join(", ")}${missing.length > 3 ? ` (+${missing.length - 3})` : ""}`);
      if ((data.errors || 0) > 0) warnings.push(`${data.errors} sync error(s) in last run`);
      albumsWarningCallout.textContent = warnings.join(" · ");
      albumsWarningCallout.hidden = warnings.length === 0;
    }

    renderRecentAlbumHistory(data.history);
    albumCatalogData = Array.isArray(data.catalog) ? data.catalog : [];
    renderSpaceFilterPills(data.space_filters);
    renderAlbumCatalogTable();
    renderExtractorConfig(data.extractor);
    return true;
  } catch (err) {
    console.error("Error fetching photo albums status:", err);
    return false;
  }
}

async function handleAlbumsSyncNow() {
  if (!btnAlbumsSyncNow || albumSyncInFlight) return;
  albumSyncInFlight = true;
  btnAlbumsSyncNow.disabled = true;
  if (albumsSyncSpinner) albumsSyncSpinner.style.display = "inline-block";
  if (albumsSyncBtnLabel) albumsSyncBtnLabel.textContent = "Syncing...";

  try {
    const res = await fetch(ENDPOINTS.photosAlbumsSync, { method: "POST" });
    const data = await res.json();
    if (res.ok && data.ok) {
      showToast("Album Sync Complete", data.message || "Albums synced.", "success");
    } else if (res.status === 409) {
      showToast("Sync Busy", data.error || "Another album sync is already running.", "warning");
    } else {
      showToast("Album Sync Failed", data.error || "Could not run album sync.", "danger");
    }
  } catch (_) {
    showToast("Error", "Could not reach album sync endpoint.", "danger");
  } finally {
    albumSyncInFlight = false;
    await fetchPhotoAlbumsStatus();
  }
}

async function handleSaveAlbumSchedule(ev) {
  ev.preventDefault();
  if (!albumsScheduleInterval || !albumsScheduleEnabled) return;
  const intervalMinutes = Number(albumsScheduleInterval.value);
  const enabled = Boolean(albumsScheduleEnabled.checked);
  if (btnAlbumsSaveSchedule) btnAlbumsSaveSchedule.disabled = true;

  try {
    const res = await fetch(ENDPOINTS.photosAlbumsSchedule, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled, interval_minutes: intervalMinutes }),
    });
    const data = await res.json();
    if (res.ok && data.ok) {
      albumsScheduleDirty = false;
      showToast("Album Schedule Saved", data.message || "Schedule updated.", "success");
      await fetchPhotoAlbumsStatus();
    } else {
      showToast("Schedule Error", data.error || "Could not update schedule.", "warning");
    }
  } catch (_) {
    showToast("Error", "Failed to save album sync schedule.", "danger");
  } finally {
    if (btnAlbumsSaveSchedule) btnAlbumsSaveSchedule.disabled = !albumHelperAvailable;
  }
}

function setExtractTimeMode(mode) {
  extractTimeMode = mode === "filename" ? "filename" : "datetime";
  const isFile = extractTimeMode === "filename";
  if (btnExtractModeDatetime) {
    btnExtractModeDatetime.classList.toggle("active", !isFile);
    btnExtractModeDatetime.setAttribute("aria-pressed", !isFile ? "true" : "false");
  }
  if (btnExtractModeFilename) {
    btnExtractModeFilename.classList.toggle("active", isFile);
    btnExtractModeFilename.setAttribute("aria-pressed", isFile ? "true" : "false");
  }
  if (albumExtractDatetimeFields) albumExtractDatetimeFields.hidden = isFile;
  if (albumExtractFilenameFields) albumExtractFilenameFields.hidden = !isFile;
}

function setDateOnlyInputMode(dateOnly) {
  const inputType = dateOnly ? "date" : "datetime-local";
  [albumExtractFromDt, albumExtractToDt].forEach((input) => {
    if (!input) return;
    const prev = input.value || "";
    input.type = inputType;
    if (dateOnly && prev.includes("T")) {
      input.value = prev.split("T")[0];
    }
  });
}

function collectExtractPayload() {
  const category = getSelectedCategoryKey();
  if (!category) throw new Error("Choose a parent category first.");

  const nameCheck = validateAlbumNameInput();
  if (!nameCheck.valid) {
    throw new Error(nameCheck.error || "Enter a valid album / folder name.");
  }

  let fromVal = "";
  let toVal = "";
  let padMinutes = null;
  if (extractTimeMode === "filename") {
    fromVal = (albumExtractFromFile?.value || "").trim();
    toVal = (albumExtractToFile?.value || "").trim();
    if (!fromVal || !toVal) throw new Error("Enter both start and end anchor filenames.");
    const rawPad = (albumExtractPadMinutes?.value ?? "").trim();
    if (rawPad !== "") {
      padMinutes = Number(rawPad);
      if (!Number.isInteger(padMinutes) || padMinutes < 0 || padMinutes > 1440) {
        throw new Error("Padding minutes must be a whole number between 0 and 1440.");
      }
    }
  } else {
    fromVal = (albumExtractFromDt?.value || "").trim().replace("T", " ");
    toVal = (albumExtractToDt?.value || "").trim().replace("T", " ");
    if (!fromVal || !toVal) throw new Error("Select both start and end dates/times.");
    if (toVal < fromVal) throw new Error("End time must be after start time.");
  }

  const phones = Array.from(
    albumExtractPhones?.querySelectorAll('input[name="album-extract-phone"]:checked') || []
  ).map((el) => el.value);
  if (!phones.length) throw new Error("Select at least one source phone folder.");

  const payload = {
    category,
    name: nameCheck.value,
    from: fromVal,
    to: toVal,
    phones,
  };
  if (padMinutes !== null) payload.pad_minutes = padMinutes;
  return payload;
}

function renderBoundaryList(title, items) {
  if (!Array.isArray(items) || !items.length) return "";
  const rows = items.map((item) => `
    <li>
      <span class="font-mono">${escapeHtml(item.file_name || "")}</span>
      <span class="text-muted font-mono">${escapeHtml(item.timestamp || "")}</span>
      <span class="badge badge-neutral">${escapeHtml(item.phone || "")}</span>
    </li>
  `).join("");
  return `
    <div class="album-boundary-group">
      <strong>${escapeHtml(title)}</strong>
      <ul class="album-boundary-list">${rows}</ul>
    </div>
  `;
}

function renderExtractStep2(preview) {
  lastExtractPreview = preview;
  if (albumExtractForm) albumExtractForm.hidden = true;
  if (albumExtractProgress) albumExtractProgress.hidden = true;
  if (albumExtractStep2) albumExtractStep2.hidden = false;
  if (albumExtractStepBadge) {
    albumExtractStepBadge.className = "badge badge-info";
    albumExtractStepBadge.textContent = "Step 2 of 2";
  }

  const total = Number(preview.total_matched || 0);
  const photos = Number(preview.photos_count || 0);
  const videos = Number(preview.videos_count || 0);
  const formatsObj = preview.formats && typeof preview.formats === "object" ? preview.formats : {};
  const formatsStr = Object.entries(formatsObj).map(([ext, cnt]) => `.${ext}: ${cnt}`).join(", ");

  if (albumPreviewHeadline) {
    albumPreviewHeadline.innerHTML = `
      <div class="album-preview-title">
        <strong>${total.toLocaleString()} file${total === 1 ? "" : "s"} matched</strong>
        <span class="text-muted">(${photos.toLocaleString()} photo${photos === 1 ? "" : "s"}, ${videos.toLocaleString()} video${videos === 1 ? "" : "s"})</span>
      </div>
      <div class="album-preview-meta font-mono">
        <span>Target: ${escapeHtml(preview.target_album || "")}</span>
        <span>Folder: ${escapeHtml(preview.target_folder || "")}</span>
        ${formatsStr ? `<span>Formats: ${escapeHtml(formatsStr)}</span>` : ""}
      </div>
    `;
  }

  if (albumPreviewFaces) {
    const named = Number(preview.named_face_assets || 0);
    const onDisk = Number(preview.xmp_sidecars_on_disk || 0);
    const missingXmp = Math.max(0, named - onDisk);
    if (named > 0) {
      albumPreviewFaces.textContent = missingXmp > 0
        ? `Face tags: ${named} photo(s) have named faces (${missingXmp} missing .xmp will be exported automatically before moving).`
        : `Face tags: ${named} photo(s) have named faces (all .xmp sidecars already on disk).`;
    } else {
      albumPreviewFaces.textContent = "Face tags: 0 named face assets in this selection.";
    }
  }

  if (albumPreviewPhonesTbody) {
    const byPhone = preview.by_phone && typeof preview.by_phone === "object" ? preview.by_phone : {};
    const entries = Object.entries(byPhone);
    albumPreviewPhonesTbody.innerHTML = entries.length
      ? entries.map(([phone, counts]) => `
          <tr>
            <td>${escapeHtml(phone)}</td>
            <td class="num-col font-mono">${Number(counts.IMAGE || 0).toLocaleString()}</td>
            <td class="num-col font-mono">${Number(counts.VIDEO || 0).toLocaleString()}</td>
          </tr>
        `).join("")
      : `<tr><td colspan="3" class="text-muted">No matching media files in the selected window.</td></tr>`;
  }

  if (albumPreviewBoundaries) {
    const parts = [];
    if (preview.first_item || preview.last_item) {
      const edges = [];
      if (preview.first_item) {
        edges.push(`<li><strong>First moved:</strong> <span class="font-mono">${escapeHtml(preview.first_item.file_name)}</span> (${escapeHtml(preview.first_item.timestamp)}) [${escapeHtml(preview.first_item.phone)}]</li>`);
      }
      if (preview.last_item) {
        edges.push(`<li><strong>Last moved:</strong> <span class="font-mono">${escapeHtml(preview.last_item.file_name)}</span> (${escapeHtml(preview.last_item.timestamp)}) [${escapeHtml(preview.last_item.phone)}]</li>`);
      }
      parts.push(`<div class="album-boundary-group"><strong>Window Edges (WILL be moved)</strong><ul class="album-boundary-list">${edges.join("")}</ul></div>`);
    }
    const beforeHtml = renderBoundaryList("Nearest files BEFORE window (NOT moved)", preview.nearest_before);
    const afterHtml = renderBoundaryList("Nearest files AFTER window (NOT moved)", preview.nearest_after);
    if (beforeHtml || afterHtml) {
      parts.push(`
        <details class="backup-history-wrap" open>
          <summary class="backup-history-summary">Boundary Sanity Check (nearest files outside window)</summary>
          ${beforeHtml}
          ${afterHtml}
        </details>
      `);
    }
    albumPreviewBoundaries.innerHTML = parts.join("");
  }

  if (btnAlbumExtractConfirm) {
    btnAlbumExtractConfirm.disabled = total === 0 || !albumHelperAvailable;
    btnAlbumExtractConfirm.textContent = total > 0
      ? `Move ${total.toLocaleString()} File${total === 1 ? "" : "s"} & Create Album`
      : "No Files to Move";
  }

  announceExtractStatus(`Preview ready: ${total} files matched (${photos} photos, ${videos} videos).`);
}

function setExtractStepProgress(stage) {
  const steps = [
    $("album-step-xmp"),
    $("album-step-move"),
    $("album-step-scan"),
    $("album-step-sync"),
  ];
  const conns = [$("album-conn-1"), $("album-conn-2"), $("album-conn-3")];
  steps.forEach((el, idx) => {
    if (!el) return;
    el.classList.remove("is-active", "is-done", "is-error");
    if (stage === "error") {
      if (idx === 0) el.classList.add("is-error");
    } else if (stage >= 4) {
      el.classList.add("is-done");
    } else if (idx < stage) {
      el.classList.add("is-done");
    } else if (idx === stage) {
      el.classList.add("is-active");
    }
  });
  conns.forEach((el, idx) => {
    if (!el) return;
    el.classList.toggle("is-done", typeof stage === "number" && stage > idx);
  });
}

function stopJobPolling() {
  if (activeJobPollTimer) {
    window.clearTimeout(activeJobPollTimer);
    activeJobPollTimer = null;
  }
}

async function pollExtractJob(jobId) {
  stopJobPolling();
  try {
    const res = await fetch(ENDPOINTS.photosAlbumsJob(jobId));
    const data = await res.json();
    if (!res.ok) {
      setExtractStepProgress("error");
      if (albumExtractJobMsg) albumExtractJobMsg.textContent = data.error || "Could not check job status.";
      if (btnAlbumExtractReset) btnAlbumExtractReset.hidden = false;
      return;
    }

    if (data.status === "done") {
      setExtractStepProgress(4);
      const r = data.result || {};
      const moved = Number(r.moved_media || 0);
      const xmp = Number(r.moved_xmp || 0);
      const albumTitle = r.preview?.target_album || data.target_name || "New Album";
      if (albumExtractStepBadge) {
        albumExtractStepBadge.className = "badge badge-status-synced";
        albumExtractStepBadge.textContent = "Complete";
      }
      if (albumExtractJobMsg) {
        albumExtractJobMsg.textContent = `Moved ${moved.toLocaleString()} file(s)${xmp ? ` + ${xmp.toLocaleString()} .xmp sidecar(s)` : ""} into "${albumTitle}". Album linked in Noodle Gallery.`;
      }
      if (albumExtractOpenGallery) {
        albumExtractOpenGallery.href = `http://${HOSTNAME}:${albumGalleryPort}`;
        albumExtractOpenGallery.hidden = false;
      }
      if (btnAlbumExtractReset) btnAlbumExtractReset.hidden = false;
      announceExtractStatus(`Album ${albumTitle} created with ${moved} files.`);
      showToast("Album Created", `"${albumTitle}" is ready (${moved} files).`, "success");
      await fetchPhotoAlbumsStatus();
      return;
    }

    if (data.status === "error") {
      setExtractStepProgress("error");
      if (albumExtractStepBadge) {
        albumExtractStepBadge.className = "badge badge-status-error";
        albumExtractStepBadge.textContent = "Error";
      }
      if (albumExtractJobMsg) albumExtractJobMsg.textContent = data.error || "Album extraction failed.";
      if (btnAlbumExtractReset) btnAlbumExtractReset.hidden = false;
      announceExtractStatus(`Album creation failed: ${data.error || "error"}`);
      showToast("Album Creation Failed", data.error || "Extraction failed.", "danger");
      await fetchPhotoAlbumsStatus();
      return;
    }

    // Still queued or running
    const stageNum = data.status === "queued" ? 0 : 1;
    setExtractStepProgress(stageNum);
    if (albumExtractJobMsg) {
      albumExtractJobMsg.textContent = data.status === "queued"
        ? "Queued extraction job..."
        : "Exporting face sidecars, moving files, scanning library, and linking album...";
    }
    activeJobPollTimer = window.setTimeout(() => pollExtractJob(jobId), 1500);
  } catch (_) {
    activeJobPollTimer = window.setTimeout(() => pollExtractJob(jobId), 2500);
  }
}

async function handleExtractPreviewSubmit(ev) {
  ev.preventDefault();
  let payload;
  try {
    payload = collectExtractPayload();
  } catch (err) {
    showToast("Check Form", err.message, "warning");
    announceExtractStatus(err.message);
    return;
  }

  lastExtractPayload = payload;
  if (btnAlbumExtractPreview) btnAlbumExtractPreview.disabled = true;
  if (albumPreviewSpinner) albumPreviewSpinner.style.display = "inline-block";
  if (albumPreviewBtnLabel) albumPreviewBtnLabel.textContent = "Scanning...";

  try {
    const res = await fetch(ENDPOINTS.photosAlbumsExtractPreview, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (res.ok && data.ok) {
      renderExtractStep2(data.preview || {});
    } else {
      showToast("Preview Error", data.error || "Could not preview matching files.", "warning");
      announceExtractStatus(data.error || "Preview failed.");
    }
  } catch (_) {
    showToast("Error", "Could not reach album preview endpoint.", "danger");
  } finally {
    if (btnAlbumExtractPreview) btnAlbumExtractPreview.disabled = false;
    if (albumPreviewSpinner) albumPreviewSpinner.style.display = "none";
    if (albumPreviewBtnLabel) albumPreviewBtnLabel.textContent = "Preview Matching Files";
  }
}

async function handleExtractConfirmApply() {
  if (!lastExtractPayload || !lastExtractPreview || !btnAlbumExtractConfirm) return;
  btnAlbumExtractConfirm.disabled = true;

  try {
    const res = await fetch(ENDPOINTS.photosAlbumsExtractApply, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(lastExtractPayload),
    });
    const data = await res.json();
    if ((res.status === 202 || res.ok) && data.ok && data.job_id) {
      if (albumExtractStep2) albumExtractStep2.hidden = true;
      if (albumExtractProgress) albumExtractProgress.hidden = false;
      if (albumExtractOpenGallery) albumExtractOpenGallery.hidden = true;
      if (btnAlbumExtractReset) btnAlbumExtractReset.hidden = true;
      if (albumExtractStepBadge) {
        albumExtractStepBadge.className = "badge badge-status-syncing";
        albumExtractStepBadge.textContent = "Running";
      }
      setExtractStepProgress(0);
      if (albumExtractJobMsg) albumExtractJobMsg.textContent = data.message || "Starting extraction job...";
      announceExtractStatus(data.message || "Album creation started.");
      pollExtractJob(data.job_id);
    } else if (res.status === 409) {
      showToast("Busy", data.error || "Another album job is already running.", "warning");
      btnAlbumExtractConfirm.disabled = false;
    } else {
      showToast("Apply Error", data.error || "Could not start extraction.", "danger");
      btnAlbumExtractConfirm.disabled = false;
    }
  } catch (_) {
    showToast("Error", "Could not reach album apply endpoint.", "danger");
    btnAlbumExtractConfirm.disabled = false;
  }
}

function resetExtractWizard() {
  stopJobPolling();
  lastExtractPreview = null;
  if (albumExtractStep2) albumExtractStep2.hidden = true;
  if (albumExtractProgress) albumExtractProgress.hidden = true;
  if (albumExtractForm) albumExtractForm.hidden = false;
  if (albumExtractStepBadge) {
    albumExtractStepBadge.className = "badge badge-info";
    albumExtractStepBadge.textContent = "Step 1 of 2";
  }
}

function setupPhotoAlbumsWidgets() {
  if (btnOverviewCreateAlbum) {
    btnOverviewCreateAlbum.addEventListener("click", () => {
      window.location.hash = "#/backups";
      window.requestAnimationFrame(() => {
        window.setTimeout(() => {
          if (photosAlbumExtractBox) {
            photosAlbumExtractBox.scrollIntoView({ behavior: "smooth", block: "start" });
          }
          if (albumExtractName && !albumExtractForm?.hidden) {
            albumExtractName.focus();
          }
        }, 80);
      });
    });
  }

  if (btnAlbumsSyncNow) {
    btnAlbumsSyncNow.addEventListener("click", handleAlbumsSyncNow);
  }
  if (albumsScheduleForm) {
    [albumsScheduleInterval, albumsScheduleEnabled].forEach((el) => {
      if (el) el.addEventListener("change", () => { albumsScheduleDirty = true; });
    });
    albumsScheduleForm.addEventListener("submit", handleSaveAlbumSchedule);
  }
  if (albumsCatalogSearch) {
    albumsCatalogSearch.addEventListener("input", () => renderAlbumCatalogTable());
  }

  if (albumExtractName) {
    albumExtractName.addEventListener("input", () => validateAlbumNameInput());
  }
  if (btnExtractModeDatetime) {
    btnExtractModeDatetime.addEventListener("click", () => setExtractTimeMode("datetime"));
  }
  if (btnExtractModeFilename) {
    btnExtractModeFilename.addEventListener("click", () => setExtractTimeMode("filename"));
  }
  if (albumExtractDateOnly) {
    albumExtractDateOnly.addEventListener("change", () => setDateOnlyInputMode(albumExtractDateOnly.checked));
  }
  if (albumExtractForm) {
    albumExtractForm.addEventListener("submit", handleExtractPreviewSubmit);
  }
  if (btnAlbumExtractBack) {
    btnAlbumExtractBack.addEventListener("click", () => {
      if (albumExtractStep2) albumExtractStep2.hidden = true;
      if (albumExtractForm) albumExtractForm.hidden = false;
      if (albumExtractStepBadge) {
        albumExtractStepBadge.className = "badge badge-info";
        albumExtractStepBadge.textContent = "Step 1 of 2";
      }
    });
  }
  if (btnAlbumExtractConfirm) {
    btnAlbumExtractConfirm.addEventListener("click", handleExtractConfirmApply);
  }
  if (btnAlbumExtractReset) {
    btnAlbumExtractReset.addEventListener("click", () => {
      resetExtractWizard();
      if (albumExtractName) {
        albumExtractName.value = "";
        validateAlbumNameInput();
        albumExtractName.focus();
      }
    });
  }
}

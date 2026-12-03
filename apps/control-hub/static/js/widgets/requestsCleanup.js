/**
 * Widget: request tracker and cleanup suggestions (media pipeline plan 9.7).
 * Reads /api/media/tracker and /api/media/cleanup while the Apps view is open.
 * Requests: each Seerr request's stage (waiting, searching, downloading, ready, upcoming), with
 * "Why isn't it downloading?" (the app's own search, never grabs) and Search now.
 * Cleanup: films and whole seasons watched on the TVs more than 30 days ago, with Delete
 * (after a confirmation; through Radarr/Sonarr into the recycle bin) and Keep.
 */

import { $, confirmAction, setCardSummary } from "../shared/dom.js";
import { state } from "../state.js";
import { ENDPOINTS } from "../config.js";
import { escapeHtml } from "../shared/formatters.js";
import { showToast } from "../shared/toast.js";

const panel = $("requests-cleanup-panel");
const body = $("requests-body");
const lists = $("requests-lists");
const btnRefresh = $("btn-requests-refresh");

const STAGE_TEXT = {
  downloading: "Downloading",
  searching: "Searching",
  waiting: "Waiting for approval",
  failed: "Failed",
  partly_ready: "Partly ready",
  upcoming: "Not out yet",
  ready: "Ready to watch",
  declined: "Declined",
};
const OPEN_STAGES = new Set(["downloading", "searching", "waiting", "failed", "partly_ready"]);

let inFlight = false;
let lastKey = "";
let tracker = null;
let cleanup = null;
const why = {};
const openSections = new Set(["requests"]);

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const gb = (v) => (typeof v === "number" ? `${v.toFixed(1)} GB` : "–");

function dayLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

function requestRow(r) {
  const facts = [`${r.requested_by}`, dayLabel(r.requested_at)].filter(Boolean).join(" · ");
  const progress = r.stage === "downloading" && typeof r.progress === "number" ? ` · ${r.progress}%` : "";
  const actions = [];
  if ((r.stage === "searching" || r.stage === "partly_ready") && r.app_id !== null && r.app_id !== undefined) {
    actions.push(`<button type="button" class="btn-secondary btn-insight" data-req="why" data-id="${escapeHtml(r.id)}"
      data-title="${escapeHtml(r.title)}" aria-label="${escapeHtml(`Why isn't it downloading: ${r.title}`)}">Why isn't it downloading?</button>`);
    actions.push(`<button type="button" class="btn-secondary btn-insight" data-req="search" data-kind="${escapeHtml(r.kind)}"
      data-app-id="${escapeHtml(r.app_id)}" ${r.seasons?.length ? `data-season="${escapeHtml(r.seasons[0])}"` : ""}
      data-title="${escapeHtml(r.title)}" aria-label="${escapeHtml(`Search now: ${r.title}`)}">Search now</button>`);
  }
  const w = why[r.id];
  let whyHtml = "";
  if (w === "loading") whyHtml = `<p class="doctor-note" role="status">Asking every indexer; this takes up to two minutes&hellip;</p>`;
  else if (w) {
    const reasons = (w.reasons || []).map((x) => `<li>${escapeHtml(x.reason)} (${escapeHtml(x.count)})</li>`).join("");
    whyHtml = `<div class="request-why" role="status"><p class="doctor-note">${escapeHtml(w.summary)}</p>
      ${reasons ? `<ul class="request-reasons">${reasons}</ul>` : ""}</div>`;
  }
  return `<li class="insight-row"><div class="insight-main">
      <span class="insight-title">${escapeHtml(r.title)} <span class="badge request-stage stage-${escapeHtml(r.stage)}">${escapeHtml(STAGE_TEXT[r.stage] || r.stage)}${escapeHtml(progress)}</span></span>
      <span class="doctor-note">${escapeHtml(r.detail)}</span>
      <span class="doctor-note">Requested by ${escapeHtml(facts)}</span>${whyHtml}</div>
    ${actions.length ? `<div class="insight-actions">${actions.join("")}</div>` : ""}</li>`;
}

function cleanupRow(r) {
  const facts = `${gb(r.size_gb)}${r.files > 1 ? ` · ${plural(r.files, "file")}` : ""} · last watched ${r.watched_on || ""} (${plural(r.watched_days, "day")} ago)`;
  return `<li class="insight-row"><div class="insight-main"><span class="insight-title">${escapeHtml(r.title)}</span>
      <span class="doctor-note">${escapeHtml(facts)}</span></div>
    <div class="insight-actions">
      <button type="button" class="btn-secondary btn-insight" data-clean="delete" data-kind="${escapeHtml(r.kind)}" data-id="${escapeHtml(r.id)}"
        ${r.season !== null && r.season !== undefined ? `data-season="${escapeHtml(r.season)}"` : ""} data-title="${escapeHtml(r.title)}"
        data-size="${escapeHtml(r.size_gb)}" data-files="${escapeHtml(r.files)}" aria-label="${escapeHtml(`Delete: ${r.title}`)}">Delete&hellip;</button>
      <button type="button" class="btn-secondary btn-insight" data-clean="keep" data-kind="${escapeHtml(r.kind)}" data-id="${escapeHtml(r.id)}"
        data-title="${escapeHtml(r.title)}" aria-label="${escapeHtml(`Keep: ${r.title}`)}">Keep</button>
    </div></li>`;
}

function section(id, title, inner, note = "") {
  const open = openSections.has(id) ? " open" : "";
  return `<details class="profiles-details insight-section" data-section="${id}"${open}>
    <summary>${escapeHtml(title)}</summary>
    ${note ? `<p class="doctor-note">${escapeHtml(note)}</p>` : ""}
    ${inner ? `<ul class="profiles-list insight-list">${inner}</ul>` : '<p class="doctor-note">Nothing here.</p>'}
  </details>`;
}

function binNote() {
  const bins = Object.values(cleanup?.recycle_bins || {});
  if (!bins.length) return "";
  if (bins.every((b) => b.path && b.days)) return `Deleted files go to the recycle bin and are removed after ${bins[0].days} days.`;
  if (bins.some((b) => b.path === "")) return "No recycle bin is set in Radarr or Sonarr: deleted files are gone at once.";
  return "";
}

function render() {
  if (!panel || !body || !lists) return;
  const key = JSON.stringify([tracker, cleanup, why, [...openSections]]);
  if (key === lastKey) return;
  lastKey = key;
  const haveTracker = tracker && tracker.configured;
  const haveCleanup = cleanup && cleanup.configured;
  if (!haveTracker && !haveCleanup) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const items = tracker?.items || [];
  const open = items.filter((r) => OPEN_STAGES.has(r.stage));
  const searching = items.filter((r) => r.stage === "searching").length;
  const downloading = items.filter((r) => r.stage === "downloading").length;
  body.innerHTML = `
    <dl class="doctor-stats">
      <div><dt>Open requests</dt><dd>${escapeHtml(open.length)}</dd></div>
      <div><dt>Downloading</dt><dd>${escapeHtml(downloading)}</dd></div>
      <div><dt>Still searching</dt><dd>${escapeHtml(searching)}</dd></div>
      <div><dt>Watched, can go</dt><dd>${haveCleanup ? gb(cleanup.total_gb) : "–"}</dd></div>
    </dl>
    ${[...(tracker?.errors || []), ...(cleanup?.errors || [])].map((e) => `<div class="inline-callout is-warning">${escapeHtml(e)}</div>`).join("")}`;
  const cleanupItems = cleanup?.items || [];
  lists.innerHTML = [
    haveTracker ? section("requests", `Requests (${open.length} open)`, items.map(requestRow).join(""),
      "Seerr requests still on their way, and the ones that became ready this week.") : "",
    haveCleanup ? section("cleanup", `Watched and can go (${cleanupItems.length})`, cleanupItems.map(cleanupRow).join(""),
      `Films and whole seasons played to the end on the TVs more than ${cleanup.min_days} days ago, from Nova's resume files. Titles tagged keep are never listed. ${binNote()}`) : "",
  ].join("");
  setCardSummary("requests-cleanup-panel",
    `${plural(open.length, "open request")} · ${haveCleanup ? `${gb(cleanup.total_gb)} watched and can go` : "cleanup unavailable"}`);
}

export async function fetchRequestsCleanup(force = false, refresh = false) {
  if (state.authRole === "family") return true;
  if (!force && state.activeView !== "apps") return true;
  if (inFlight) return true;
  inFlight = true;
  try {
    const q = refresh ? "?refresh=1" : "";
    const [a, b] = await Promise.allSettled([fetch(`${ENDPOINTS.mediaTracker}${q}`), fetch(`${ENDPOINTS.mediaCleanup}${q}`)]);
    if (a.status === "fulfilled" && a.value.ok) tracker = await a.value.json();
    if (b.status === "fulfilled" && b.value.ok) cleanup = await b.value.json();
    render();
    return true;
  } catch (_) {
    return false;
  } finally {
    inFlight = false;
  }
}

async function post(url, payload, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast("Not done", data.error || "The request was rejected.", "warning");
      return null;
    }
    return data;
  } catch (_) {
    showToast("Not done", "Could not reach the Control Hub.", "danger");
    return null;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function onAction(btn) {
  const title = btn.dataset.title || "";
  if (btn.dataset.req === "why") {
    const id = Number(btn.dataset.id);
    why[id] = "loading";
    render();
    const data = await post(ENDPOINTS.mediaTrackerWhy(id), {}, null);
    if (data) why[id] = data;
    else delete why[id];
    render();
    return;
  }
  if (btn.dataset.req === "search") {
    const payload = { kind: btn.dataset.kind, id: Number(btn.dataset.appId) };
    if (btn.dataset.season !== undefined) payload.season = Number(btn.dataset.season);
    const data = await post(ENDPOINTS.mediaInsightsSearch, payload, btn);
    if (data) showToast("Searching", `${data.app === "radarr" ? "Radarr" : "Sonarr"} is searching for ${title}.`, "info");
    return;
  }
  const payload = { kind: btn.dataset.kind, id: Number(btn.dataset.id) };
  if (btn.dataset.clean === "delete") {
    if (btn.dataset.season !== undefined) payload.season = Number(btn.dataset.season);
    const app = btn.dataset.kind === "movie" ? "Radarr" : "Sonarr";
    const files = Number(btn.dataset.files || 1);
    const ok = await confirmAction({
      title: `Delete ${title}?`,
      message: `${app} stops monitoring it, so it is not downloaded again, and deletes ${plural(files, "file")} (${gb(Number(btn.dataset.size))}). ${binNote()}`,
      confirmLabel: "Delete",
      danger: true,
      triggerEl: btn,
    });
    if (!ok) return;
    const data = await post(ENDPOINTS.mediaCleanupDelete, payload, btn);
    if (data) {
      showToast("Deleted", data.message, "success");
      fetchRequestsCleanup(true);
    }
    return;
  }
  if (btn.dataset.clean === "keep") {
    const data = await post(ENDPOINTS.mediaCleanupKeep, payload, btn);
    if (data) {
      showToast("Kept", `${title}: ${data.message}`, "success");
      fetchRequestsCleanup(true);
    }
  }
}

export function setupRequestsCleanup() {
  if (btnRefresh) {
    btnRefresh.addEventListener("click", async () => {
      btnRefresh.disabled = true;
      await fetchRequestsCleanup(true, true);
      btnRefresh.disabled = false;
    });
  }
  if (lists) {
    lists.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-req], button[data-clean]");
      if (btn) onAction(btn);
    });
    lists.addEventListener("toggle", (e) => {
      const d = e.target.closest("details[data-section]");
      if (!d) return;
      if (d.open) openSections.add(d.dataset.section);
      else openSections.delete(d.dataset.section);
    }, true);
  }
  window.addEventListener("hashchange", () => {
    const view = (window.location.hash || "").replace(/^#\/?/, "").split("?")[0].toLowerCase();
    if (view === "apps") fetchRequestsCleanup(true);
  });
}

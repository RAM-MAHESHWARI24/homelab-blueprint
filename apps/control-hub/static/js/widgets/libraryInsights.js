/**
 * Widget: Library insights and indexer scoreboard (media pipeline plan 9.4).
 * Reads /api/media/insights and /api/media/indexers/scoreboard while the Apps view is open
 * (the hub caches both for 30 minutes). Shows dual-audio coverage, space a compact copy
 * would free, the compact job's progress, files in the wrong language, starved encodes,
 * files the TVs may not play, the disk forecast, and each indexer's track record.
 * Actions: search for a better copy, find a compact version now, never / allow compact,
 * and apply a suggested Prowlarr priority (after a confirmation).
 */

import { $, confirmAction, setCardSummary } from "../shared/dom.js";
import { state } from "../state.js";
import { ENDPOINTS } from "../config.js";
import { escapeHtml } from "../shared/formatters.js";
import { showToast } from "../shared/toast.js";

const panel = $("library-insights-panel");
const body = $("insights-body");
const lists = $("insights-lists");
const btnRefresh = $("btn-insights-refresh");

let inFlight = false;
let lastKey = "";
let insights = null;
let board = null;
const openSections = new Set();

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const gb = (v) => (typeof v === "number" ? `${v.toFixed(1)} GB` : "–");

function dateLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function both(key) {
  const m = (insights?.movies || {})[key] || [];
  const s = (insights?.series || {})[key] || [];
  return [...m, ...s];
}

function searchButton(row, label = "Search for a better copy") {
  return `<button type="button" class="btn-secondary btn-insight" data-insight="search" data-kind="${escapeHtml(row.kind)}"
    data-id="${escapeHtml(row.id)}" ${row.season !== undefined ? `data-season="${escapeHtml(row.season)}"` : ""}
    data-title="${escapeHtml(row.title)}" aria-label="${escapeHtml(`${label}: ${row.title}`)}">${escapeHtml(label)}</button>`;
}

function compactProgress(row) {
  const c = row.compact || {};
  if (row.kept) return "Never compacted (tagged keep)";
  if (c.downloading) return "Compact copy downloading";
  const requested = (insights?.compact_requests || {})[row.key];
  if (requested) return "Requested: searched on the next hourly run";
  if (c.last_result) return `${c.last_result}${c.last_search ? ` · ${dateLabel(c.last_search)}` : ""}`;
  return "Not searched yet";
}

function oversizedRow(row) {
  const facts = `${gb(row.size_gb)} · ${row.mb_per_min ?? "–"} MB/min · saves about ${gb(row.saving_gb)}`;
  let actions;
  if (row.kind === "series") {
    actions = row.kept
      ? `<button type="button" class="btn-secondary btn-insight" data-insight="allow" data-series="${escapeHtml(row.id)}"
           data-title="${escapeHtml(row.title)}" aria-label="${escapeHtml(`Allow compact replacement: ${row.title}`)}">Allow compact</button>`
      : `<button type="button" class="btn-secondary btn-insight" data-insight="next" data-series="${escapeHtml(row.id)}"
           data-season="${escapeHtml(row.season)}" data-title="${escapeHtml(row.title)}"
           aria-label="${escapeHtml(`Find a compact version now: ${row.title}`)}">Find compact version now</button>
         <button type="button" class="btn-secondary btn-insight" data-insight="never" data-series="${escapeHtml(row.id)}"
           data-title="${escapeHtml(row.title)}" aria-label="${escapeHtml(`Never compact: ${row.title}`)}">Never compact</button>`;
  } else {
    actions = searchButton(row, "Search for a compact copy");
  }
  const progress = row.kind === "series" ? `<p class="doctor-note">${escapeHtml(compactProgress(row))}</p>`
    : `<p class="doctor-note">${row.kept ? "Tagged keep in Radarr" : "Radarr replaces it when a compact HEVC release scores higher"}</p>`;
  return `<li class="insight-row"><div class="insight-main"><span class="insight-title">${escapeHtml(row.title)}</span>
    <span class="doctor-note font-mono">${escapeHtml(facts)}</span>${progress}</div>
    <div class="insight-actions">${actions}</div></li>`;
}

function diskFree(fc) {
  if (fc.free_gb === null || fc.free_gb === undefined) return "–";
  const left = fc.downloads_left_gb;
  return left ? `${gb(fc.free_gb)} (${gb(fc.free_after_downloads_gb)} after ${gb(left)} of downloads)` : gb(fc.free_gb);
}

function lowDetail(r) {
  const parts = [];
  if (r.reason) parts.push(r.reason);
  if (r.minimum) parts.push(`${r.mb_per_min ?? "–"} MB/min, below the ${r.minimum} MB/min minimum for ${r.quality}`);
  if (!parts.length) parts.push(`${r.mb_per_min ?? "–"} MB/min`);
  if (r.affected && r.kind === "series") parts.push(plural(r.affected, "episode"));
  return parts.join(" · ");
}

function issueRow(row, detail) {
  return `<li class="insight-row"><div class="insight-main"><span class="insight-title">${escapeHtml(row.title)}</span>
    <span class="doctor-note">${escapeHtml(detail)}</span></div>
    <div class="insight-actions">${searchButton(row)}</div></li>`;
}

function section(id, title, count, inner, note = "") {
  const open = openSections.has(id) ? " open" : "";
  return `<details class="profiles-details insight-section" data-section="${id}"${open}>
    <summary>${escapeHtml(title)} (${count})</summary>
    ${note ? `<p class="doctor-note">${escapeHtml(note)}</p>` : ""}
    ${count ? `<ul class="profiles-list insight-list">${inner}</ul>` : '<p class="doctor-note">Nothing here.</p>'}
  </details>`;
}

function scoreboardSection() {
  if (!board || !board.configured) return "";
  const rows = (board.indexers || []).map((r) => {
    const rate = r.import_rate === null || r.import_rate === undefined ? "no finished grabs" : `${r.imported} of ${r.finished} imported (${r.import_rate}%)`;
    const parts = [`${plural(r.grabs, "grab")}`, rate];
    if (r.dead_on_arrival) parts.push(`${r.dead_on_arrival} replaced by the Doctor`);
    if (r.median_hours_to_import !== null && r.median_hours_to_import !== undefined) parts.push(`median ${r.median_hours_to_import} h to import`);
    const prio = r.priority !== null && r.priority !== undefined ? `priority ${r.priority}` : "not in Prowlarr";
    const failing = r.failing ? `<span class="badge badge-status-error">Paused by Prowlarr</span>` : "";
    const off = r.enabled === false ? `<span class="badge">Disabled</span>` : "";
    return `<li class="insight-row"><div class="insight-main"><span class="insight-title">${escapeHtml(r.indexer)}
      <span class="badge">${escapeHtml(prio)}</span>${failing}${off}</span>
      <span class="doctor-note">${escapeHtml(parts.join(" · "))}</span></div></li>`;
  }).join("");
  const suggestions = (board.suggestions || []).map((s) => `
    <li class="insight-row"><div class="insight-main"><span class="insight-title">${escapeHtml(s.indexer)}: priority ${escapeHtml(s.current)} → ${escapeHtml(s.suggested)}</span>
      <span class="doctor-note">${escapeHtml(s.reason)}</span></div>
      <div class="insight-actions"><button type="button" class="btn-secondary btn-insight" data-insight="priority"
        data-indexer-id="${escapeHtml(s.prowlarr_id)}" data-priority="${escapeHtml(s.suggested)}" data-current="${escapeHtml(s.current)}"
        data-title="${escapeHtml(s.indexer)}" ${board.can_edit ? "" : "disabled"}
        aria-label="${escapeHtml(`Set ${s.indexer} to priority ${s.suggested}`)}">Apply</button></div></li>`).join("");
  const open = openSections.has("indexers") ? " open" : "";
  return `<details class="profiles-details insight-section" data-section="indexers"${open}>
    <summary>Indexer scoreboard (last ${escapeHtml(board.window_days || 30)} days)</summary>
    <p class="doctor-note">In Prowlarr a lower priority number is tried first. Suggestions reorder indexers with at least
      ${escapeHtml(board.min_finished || 5)} finished grabs by how many of them imported; Prowlarr then syncs the change to Radarr and Sonarr.</p>
    ${board.prowlarr_error ? `<div class="inline-callout is-warning">Prowlarr: ${escapeHtml(board.prowlarr_error)}</div>` : ""}
    ${suggestions ? `<h3 class="doctor-subhead">Suggested priorities</h3><ul class="profiles-list insight-list">${suggestions}</ul>` : ""}
    <ul class="profiles-list insight-list">${rows || '<li class="doctor-note">No indexers found.</li>'}</ul>
  </details>`;
}

function render() {
  if (!panel || !body || !lists) return;
  const key = JSON.stringify([insights, board, [...openSections]]);
  if (key === lastKey) return;
  lastKey = key;
  if (!insights || !insights.configured) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const cov = (insights.movies || {}).coverage || {};
  const space = insights.space || {};
  const fc = insights.disk_forecast || {};
  const forecast = fc.ready && fc.days_until_full !== null && fc.days_until_full !== undefined
    ? `about ${Math.round(fc.days_until_full)} days` : (fc.ready ? "not filling" : "collecting data");
  const covText = cov.percent === null || cov.percent === undefined ? "–" : `${cov.percent}%`;
  body.innerHTML = `
    <dl class="doctor-stats">
      <div><dt>Dual audio${cov.language ? ` (${escapeHtml(cov.language)})` : ""}</dt><dd>${escapeHtml(covText)}</dd></div>
      <div><dt>Space to reclaim</dt><dd>${gb(space.reclaimable_gb)}</dd></div>
      <div><dt>Saved by compact copies</dt><dd>${gb(space.saved_gb)}</dd></div>
      <div><dt>Media disk free</dt><dd>${escapeHtml(diskFree(fc))}</dd></div>
      <div><dt>Media disk full in</dt><dd>${escapeHtml(forecast)}</dd></div>
    </dl>
    <p class="doctor-note">${cov.eligible ? escapeHtml(`${cov.with_both} of ${cov.eligible - (cov.untagged || 0)} films in another language also have ${cov.language} audio${cov.untagged ? ` (${cov.untagged} with untagged audio not counted)` : ""}. `) : ""}${space.job_state ? escapeHtml(`Compact job: ${space.job_state}${space.job_mode === "watch-only" ? " (watch-only)" : ""}.`) : ""}</p>
    ${(insights.errors || []).map((e) => `<div class="inline-callout is-warning">${escapeHtml(e)}</div>`).join("")}`;
  const oversized = both("oversized");
  const wrong = both("wrong_language");
  const low = both("low_bitrate");
  const tv = both("tv_incompatible");
  const candidates = (insights.movies || {}).upgrade_candidates || [];
  const candTotal = (insights.movies || {}).upgrade_candidates_total || 0;
  lists.innerHTML = [
    section("space", "Oversized titles", oversized.length, oversized.map(oversizedRow).join(""),
      "Titles on the compact profile above 55 MB/min (films) or 30 MB/min (TV). The old files are deleted only after the compact copy imports."),
    section("dual", `No ${cov.language || "second-language"} audio yet`, candTotal,
      candidates.map((r) => issueRow(r, `Audio: ${r.audio}`)).join(""),
      candTotal > candidates.length ? `Showing ${candidates.length} of ${candTotal}.` : ""),
    section("language", "Wrong language", wrong.length,
      wrong.map((r) => issueRow(r, `Audio: ${r.audio}; original language ${r.original || "unknown"}${r.affected ? ` · ${plural(r.affected, "episode")}` : ""}`)).join("")),
    section("bitrate", "Low picture quality", low.length, low.map((r) => issueRow(r, lowDetail(r))).join(""),
      "Dark scenes break into blocks below these bitrates. 10-bit HEVC needs the least; 8-bit x264 the most. Sizes are in GB (1 GB = 1,000,000,000 bytes), as drives are labelled."),
    section("tv", "May not play on the TVs", tv.length, tv.map((r) => issueRow(r, r.reason)).join("")),
    scoreboardSection(),
  ].join("");
  setCardSummary("library-insights-panel",
    `${covText} dual audio · ${gb(space.reclaimable_gb)} to reclaim · ${plural(wrong.length + low.length + tv.length, "file issue")}`);
}

export async function fetchLibraryInsights(force = false, refresh = false) {
  if (state.authRole === "family") return true;
  if (!force && state.activeView !== "apps") return true;
  if (inFlight) return true;
  inFlight = true;
  try {
    const [a, b] = await Promise.allSettled([
      fetch(refresh ? `${ENDPOINTS.mediaInsights}?refresh=1` : ENDPOINTS.mediaInsights),
      fetch(ENDPOINTS.mediaIndexerScoreboard),
    ]);
    if (a.status === "fulfilled" && a.value.ok) insights = await a.value.json();
    if (b.status === "fulfilled" && b.value.ok) board = await b.value.json();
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
  const kind = btn.dataset.insight;
  const title = btn.dataset.title || "";
  if (kind === "search") {
    const payload = { kind: btn.dataset.kind, id: Number(btn.dataset.id) };
    if (btn.dataset.season !== undefined) payload.season = Number(btn.dataset.season);
    const data = await post(ENDPOINTS.mediaInsightsSearch, payload, btn);
    if (data) showToast("Searching", `${data.app === "radarr" ? "Radarr" : "Sonarr"} is searching for ${title}. Its profile decides whether a release replaces the file.`, "info");
    return;
  }
  if (kind === "next" || kind === "never" || kind === "allow") {
    if (kind === "never") {
      const ok = await confirmAction({
        title: `Never compact ${title.replace(/ S\d+$/, "")}?`,
        message: "The series gets Sonarr's keep tag. The compact job and the Download Doctor leave tagged titles alone. You can allow it again here.",
        confirmLabel: "Never compact",
        triggerEl: btn,
      });
      if (!ok) return;
    }
    const payload = { action: kind, series_id: Number(btn.dataset.series) };
    if (kind === "next") payload.season = Number(btn.dataset.season);
    const data = await post(ENDPOINTS.mediaInsightsCompact, payload, btn);
    if (data) {
      showToast("Saved", kind === "next" ? data.message : `${title}: ${kind === "never" ? "tagged keep" : "keep tag removed"}.`, "success");
      fetchLibraryInsights(true, kind !== "next");
    }
    return;
  }
  if (kind === "priority") {
    const ok = await confirmAction({
      title: `Change ${title}'s priority?`,
      message: `Prowlarr priority ${btn.dataset.current} becomes ${btn.dataset.priority}. A lower number is tried first; Prowlarr syncs it to Radarr and Sonarr.`,
      confirmLabel: "Change priority",
      triggerEl: btn,
    });
    if (!ok) return;
    const data = await post(ENDPOINTS.mediaIndexerPriority(btn.dataset.indexerId), { priority: Number(btn.dataset.priority) }, btn);
    if (data) {
      showToast("Priority changed", `${data.indexer}: ${data.before} → ${data.priority}.`, "success");
      fetchLibraryInsights(true);
    }
  }
}

export function setupLibraryInsights() {
  if (btnRefresh) {
    btnRefresh.addEventListener("click", async () => {
      btnRefresh.disabled = true;
      await fetchLibraryInsights(true, true);
      btnRefresh.disabled = false;
    });
  }
  if (lists) {
    lists.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-insight]");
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
    if (view === "apps") fetchLibraryInsights(true);
  });
}

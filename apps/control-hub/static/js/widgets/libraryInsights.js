/**
 * Widget: Library insights and indexer scoreboard (media pipeline plan 9.4).
 * Reads /api/media/insights and /api/media/indexers/scoreboard while the Apps view is open
 * (the hub caches both for 30 minutes). Shows dual-audio coverage, space a compact copy
 * would free, the compact job's progress, files in the wrong language, starved encodes,
 * files the TVs may not play, the disk forecast, and each indexer's track record.
 * Actions: search for a better copy, choose a better copy (ranked candidates from the app's own
 * search; the Download Doctor grabs, imports and checks the one chosen), find a compact version
 * now, never / allow compact, Retry a blocklisted release, and apply a suggested Prowlarr
 * priority (after a confirmation).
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
let blocklist = null;
let betterStatus = {};
const openSections = new Set();
const results = new Map();     // request key -> ranked candidates from the last search
const searching = new Set();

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

const keyOf = (row) => (row.kind === "movie" ? `radarr:${row.id}` : `sonarr:${row.id}:${row.season}`);

function chooseButton(row) {
  const busy = searching.has(keyOf(row));
  return `<button type="button" class="btn-secondary btn-insight" data-insight="choose" data-kind="${escapeHtml(row.kind)}"
    data-id="${escapeHtml(row.id)}" ${row.season !== undefined ? `data-season="${escapeHtml(row.season)}"` : ""}
    data-title="${escapeHtml(row.title)}" aria-label="${escapeHtml(`Choose a better copy: ${row.title}`)}"
    ${busy ? 'disabled aria-busy="true"' : ""}>${busy ? "Searching…" : "Choose a better copy"}</button>`;
}

const STATE_LABEL = { waiting: "Waiting for the Download Doctor", working: "Downloading", done: "Done", failed: "Failed", note: "" };

function chosenLine(key, release = null) {
  const s = betterStatus[key];
  if (!s || (release && s.release !== release)) return "";
  const label = STATE_LABEL[s.state] || "";
  const text = release ? `Retry: ${label ? `${label}. ` : ""}${s.detail || ""}`
    : `Chosen copy ${s.release || ""}: ${label ? `${label}. ` : ""}${s.state === "waiting" ? "" : s.detail || ""}`;
  return `<p class="doctor-note better-state is-${escapeHtml(s.state)}">${escapeHtml(text)}</p>`;
}

function candidateFacts(c, language) {
  const parts = [`${c.tier} ${c.codec}`, `${c.size_gb.toFixed(1)} GB (${c.gb_per_hour ?? "–"} GB/h)`, plural(c.seeders, "seeder")];
  if (c.has_language && language) parts.push(`${language} audio`);
  return parts.join(" · ");
}

function nowFacts(now) {
  if (!now) return "Nothing on disk yet.";
  const rate = now.video_mbps === null || now.video_mbps === undefined ? "" : ` · picture about ${now.video_mbps.toFixed(1)} Mbps`;
  return `Now: ${now.resolution || "?"} ${now.codec}${rate} · ${now.size_gb.toFixed(1)} GB (${now.gb_per_hour} GB/h).`;
}

function candidatesBlock(row) {
  const key = keyOf(row);
  const d = results.get(key);
  if (!d) return "";
  const items = d.candidates.map((c) => `<li class="insight-row better-row"><div class="insight-main">
      <span class="insight-title">${c.best ? '<span class="badge badge-status-synced">Best value</span> ' : ""}${escapeHtml(c.title)}</span>
      <span class="doctor-note font-mono">${escapeHtml(candidateFacts(c, d.language))}</span>
      ${c.notes.length ? `<span class="doctor-note">${escapeHtml(c.notes.join(" · "))}</span>` : ""}</div>
      <div class="insight-actions">${c.choosable ? `<button type="button" class="btn-secondary btn-insight" data-insight="use"
        data-key="${escapeHtml(key)}" data-token="${escapeHtml(c.token)}" data-title="${escapeHtml(d.title)}"
        data-release="${escapeHtml(c.title)}" aria-label="${escapeHtml(`Use this copy for ${d.title}: ${c.title}`)}">Use this copy</button>` : ""}</div></li>`).join("");
  return `<div class="better-copy" role="group" aria-label="${escapeHtml(`Copies of ${d.title}`)}">
    <p class="doctor-note">${escapeHtml(nowFacts(d.now))} ${escapeHtml(`${d.searched} results; ${d.total} hold the whole ${row.kind === "movie" ? "film" : "season"}${d.total > d.candidates.length ? `, best ${d.candidates.length} shown` : ""}. Ranked by a clean picture, ${d.language ? `${d.language} audio, ` : ""}seeders, then the smallest size per hour.`)}</p>
    ${items ? `<ol class="profiles-list insight-list">${items}</ol>` : '<p class="doctor-note">No release holds it.</p>'}
    <button type="button" class="btn-secondary btn-insight" data-insight="hide" data-key="${escapeHtml(key)}"
      aria-label="${escapeHtml(`Hide the copies of ${d.title}`)}">Hide copies</button></div>`;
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
    <span class="doctor-note font-mono">${escapeHtml(facts)}</span>${progress}${chosenLine(keyOf(row))}</div>
    <div class="insight-actions">${actions}${chooseButton(row)}</div>${candidatesBlock(row)}</li>`;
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
    <span class="doctor-note">${escapeHtml(detail)}</span>${chosenLine(keyOf(row))}</div>
    <div class="insight-actions">${searchButton(row)}${chooseButton(row)}</div>${candidatesBlock(row)}</li>`;
}

function blocklistSection() {
  if (!blocklist || !blocklist.configured) return "";
  const items = blocklist.items || [];
  const rows = items.map((r) => `<li class="insight-row"><div class="insight-main">
      <span class="insight-title">${escapeHtml(r.title)}</span>
      <span class="doctor-note font-mono">${escapeHtml(r.release)}</span>
      <span class="doctor-note">${escapeHtml([r.message, dateLabel(r.date), r.indexer].filter(Boolean).join(" · "))}</span>
      ${chosenLine(r.key, r.release)}</div>
      <div class="insight-actions"><button type="button" class="btn-secondary btn-insight" data-insight="retry"
        data-app="${escapeHtml(r.app)}" data-id="${escapeHtml(r.id)}" data-title="${escapeHtml(r.title)}" data-release="${escapeHtml(r.release)}"
        aria-label="${escapeHtml(`Retry ${r.release}`)}">Retry</button></div></li>`).join("");
  const errors = (blocklist.errors || []).map((e) => `<div class="inline-callout is-warning">${escapeHtml(e)}</div>`).join("");
  return section("blocklist", "Blocklist", items.length, rows,
    "Releases Radarr and Sonarr will not grab again, newest first. Retry removes the entry; the Download Doctor then grabs that release, imports it and checks the files.") + errors;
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
  const key = JSON.stringify([insights, board, blocklist, betterStatus, [...results], [...searching], [...openSections]]);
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
    blocklistSection(),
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
    const [a, b, c, d] = await Promise.allSettled([
      fetch(refresh ? `${ENDPOINTS.mediaInsights}?refresh=1` : ENDPOINTS.mediaInsights),
      fetch(ENDPOINTS.mediaIndexerScoreboard),
      fetch(refresh ? `${ENDPOINTS.mediaBlocklist}?refresh=1` : ENDPOINTS.mediaBlocklist),
      fetch(ENDPOINTS.mediaBetterStatus),
    ]);
    if (a.status === "fulfilled" && a.value.ok) insights = await a.value.json();
    if (b.status === "fulfilled" && b.value.ok) board = await b.value.json();
    if (c.status === "fulfilled" && c.value.ok) blocklist = await c.value.json();
    if (d.status === "fulfilled" && d.value.ok) betterStatus = (await d.value.json()).items || {};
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

async function chooseAction(btn) {
  const kind = btn.dataset.insight;
  const title = btn.dataset.title || "";
  if (kind === "choose") {
    const payload = { kind: btn.dataset.kind, id: Number(btn.dataset.id) };
    if (btn.dataset.season !== undefined) payload.season = Number(btn.dataset.season);
    const key = payload.kind === "movie" ? `radarr:${payload.id}` : `sonarr:${payload.id}:${payload.season}`;
    searching.add(key);
    render();
    showToast("Searching", `Asking every indexer for ${title}. This can take a few minutes; nothing is downloaded.`, "info");
    const data = await post(ENDPOINTS.mediaBetterSearch, payload, null);
    searching.delete(key);
    if (data) results.set(key, data);
    render();
    return;
  }
  if (kind === "hide") {
    results.delete(btn.dataset.key);
    render();
    return;
  }
  if (kind === "use") {
    const ok = await confirmAction({
      title: `Replace ${title} with this copy?`,
      message: `${btn.dataset.release}. The Download Doctor grabs it on its next run (within the hour), imports it over the current file and checks it. The old file goes to the recycle bin for 7 days.`,
      confirmLabel: "Use this copy",
      triggerEl: btn,
    });
    if (!ok) return;
    const data = await post(ENDPOINTS.mediaBetterChoose, { key: btn.dataset.key, token: btn.dataset.token }, btn);
    if (data) {
      showToast("Chosen", data.message, "success");
      results.delete(btn.dataset.key);
      fetchLibraryInsights(true);
    }
    return;
  }
  if (kind === "retry") {
    const ok = await confirmAction({
      title: `Retry this release for ${title}?`,
      message: `${btn.dataset.release}. The blocklist entry is removed, and on its next run (within the hour) the Download Doctor grabs the release, imports it and checks the files.`,
      confirmLabel: "Retry",
      triggerEl: btn,
    });
    if (!ok) return;
    const data = await post(ENDPOINTS.mediaBlocklistRetry, { app: btn.dataset.app, id: Number(btn.dataset.id) }, btn);
    if (data) {
      showToast("Retry saved", data.message, "success");
      fetchLibraryInsights(true, true);
    }
  }
}

async function onAction(btn) {
  const kind = btn.dataset.insight;
  const title = btn.dataset.title || "";
  if (["choose", "hide", "use", "retry"].includes(kind)) {
    await chooseAction(btn);
    return;
  }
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

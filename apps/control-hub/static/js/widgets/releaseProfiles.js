/**
 * Widget: Release profiles card and the per-title "1080p Family" switch (media pipeline plan 9.3).
 * Polls /api/media/profiles while the Apps view is open: pack version, the wizard's choices,
 * drift the pack fixes (Re-apply) and drift that needs a manual step, with that step named.
 * The preferences form saves through PUT /api/media/profiles/preferences (then the pack is
 * re-applied); the titles list moves movies and series between 1080p Compact and 1080p Family.
 * `familySwitch()` is also used by the Current Downloads rows and the wanted list.
 */

import { $, confirmAction, setCardSummary } from "../shared/dom.js";
import { state } from "../state.js";
import { ENDPOINTS } from "../config.js";
import { escapeHtml } from "../shared/formatters.js";
import { showToast } from "../shared/toast.js";

const panel = $("release-profiles-panel");
const body = $("profiles-body");
const pill = $("profiles-state-pill");
const btnCheck = $("btn-profiles-check");
const btnApply = $("btn-profiles-apply");
const form = $("profiles-prefs-form");
const prefsNote = $("profiles-prefs-note");
const titlesList = $("profiles-titles-list");
const titlesSummary = $("profiles-titles-summary");
const titlesDetails = $("profiles-titles-details");
const searchForm = $("profiles-title-search");
const searchInput = $("profiles-title-query");

const SETTINGS_LABELS = {
  "while-it-helps": "seed while it helps",
  off: "off",
  replace: "replace automatically",
};
const APP_NAMES = { radarr: "Radarr", sonarr: "Sonarr", prowlarr: "Prowlarr", qbittorrent: "qBittorrent" };

let lastKey = "";
let inFlight = false;
let formFilledFrom = "";
let wasRunning = false;

function dateLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** Names of the pack's profiles ({compact, family}) and whether Family exists (needs a language). */
function packProfiles() {
  const rp = state.releaseProfiles || {};
  const names = rp.profiles || { compact: "1080p Compact", family: "1080p Family" };
  const language = ((rp.status || {}).settings || {}).language_name || "";
  return { names, familyAvailable: Boolean(rp.configured && language) };
}

function stateInfo(data) {
  const s = data.status || {};
  if (data.running) {
    return { text: data.running.action === "apply" ? "Applying…" : "Checking…", cls: "badge-status-syncing" };
  }
  if ((s.settings || {}).enabled === false) return { text: "Switched off", cls: "badge-status-unknown" };
  if (s.check_ok === false && !s.changes?.length && !s.findings?.length) return { text: "Check failed", cls: "badge-status-error" };
  if (s.in_sync) return { text: "In sync", cls: "badge-status-synced" };
  return { text: "Drift found", cls: "badge-status-pending" };
}

function summaryText(data) {
  const s = data.status || {};
  if ((s.settings || {}).enabled === false) return "Switched off (MEDIA_PROFILES=off): another tool manages the profiles";
  const changes = (s.changes || []).length;
  const findings = (s.findings || []).length;
  const checked = s.checked_at ? ` · checked ${dateLabel(s.checked_at)}` : "";
  if (s.in_sync) return `In sync with pack v${s.pack_version ?? "?"}${checked}`;
  const parts = [];
  if (changes) parts.push(`${changes} setting${changes === 1 ? "" : "s"} to re-apply`);
  if (findings) parts.push(`${findings} manual step${findings === 1 ? "" : "s"}`);
  return `${parts.join(" · ") || "Last check could not reach the apps"}${checked}`;
}

function renderBody(data) {
  const s = data.status || {};
  const st = s.settings || {};
  const last = s.last_apply || null;
  const parts = [];
  parts.push(`
    <dl class="doctor-stats">
      <div><dt>Pack version</dt><dd class="font-mono">${escapeHtml(s.pack_version ?? "–")}</dd></div>
      <div><dt>Second language</dt><dd>${escapeHtml(st.language_name || "None")}</dd></div>
      <div><dt>Default profile</dt><dd>${escapeHtml(st.default_profile_name || "–")}</dd></div>
      <div><dt>Last re-apply</dt><dd>${last ? escapeHtml(`${dateLabel(last.at)}${last.ok ? "" : " (with errors)"}`) : "–"}</dd></div>
    </dl>`);
  const extras = [
    (st.codecs || []).length ? `players decode ${st.codecs.map((c) => c.toUpperCase()).join(", ")}` : "",
    st.seeding ? `seeding: ${SETTINGS_LABELS[st.seeding] || st.seeding}` : "",
    st.stuck_downloads ? `stuck downloads: ${SETTINGS_LABELS[st.stuck_downloads] || st.stuck_downloads}` : "",
  ].filter(Boolean);
  if (extras.length) parts.push(`<p class="doctor-note">${escapeHtml(extras.join(" · "))}</p>`);
  if (data.stale) {
    parts.push('<div class="inline-callout is-warning">The last check is more than 3 hours old: the 30-minute check job may have stopped (or the server was asleep).</div>');
  }
  (s.errors || []).forEach((e) => parts.push(`<div class="inline-callout is-warning">${escapeHtml(e)}</div>`));

  const changes = Array.isArray(s.changes) ? s.changes : [];
  if (changes.length) {
    parts.push(`<h3 class="doctor-subhead">Differences Re-apply fixes</h3><ul class="profiles-list">${changes.map((c) => `
      <li><span class="badge">${escapeHtml(APP_NAMES[c.app] || c.app || "")}</span> ${escapeHtml(c.change || "")}${(c.detail || []).length ? `
        <details class="profiles-detail"><summary>Details</summary><ul>${c.detail.slice(0, 12).map((d) => `<li class="font-mono">${escapeHtml(d)}</li>`).join("")}</ul></details>` : ""}</li>`).join("")}</ul>`);
  }
  const findings = Array.isArray(s.findings) ? s.findings : [];
  if (findings.length) {
    parts.push(`<h3 class="doctor-subhead">Needs a manual step</h3><ul class="profiles-list">${findings.map((f) => `
      <li><span class="badge">${escapeHtml(APP_NAMES[f.app] || f.app || "")}</span> ${escapeHtml(f.message || "")}
        <p class="doctor-note">${escapeHtml(f.hint || "")}</p></li>`).join("")}</ul>`);
  }
  if (!changes.length && !findings.length && s.in_sync) {
    parts.push('<p class="doctor-note">Quality order, scores, size limits, the language rules, Prowlarr sync and seeders, Redownload Failed, the recycle bin and qBittorrent match the pack.</p>');
  }
  body.innerHTML = parts.join("");
}

function fillForm(data) {
  if (!form) return;
  const s = data.status || {};
  const st = s.settings || {};
  const choices = s.choices || {};
  const key = JSON.stringify([st, choices]);
  if (key === formFilledFrom || form.contains(document.activeElement)) return;
  formFilledFrom = key;
  const lang = $("profiles-pref-language");
  const langs = Array.isArray(choices.languages) ? choices.languages : [];
  lang.innerHTML = `<option value="">None (no 1080p Family profile)</option>${langs.map((l) => `<option value="${escapeHtml(l)}">${escapeHtml(l)}</option>`).join("")}`;
  lang.value = st.language_name || "";
  const def = $("profiles-pref-default");
  const names = choices.default_profiles || data.profiles || {};
  def.innerHTML = Object.entries(names).map(([slug, name]) => `<option value="${escapeHtml(slug)}">${escapeHtml(name)}</option>`).join("");
  def.value = st.default_profile || "compact";
  form.querySelectorAll('input[name="codec"]').forEach((box) => { box.checked = (st.codecs || []).includes(box.value); });
  $("profiles-pref-seeding").value = st.seeding || "while-it-helps";
  $("profiles-pref-stuck").value = st.stuck_downloads || "replace";
  const editable = Boolean(data.can_edit);
  form.querySelectorAll("select, input, button").forEach((elm) => { elm.disabled = !editable; });
  if (prefsNote) prefsNote.textContent = editable ? "" : "Preferences can be changed on an installed blueprint only (the settings helper is missing).";
}

function render(data) {
  if (!panel || !body) return;
  state.releaseProfiles = data && data.configured ? data : null;
  if (!data || !data.configured) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const info = stateInfo(data);
  setCardSummary("release-profiles-panel", summaryText(data));
  if (pill) {
    pill.textContent = info.text;
    pill.className = info.cls;
  }
  const busy = Boolean(data.running);
  [btnCheck, btnApply].forEach((b) => {
    if (b) {
      b.disabled = busy || !data.can_run;
      b.title = data.can_run ? "" : "Re-run the installer to add the release profiles helper.";
    }
  });
  if (wasRunning && !busy) refreshTitles();
  wasRunning = busy;
  fillForm(data);
  const key = JSON.stringify([data.status, data.stale]);
  if (key === lastKey && body.children.length) return;
  lastKey = key;
  renderBody(data);
  updateTitlesSummary();
}

export async function fetchReleaseProfiles(force = false) {
  if (state.authRole === "family") return true;
  if (!force && state.activeView !== "apps") return true;
  if (inFlight) return true;
  inFlight = true;
  try {
    const res = await fetch(ENDPOINTS.mediaProfiles);
    if (res.ok) render(await res.json());
    return res.ok;
  } catch (_) {
    return false;
  } finally {
    inFlight = false;
  }
}

async function startJob(action, btn) {
  if (action === "apply") {
    const ok = await confirmAction({
      title: "Re-apply the release profiles?",
      message: "Radarr, Sonarr, Prowlarr and qBittorrent are set back to the pack: quality order, scores, size limits and seeding. Your own custom formats and profiles are left alone.",
      confirmLabel: "Re-apply",
      triggerEl: btn,
    });
    if (!ok) return;
  }
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(action === "apply" ? ENDPOINTS.mediaProfilesApply : ENDPOINTS.mediaProfilesCheck, { method: "POST" });
    const data = await res.json();
    if (res.ok && data.success) showToast(action === "apply" ? "Re-applying" : "Checking", data.message, "info");
    else showToast("Not started", data.error || "The request was rejected.", "warning");
  } catch (_) {
    showToast("Not started", "Could not reach the Control Hub.", "danger");
  }
  await fetchReleaseProfiles(true);
}

async function savePreferences(event) {
  event.preventDefault();
  const codecs = [...form.querySelectorAll('input[name="codec"]:checked')].map((b) => b.value);
  const payload = {
    language: $("profiles-pref-language").value,
    default_profile: $("profiles-pref-default").value,
    codecs,
    seeding: $("profiles-pref-seeding").value,
    stuck_downloads: $("profiles-pref-stuck").value,
  };
  const save = $("btn-profiles-save");
  if (save) save.disabled = true;
  try {
    const res = await fetch(ENDPOINTS.mediaProfilesPreferences, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (res.ok && data.success) {
      const changed = (data.changes || []).length;
      const msg = changed ? [`${changed} preference${changed === 1 ? "" : "s"} saved.`, ...(data.notes || [])].join(" ") : "Nothing changed.";
      if (prefsNote) prefsNote.textContent = msg;
      showToast("Release preferences", msg, "success");
      formFilledFrom = "";
    } else {
      const msg = (data.errors || []).join(" ") || data.error || "Rejected.";
      if (prefsNote) prefsNote.textContent = msg;
      showToast("Not saved", msg, "warning");
    }
  } catch (_) {
    showToast("Not saved", "Could not reach the Control Hub.", "danger");
  } finally {
    if (save) save.disabled = false;
  }
  await fetchReleaseProfiles(true);
}

// ------------------------------------------------------------------ titles
function updateTitlesSummary(counts) {
  if (!titlesSummary) return;
  const { names } = packProfiles();
  const n = counts && typeof counts.family === "number" ? ` (${counts.family})` : "";
  titlesSummary.textContent = `${names.family} titles${n}`;
}

function titleRow(item) {
  const { names } = packProfiles();
  const onFamily = item.profile_slug === "family";
  const target = onFamily ? "compact" : "family";
  const label = item.year ? `${item.title} (${item.year})` : item.title;
  return `<li class="profiles-title-row">
      <span><span class="service-row-name">${escapeHtml(label)}</span> <span class="badge">${escapeHtml(item.kind === "movie" ? "Movie" : "Series")}</span>
        <span class="badge">${escapeHtml(item.profile || "other profile")}</span></span>
      <button type="button" class="btn-ghost" data-switch-kind="${escapeHtml(item.kind)}" data-switch-id="${escapeHtml(item.id)}"
        data-switch-to="${target}" data-switch-title="${escapeHtml(label)}">Move to ${escapeHtml(names[target])}</button>
    </li>`;
}

async function loadTitles(query = "") {
  if (!titlesList) return;
  const url = query ? `${ENDPOINTS.mediaTitles}?q=${encodeURIComponent(query)}` : `${ENDPOINTS.mediaTitles}?profile=family`;
  try {
    const res = await fetch(url);
    const data = await res.json();
    updateTitlesSummary(data.counts);
    const items = Array.isArray(data.items) ? data.items : [];
    const { names, familyAvailable } = packProfiles();
    const note = familyAvailable ? "" : `<p class="doctor-note">There is no ${escapeHtml(names.family)} profile yet: choose a second audio language above first.</p>`;
    const empty = query ? "No title in the library matches." : `No title is on ${escapeHtml(names.family)} yet. Search for one to move it.`;
    titlesList.innerHTML = `${note}${items.length ? `<ul class="profiles-list">${items.map(titleRow).join("")}</ul>` : `<p class="doctor-note">${empty}</p>`}`
      + ((data.total || 0) > items.length ? `<p class="doctor-note">Showing ${items.length} of ${data.total}; refine the search.</p>` : "");
  } catch (_) {
    titlesList.innerHTML = '<p class="doctor-note">Could not load the library.</p>';
  }
}

function refreshTitles() {
  if (titlesDetails && titlesDetails.open) loadTitles(searchInput ? searchInput.value.trim() : "");
}

/**
 * Moves one title to the other pack profile and searches for it.
 * item: {title_kind | kind, title_id | id, title}; target: "family" | "compact".
 */
export async function familySwitch(item, target, triggerEl = null) {
  const kind = item.title_kind || item.kind;
  const id = item.title_id ?? item.id;
  if (!kind || id == null) return false;
  const { names } = packProfiles();
  const app = kind === "movie" ? "Radarr" : "Sonarr";
  const ok = await confirmAction({
    title: `Move to ${names[target]}?`,
    message: target === "family"
      ? `${item.title}: ${app} only downloads releases with the second audio language from now on, and searches for one now. A file already on disk is replaced when a better one is found.`
      : `${item.title}: ${app} goes back to the best 1080p release (dual audio preferred, not required) and searches now.`,
    confirmLabel: `Move to ${names[target]}`,
    triggerEl,
  });
  if (!ok) return false;
  if (triggerEl) triggerEl.disabled = true;
  try {
    const res = await fetch(ENDPOINTS.mediaTitleProfile(kind, id), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: target }),
    });
    const data = await res.json();
    if (res.ok && data.success) {
      showToast("Profile changed", `${item.title} is on ${data.profile}${data.searched ? `; ${app} is searching` : ""}.`, "success");
      refreshTitles();
      return true;
    }
    showToast("Not changed", data.error || "The request was rejected.", "warning");
  } catch (_) {
    showToast("Not changed", "Could not reach the Control Hub.", "danger");
  } finally {
    if (triggerEl) triggerEl.disabled = false;
  }
  return false;
}

/** The switch for a row that shows a profile name: null when it does not apply. */
export function familySwitchTarget(profileName) {
  const { names, familyAvailable } = packProfiles();
  if (!familyAvailable || !profileName) return null;
  if (profileName === names.family) return "compact";
  if (profileName === names.compact) return "family";
  return null;
}

export function familySwitchLabel(target) {
  const { names } = packProfiles();
  return target ? `Move to ${names[target]}` : "";
}

export function setupReleaseProfiles() {
  if (btnCheck) btnCheck.addEventListener("click", () => startJob("check", btnCheck));
  if (btnApply) btnApply.addEventListener("click", () => startJob("apply", btnApply));
  if (form) form.addEventListener("submit", savePreferences);
  if (titlesDetails) titlesDetails.addEventListener("toggle", () => { if (titlesDetails.open) refreshTitles(); });
  if (searchForm) {
    searchForm.addEventListener("submit", (e) => {
      e.preventDefault();
      loadTitles(searchInput ? searchInput.value.trim() : "");
    });
  }
  if (titlesList) {
    titlesList.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-switch-id]");
      if (!btn) return;
      familySwitch({ kind: btn.dataset.switchKind, id: Number(btn.dataset.switchId), title: btn.dataset.switchTitle },
        btn.dataset.switchTo, btn);
    });
  }
  window.addEventListener("hashchange", () => {
    const view = (window.location.hash || "").replace(/^#\/?/, "").split("?")[0].toLowerCase();
    if (view === "apps") fetchReleaseProfiles(true);
  });
}

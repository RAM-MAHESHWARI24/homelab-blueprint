/**
 * Widget: Download Doctor card and the unified media queue (media pipeline plan section 9.2).
 * Polls /api/media/queue and /api/media/doctor while the Apps view is open, fills
 * state.mediaQueueByHash for the Current Downloads rows, and renders the Doctor card:
 * mode, problems with their countdown, recently replaced (with outcome), the daily sweep
 * and, when present, compact replacement and the space report.
 */

import { $, confirmAction, setCardSummary } from "../shared/dom.js";
import { state } from "../state.js";
import { ENDPOINTS, HOSTNAME } from "../config.js";
import { escapeHtml } from "../shared/formatters.js";
import { showToast } from "../shared/toast.js";

const panel = $("download-doctor-panel");
const body = $("doctor-body");
const modePill = $("doctor-mode-pill");

const REASONS = {
  metadata: "Stuck on metadata",
  dead: "Dead swarm",
  stalled: "Stalled",
  crawling: "Crawling",
  client_error: "Client error",
  import_blocked: "Can't be imported",
  queued: "Queued too long",
  private: "Private tracker",
};

let lastKey = "";
let inFlight = false;

function reasonLabel(r) {
  return REASONS[r] || String(r || "").replace(/_/g, " ");
}

function dateLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function modeInfo(status) {
  const mode = status.mode || "unknown";
  if (mode === "off") return { text: "Off", cls: "badge-status-unknown" };
  if (mode === "watch-only" || mode === "dry-run") {
    const until = status.watch_only_until ? ` until ${dateLabel(status.watch_only_until)}` : "";
    return { text: `Watch-only${until}`, cls: "badge-status-syncing" };
  }
  if (mode === "active") return { text: "Active", cls: "badge-status-synced" };
  return { text: mode, cls: "badge-status-unknown" };
}

/** Link to the title's page in Radarr/Sonarr on the same host the hub is served from. */
export function appLink(row) {
  if (!row || !row.app_port || !row.app_path) return "";
  return `http://${HOSTNAME}:${row.app_port}${row.app_path}`;
}

function outcomeLabel(r) {
  if (r.would) return "watch-only";
  if (r.outcome === "imported") {
    return typeof r.imported_after_hours === "number" ? `imported after ${r.imported_after_hours} h` : "imported";
  }
  return r.outcome || "waiting for an import";
}

function renderDoctor(doc) {
  if (!panel || !body) return;
  if (!doc || !doc.configured) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const s = doc.status || {};
  const mode = modeInfo(s);
  const problems = Array.isArray(s.problems) ? s.problems : [];
  const recent = Array.isArray(s.recent) ? s.recent : [];
  const attention = Array.isArray(s.needs_attention) ? s.needs_attention : [];
  const alerts = Array.isArray(s.alerts) ? s.alerts : [];
  const errors = Array.isArray(s.errors) ? s.errors : [];

  const summary = s.mode === "off"
    ? "Switched off (MEDIA_STUCK_DOWNLOADS=off)"
    : `${mode.text} · ${problems.length ? `${problems.length} download${problems.length === 1 ? "" : "s"} being watched` : "nothing stuck"}`;
  setCardSummary("download-doctor-panel", summary);
  if (modePill) {
    modePill.textContent = mode.text;
    modePill.className = mode.cls;
  }

  const key = JSON.stringify([s.updated, problems, recent, attention, alerts, errors, s.sweep, s.compact, s.space, s.grace]);
  if (key === lastKey && body.children.length) return;
  lastKey = key;

  const parts = [];
  parts.push(`
    <dl class="doctor-stats">
      <div><dt>Managed downloads</dt><dd class="font-mono">${Number(s.managed || 0)}</dd></div>
      <div><dt>Being watched</dt><dd class="font-mono">${problems.length}</dd></div>
      <div><dt>Replaced (24 h)</dt><dd class="font-mono">${Number(s.actions_24h || 0)}</dd></div>
      <div><dt>Would replace (24 h)</dt><dd class="font-mono">${Number(s.would_24h || 0)}</dd></div>
    </dl>`);
  if (s.grace) {
    parts.push(`<div class="inline-callout is-info">Not counting strikes right now: ${escapeHtml(s.grace)}.</div>`);
  }
  if (attention.length) {
    parts.push(`<div class="inline-callout is-warning"><strong>Needs attention:</strong> ${attention.map(escapeHtml).join(", ")}. `
      + "Replaced three times in a week without a healthy release; the Doctor has stopped for these titles.</div>");
  }
  errors.forEach((e) => parts.push(`<div class="inline-callout is-warning">${escapeHtml(e)}</div>`));

  if (problems.length) {
    parts.push(`
      <h3 class="doctor-subhead">Being watched</h3>
      <table class="service-ledger doctor-table">
        <thead><tr><th scope="col">Download</th><th scope="col">Problem</th><th scope="col">Bad for</th><th scope="col">Next step</th></tr></thead>
        <tbody>
          ${problems.map((p) => `
            <tr class="service-row">
              <td><span class="service-row-name">${escapeHtml(p.title || "")}</span> <span class="badge">${escapeHtml(p.app || "")}</span></td>
              <td>${escapeHtml(reasonLabel(p.reason))}</td>
              <td class="font-mono">${p.hours_bad != null ? `${escapeHtml(p.hours_bad)} h` : "–"}${p.patience_hours != null ? ` / ${escapeHtml(p.patience_hours)} h` : ""}</td>
              <td>${escapeHtml(p.action || (p.patience_hours == null ? "given more time" : "waiting"))}</td>
            </tr>`).join("")}
        </tbody>
      </table>`);
  }

  parts.push('<h3 class="doctor-subhead">Recently replaced</h3>');
  if (recent.length) {
    parts.push(`
      <table class="service-ledger doctor-table">
        <thead><tr><th scope="col">Title</th><th scope="col">Why</th><th scope="col">When</th><th scope="col">Outcome</th></tr></thead>
        <tbody>
          ${recent.map((r) => `
            <tr class="service-row">
              <td><span class="service-row-name">${escapeHtml(r.title || "")}</span></td>
              <td>${escapeHtml(reasonLabel(r.reason))}${r.would ? " (would replace)" : ""}</td>
              <td class="font-mono">${escapeHtml(dateLabel(r.ts))}</td>
              <td>${escapeHtml(outcomeLabel(r))}</td>
            </tr>`).join("")}
        </tbody>
      </table>`);
  } else {
    parts.push('<p class="doctor-note">Nothing replaced yet.</p>');
  }

  const sweep = s.sweep || null;
  if (sweep) {
    const searched = Array.isArray(sweep.searched) ? sweep.searched : [];
    parts.push(`<h3 class="doctor-subhead">Daily upgrade sweep</h3>
      <p class="doctor-note">${escapeHtml(`${sweep.mode === "active" ? "Searched" : "Would search"} ${searched.length} of ${Number(sweep.candidates || 0)} titles below their profile's target`)}${searched.length ? `: ${escapeHtml(searched.join(", "))}` : ""}.</p>`);
  }
  const compact = s.compact || null;
  if (compact && compact.state) {
    const saved = typeof compact.saved_gb === "number" ? ` · ${compact.saved_gb} GB saved so far` : "";
    parts.push(`<h3 class="doctor-subhead">Compact replacement</h3><p class="doctor-note">${escapeHtml(compact.state + saved)}</p>`);
  }
  const space = s.space || null;
  if (space && !space.error) {
    const orphans = space.torrent_orphans || {};
    const resume = space.nova_resume_files || {};
    parts.push(`<h3 class="doctor-subhead">Space report</h3><p class="doctor-note">${escapeHtml(
      `Unused torrent files: ${Number(orphans.gb || 0)} GB · recycle bin: ${Number(space.recycle_bin_gb || 0)} GB · `
      + `resume files without a video: ${Number(resume.orphans || 0)}`)}</p>`);
  }
  body.innerHTML = parts.join("");
}

function indexQueue(q) {
  const map = new Map();
  (Array.isArray(q?.items) ? q.items : []).forEach((row) => {
    if (row && row.download_id) map.set(String(row.download_id).toUpperCase(), row);
  });
  const changed = JSON.stringify([...map.entries()]) !== JSON.stringify([...state.mediaQueueByHash.entries()]);
  state.mediaQueueByHash = map;
  if (changed) state.mediaQueueVersion += 1;
}

export async function fetchDownloadDoctor(force = false) {
  if (state.authRole === "family") return true;
  if (!force && state.activeView !== "apps") return true;
  if (inFlight) return true;
  inFlight = true;
  try {
    const [qRes, dRes] = await Promise.all([fetch(ENDPOINTS.mediaQueue), fetch(ENDPOINTS.mediaDoctor)]);
    if (qRes.ok) indexQueue(await qRes.json());
    if (dRes.ok) renderDoctor(await dRes.json());
    return qRes.ok || dRes.ok;
  } catch (_) {
    return false;
  } finally {
    inFlight = false;
  }
}

const ACTION_TEXT = {
  replace: { title: "Replace this download?", confirm: "Replace now", done: "searches for another release" },
  remove: { title: "Remove this download?", confirm: "Remove only", done: "no new search was started" },
};

/** Replace / remove (through the app's queue) or protect / unprotect / extend (Doctor overrides). */
export async function runDoctorAction(row, action, triggerEl = null) {
  if (!row || !row.download_id) return false;
  if (action === "replace" || action === "remove") {
    const text = ACTION_TEXT[action];
    const app = row.app === "sonarr" ? "Sonarr" : "Radarr";
    const ok = await confirmAction({
      title: text.title,
      message: action === "replace"
        ? `${row.title}: ${app} removes it from qBittorrent, blocklists this release and searches for the next-best one.`
        : `${row.title}: ${app} removes it from qBittorrent. The release is not blocklisted and no new search starts.`,
      confirmLabel: text.confirm,
      danger: action === "replace",
      triggerEl,
    });
    if (!ok) return false;
  }
  if (triggerEl) triggerEl.disabled = true;
  try {
    const res = await fetch(ENDPOINTS.mediaDoctorAction(row.download_id, action), { method: "POST" });
    const data = await res.json();
    if (res.ok && data.success) {
      const msgs = {
        replace: `${row.title}: removed through ${data.via}, which ${ACTION_TEXT.replace.done}.`,
        remove: `${row.title}: removed through ${data.via}; ${ACTION_TEXT.remove.done}.`,
        protect: `${row.title}: the Download Doctor will leave it alone.`,
        unprotect: `${row.title}: the Download Doctor watches it again.`,
        extend: `${row.title}: 24 more hours before the Download Doctor acts.`,
      };
      showToast("Done", msgs[action] || "Saved.", "success");
      await fetchDownloadDoctor(true);
      return true;
    }
    showToast("Action failed", data.error || "The request was rejected.", "warning");
  } catch (_) {
    showToast("Action failed", "Could not reach the Control Hub.", "danger");
  } finally {
    if (triggerEl) triggerEl.disabled = false;
  }
  return false;
}

export function setupDownloadDoctor() {
  // Fetch at once when the Apps view opens (the router may not have updated state yet).
  window.addEventListener("hashchange", () => {
    const view = (window.location.hash || "").replace(/^#\/?/, "").split("?")[0].toLowerCase();
    if (view === "apps") fetchDownloadDoctor(true);
  });
}

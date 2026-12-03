/**
 * Widget: media activity feed (media pipeline plan section 9.6).
 * Fetches /api/media/activity (Radarr and Sonarr history as one line per download, the apps'
 * health warnings, downloads waiting for a manual import) for the Overview's Live Activity card.
 */

import { ENDPOINTS } from "../config.js";
import { state } from "../state.js";
import { renderOverviewActivity } from "./overview.js";

export const FEED_SHOWN = 6;
const FEED_HOURS = 48;

const KIND_TEXT = {
  imported: "Ready to watch",
  replaced: "Replaced",
  downloading: "Downloading",
  failed: "Failed",
};

export async function fetchMediaActivity() {
  try {
    const res = await fetch(ENDPOINTS.mediaActivity);
    if (!res.ok) return false;
    state.mediaActivity = await res.json();
    renderOverviewActivity();
    return true;
  } catch (_) {
    return false;
  }
}

export function timeAgo(iso, now = Date.now()) {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const minutes = Math.max(0, Math.round((now - t) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return `${days} day${days === 1 ? "" : "s"} ago`;
}

function withEpisodes(item) {
  return item.episodes > 1 ? `${item.title} (${item.episodes} episodes)` : item.title;
}

/** Rows for the Live Activity card: what needs the owner first, then recent downloads. */
export function activityRows(data, now = Date.now()) {
  const attention = (data?.attention || []).map((a) => ({
    tag: "Needs you",
    tone: "warn",
    text: `${withEpisodes(a)}: ${a.message}`,
    href: "#/apps",
    cta: "Open queue",
  }));
  const healthAll = data?.health || [];
  const health = healthAll.slice(0, 3).map((h) => ({
    tag: h.app === "radarr" ? "Radarr" : "Sonarr",
    tone: h.level === "error" ? "bad" : "warn",
    text: h.message,
    href: "#/apps",
    cta: "Details",
  }));
  if (healthAll.length > 3) {
    health.push({ tag: "Apps", tone: "warn", text: `${healthAll.length - 3} more warnings in Radarr and Sonarr`, href: "#/apps", cta: "Details" });
  }
  const cutoff = now - FEED_HOURS * 3600 * 1000;
  const feed = (data?.events || [])
    .filter((e) => Date.parse(e.at) >= cutoff)
    .slice(0, FEED_SHOWN)
    .map((e) => {
      const title = withEpisodes(e);
      const meta = [];
      if (e.kind === "failed" && e.message) meta.push(e.message);
      else if (e.languages?.length) meta.push(e.languages.join(" + "));
      if (e.quality) meta.push(e.quality);
      return {
        kind: e.kind,
        tag: KIND_TEXT[e.kind] || e.kind,
        title,
        meta: meta.join(" · "),
        when: timeAgo(e.at, now),
        at: e.at,
      };
    });
  return { alerts: [...attention, ...health], feed };
}


// v6 Scalability: swap broken external .gov rep headshots to clean initials monogram
window.__cpImgFallback = function(imgEl) {
  if (!imgEl || imgEl.dataset.cpFallbackDone) return;
  imgEl.dataset.cpFallbackDone = "1";
  const name = imgEl.getAttribute("alt") || "CP";
  const initials = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "CP";
  const span = document.createElement("span");
  span.className = "w-11 h-11 rounded-full bg-[#1b3b4e] text-[#faf5eb] text-xs font-bold flex items-center justify-center shrink-0";
  span.textContent = initials;
  imgEl.replaceWith(span);
};
/**
 * CivicPulse Consolidated Frontend Application (public/js/civicpulse_app.js)
 *
 * Single source of truth for state, map spatial resolution, multi-jurisdiction
 * filtering, representative profiles with voting-record summaries, date-first
 * agendas, votes & topic radar, and council alignment analytics.
 */

const GITHUB_REPO = "BryanTeisl/civics";
const LS_SELECTED_JURS = "cp_v5_selected_jurisdictions";
const LS_ACTIVE_TAB = "cp_v5_active_tab";
const UNCLAIMED_PAGE_SIZE = 12;

const AppState = {
  jurisdictions: [],
  lastUpdated: "",
  boundariesGeo: null,
  upcomingMeetings: [],
  agendaPreviews: [],
  earlyWarnings: [],
  alignmentMatrix: null,
  billLifecycles: {},
  scoringMethodology: null,
  feedsIndex: null,
  patrons: null,
  officialContacts: {},
  engagementGuides: {},
  federalCo: {},
  siteConfig: null,
  searchRecords: null,
  repsIndex: [],

  // Cached per-jurisdiction JSON payloads keyed by ocd_division_id
  jurPayloads: new Map(),

  // Single unified filter controlling the entire workspace
  selectedJurIds: new Set(),
  activeTab: "reps", // 'reps' | 'before' | 'votes' | 'alignment'

  // Resolved user location & matched council/federal districts
  resolvedLocation: null, // { label, lat, lng, matches: [...], districtHints: Map<jurId, string>, federalDistricts: [...] }

  // Workspace sub-filters
  votesSearch: "",
  votesTopic: "all",
  votesCommercialOnly: false,
  votesSort: "date_desc",

  // Directory filters
  activeLevelFilter: "all",
  unclaimedSearch: "",
  unclaimedTier: "all",
  unclaimedCap: UNCLAIMED_PAGE_SIZE,

  map: null,
  locationMarker: null,
};

const COMMERCIAL_TOPICS = new Set([
  "Zoning & Land Use",
  "Housing & Development",
  "Taxes, Fees & Utilities",
  "Budget & Finance",
  "Contracts & Procurement",
  "Permits & Licensing",
  "Infrastructure & Transit",
]);

// ---------------------------------------------------------------------------
// Utilities
// ---------------------------------------------------------------------------
function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function normalizeLevel(raw) {
  const s = String(raw || "city").toLowerCase().trim();
  if (s === "municipality" || s === "municipal" || s === "town" || s === "place") return "city";
  if (s === "school" || s === "school_board" || s === "school_district") return "school_district";
  if (s === "county") return "county";
  return s || "city";
}

function formatLevelLabel(raw) {
  const lv = normalizeLevel(raw);
  if (lv === "school_district") return "School Board";
  if (lv === "county") return "County";
  return "City / Town";
}

function jurIdOf(j) {
  return j?.ocd_division_id || j?.id || "";
}

function jurSlugFromId(ocdId) {
  return String(ocdId || "")
    .replace(/^ocd-division\//, "")
    .replace(/\//g, "__")
    .replace(/[^a-z0-9_]+/gi, "_")
    .toLowerCase();
}

function jurDataFile(jurMeta) {
  const raw = jurMeta?.file || jurMeta?.data_file || jurMeta?.filename || "";
  if (raw) {
    const clean = raw.replace(/^\.?\//, "").replace(/^public\//, "");
    return clean.startsWith("data/") ? clean : `data/${clean}`;
  }
  return `data/${jurSlugFromId(jurIdOf(jurMeta))}.json`;
}

function normalizeHumanPortalUrl(url) {
  const _low = String(url || "").toLowerCase();
  if (!_low || _low.includes("example.com") || _low.includes("city.gov") || (_low.includes("blob.core.windows.net") && _low.includes("sig="))) return "";

  const u = String(url || "").trim();
  if (!u || u === "#") return "";
  const cc = u.match(/^https?:\/\/([a-z0-9-]+)\.api\.civicclerk\.com/i);
  if (cc) return `https://${cc[1]}.portal.civicclerk.com/`;
  return u;
}

function cleanMeetingTitle(rawTitle, docType = "") {
  const t = String(rawTitle || "").trim();
  if (!t || /^upcoming:\s*https?:\/\//i.test(t) || /^https?:\/\//i.test(t)) {
    const low = t.toLowerCase();
    if (low.includes("minute")) return "Official Meeting Minutes";
    if (low.includes("packet")) return "Meeting Agenda Packet";
    return String(docType).toLowerCase() === "minutes"
      ? "Council / Board Minutes"
      : "Scheduled Council / Board Meeting";
  }
  return t.replace(/^upcoming:\s*/i, "").trim();
}

function initialsFor(name) {
  const parts = String(name || "?").trim().split(/\s+/);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function formatDateHeading(isoDate) {
  if (!isoDate || isoDate === "undated") return "Date To Be Announced";
  const parts = String(isoDate).slice(0, 10).split("-");
  if (parts.length !== 3) return isoDate;
  const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  if (Number.isNaN(d.getTime())) return isoDate;
  return d.toLocaleDateString("en-US", {
    weekday: "long",
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

function buildGithubRequestUrl({ name, ocdId = "", level = "city", portalUrl = "" }) {
  const title = `[Request] ${name}`;
  const body = [
    "### Jurisdiction Tracking Request",
    `- **Jurisdiction:** ${name}`,
    ocdId ? `- **OCD Division ID:** ${ocdId}` : "",
    `- **Level:** ${level}`,
    portalUrl ? `- **Portal URL:** ${portalUrl}` : "- **Portal URL:** (auto-discover)",
    "",
    "_Submitted via CivicPulse — automatically scouted on the next daily pipeline run._",
  ]
    .filter(Boolean)
    .join("\n");
  const params = new URLSearchParams({ labels: "jurisdiction-request", title, body });
  return `https://github.com/${GITHUB_REPO}/issues/new?${params.toString()}`;
}

function buildGithubErrorReportUrl({ eventId, jurId = "", jurName, title, sourceUrl }) {
  const params = new URLSearchParams({
    labels: "data-fix",
    title: `[Data Correction] ${jurName}: ${String(title || "").slice(0, 60)}`,
    body: [
      "### CivicPulse Record Correction",
      `- **Jurisdiction:** ${jurName}`,
      jurId ? `- **OCD Division ID:** ${jurId}` : "",
      `- **Event ID:** ${eventId}`,
      `- **Title:** ${title}`,
      sourceUrl ? `- **Official Source:** ${sourceUrl}` : "",
      "",
      "**What needs correction?**",
      "(Please describe the vote, summary, or date issue.)",
    ]
      .filter(Boolean)
      .join("\n"),
  });
  return `https://github.com/${GITHUB_REPO}/issues/new?${params.toString()}`;
}

async function fetchJsonSafe(url, fallback) {
  try {
    const r = await fetch(url);
    if (!r.ok) return fallback;
    return await r.json();
  } catch {
    return fallback;
  }
}

function persistState() {
  try {
    localStorage.setItem(LS_SELECTED_JURS, JSON.stringify(Array.from(AppState.selectedJurIds)));
    localStorage.setItem(LS_ACTIVE_TAB, AppState.activeTab);
  } catch {
    // ignore storage errors
  }
}

function getJurisdictionById(jid) {
  return AppState.jurisdictions.find((j) => jurIdOf(j) === jid) || null;
}

async function loadJurPayload(jid) {
  if (AppState.jurPayloads.has(jid)) return AppState.jurPayloads.get(jid);
  const meta = getJurisdictionById(jid);
  if (!meta) return null;
  const data = await fetchJsonSafe(jurDataFile(meta), null);
  if (data) AppState.jurPayloads.set(jid, data);
  return data;
}

function getEntitiesFromPayload(payload) {
  if (!payload) return [];
  return (
    payload.entities ||
    payload.representatives ||
    payload.roster ||
    payload.officials ||
    payload.legislators ||
    []
  );
}

function getEventsFromPayload(payload) {
  if (!payload) return [];
  return payload.events || payload.agenda_items || [];
}

function normalizeEventVotes(ev) {
  const raw = ev?.votes;
  if (!raw) return [];
  if (Array.isArray(raw)) {
    return raw.map((v) => ({
      entity_id: v.entity_id || v.ocd_person_id || v.id || "",
      name: v.name || "",
      district: v.district || "",
      vote: v.vote || v.value || "Recorded",
      is_pivotal: Boolean(v.is_pivotal),
      quote: v.verbatim_quote || v.quote || "",
      summary: v.rationale_summary || v.summary || "",
    }));
  }
  if (typeof raw === "object") {
    return Object.entries(raw).map(([pid, v]) => ({
      entity_id: pid,
      name: v?.name || "",
      district: v?.district || "",
      vote: v?.vote || v?.value || (typeof v === "string" ? v : "Recorded"),
      is_pivotal: Boolean(v?.is_pivotal),
      quote: v?.verbatim_quote || v?.quote || "",
      summary: v?.rationale_summary || v?.summary || "",
    }));
  }
  return [];
}

function synthesizeClientFallbackBio(rep, jurName, repVotes) {
  if (rep.bio_summary && rep.bio_summary.trim().length >= 25) {
    return rep.bio_summary.trim();
  }
  const seat = `${rep.role || "Representative"}${rep.district ? ` (${rep.district})` : ""}`;
  if (!repVotes.length) {
    return `${rep.name} serves as ${seat} for ${jurName}. Roll-call vote breakdowns and floor comments for this term are currently pending ingestion.`;
  }
  const yesCnt = repVotes.filter((v) => /^(yes|aye|yea)$/i.test(v.vote)).length;
  const noCnt = repVotes.filter((v) => /^(no|nay)$/i.test(v.vote)).length;
  const pivCnt = repVotes.filter((v) => v.is_pivotal).length;
  const topicCounts = new Map();
  repVotes.forEach((v) => {
    const t = String(v.topic || "").trim();
    if (t && !/^(general|procedural|consent)$/i.test(t)) {
      topicCounts.set(t, (topicCounts.get(t) || 0) + 1);
    }
  });
  const topTopics = Array.from(topicCounts.entries())
    .sort((a, b) => b[1] - a[1])
    .slice(0, 3)
    .map(([t]) => t);

  let bio = `${rep.name} serves as ${seat} for ${jurName}, with ${repVotes.length} recorded roll-call vote${
    repVotes.length === 1 ? "" : "s"
  } (${yesCnt} Yes, ${noCnt} No${pivCnt ? `, including ${pivCnt} pivotal deciding vote${pivCnt === 1 ? "" : "s"}` : ""}).`;
  if (topTopics.length) {
    bio += ` Recorded legislative activity has centered most frequently on ${topTopics.join(", ")}.`;
  }
  const q = repVotes.find((v) => v.quote && v.quote.trim().length >= 20)?.quote;
  if (q) {
    bio += ` In official minutes, they noted: "${q.trim().slice(0, 140)}."`;
  }
  return bio;
}

// ---------------------------------------------------------------------------
// Modal Helpers
// ---------------------------------------------------------------------------
function openModal(id) {
  if (id === "alertsModal" && typeof window.renderEmailAlertsModal === "function") {
    window.renderEmailAlertsModal();
  }
  if (id === "embedModal" && typeof window.renderEmbedModal === "function") {
    window.renderEmbedModal();
  }
  if (id === "engageModal" && typeof window.renderEngageModal === "function") {
    window.renderEngageModal();
  }
  const el = document.getElementById(id);
  if (el) el.classList.remove("hidden");
}

function foldText(s) {
  return String(s || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

function cleanContactEmail(v) {
  const s = String(v || "").trim();
  if (!s || /^(not provided|n\/a|none|null|unknown|-+)$/i.test(s)) return "";
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s) ? s : "";
}

function cleanContactPhone(v) {
  const s = String(v || "").trim();
  if (!s || /^(not provided|n\/a|none|null|unknown|-+)$/i.test(s)) return "";
  const digits = s.replace(/\D/g, "");
  return digits.length >= 7 ? s : "";
}

function closeModal(id) {
  const el = document.getElementById(id);
  if (el) el.classList.add("hidden");
  if (
    (id === "repModal" && window.location.hash.startsWith("#/rep/")) ||
    (id === "billModal" && window.location.hash.startsWith("#/bill/"))
  ) {
    try {
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    } catch (_) {
      window.location.hash = "";
    }
  }
}

// ---------------------------------------------------------------------------
// Stage 1: Map & Strict Polygon Spatial Resolution (No Loose Spillover!)
// ---------------------------------------------------------------------------
function initMap() {
  if (AppState.map || !window.L) return;
  const map = window.L.map("map", { scrollWheelZoom: false }).setView([39.85, -105.1], 8);
  window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  map.on("click", (e) => {
    resolvePoint(e.latlng.lat, e.latlng.lng, "Map Location");
  });

  AppState.map = map;
}

function resolvePoint(lat, lng, label) {
  if (AppState.map && window.L) {
    if (AppState.locationMarker) {
      AppState.locationMarker.setLatLng([lat, lng]);
    } else {
      AppState.locationMarker = window.L.circleMarker([lat, lng], {
        radius: 8,
        color: "#1b3b4e",
        weight: 2.5,
        fillColor: "#c67749",
        fillOpacity: 0.9,
      }).addTo(AppState.map);
    }
  }

  const matchedIds = new Set();
  const districtHints = new Map();
  const federalDistricts = [];

  if (window.turf && AppState.boundariesGeo && Array.isArray(AppState.boundariesGeo.features)) {
    const pt = window.turf.point([lng, lat]);
    for (const feat of AppState.boundariesGeo.features) {
      try {
        if (!window.turf.booleanPointInPolygon(pt, feat)) continue;
        const p = feat.properties || {};
        const divId = p.ocd_division_id || p.OCD_ID || feat.id || "";
        const fType = String(p.layer || p.level || p.type || "").toLowerCase();

        // Capture council district / ward hints so we can highlight "Your Rep"
        const divStr = String(divId || "");
        const isSubDistrict =
          fType === "district" ||
          fType.includes("council_district") ||
          fType.includes("ward") ||
          /\/(council_district|ward):/i.test(divStr) ||
          Boolean(p.district_number || p.council_district);

        if (isSubDistrict) {
          const derivedParent = divStr.replace(/\/(council_district|ward):[^/]+$/i, "");
          const parentId = p.parent_division_id || p.parent_id || p.jurisdiction_id || derivedParent;
          let distLabel = p.district || p.district_name || p.name || "";
          const numMatch = distLabel.match(/(?:district|ward)\s*([0-9a-z-]+)/i) || divStr.match(/(?:council_district|ward):([^/]+)/i);
          if (numMatch) {
            const prefix = /ward/i.test(distLabel + divStr) ? "Ward" : "District";
            distLabel = `${prefix} ${numMatch[1].toUpperCase()}`;
          }
          if (parentId && distLabel) districtHints.set(parentId, distLabel);
          if (parentId) matchedIds.add(parentId);
          continue;
        }

        // Capture federal congressional district info
        if (fType.includes("congress") || String(divId).includes("/cd:") || fType === "federal") {
          federalDistricts.push({
            id: String(divId),
            name: p.name || divId,
            cd: p.cd || p.district_number || "",
          });
          continue;
        }

        if (divId) matchedIds.add(divId);
      } catch {
        // skip invalid polygon
      }
    }
  }

  // Also include parent_division_id links (e.g., city -> county) if polygon had city cut-out
  const snapshot = Array.from(matchedIds);
  snapshot.forEach((id) => {
    const j = getJurisdictionById(id);
    if (j && j.parent_division_id) matchedIds.add(j.parent_division_id);
  });

  // Strict fallback ONLY if zero polygons matched at all (avoids Windsor showing up inside Fort Collins!)
  if (matchedIds.size === 0 && window.turf) {
    const pt = window.turf.point([lng, lat]);
    let nearest = null;
    let bestKm = 12;
    for (const j of AppState.jurisdictions) {
      const jLat = Number(j.lat ?? j.latitude ?? 0);
      const jLng = Number(j.lng ?? j.longitude ?? 0);
      if (!jLat || !jLng) continue;
      const d = window.turf.distance(pt, window.turf.point([jLng, jLat]), { units: "kilometers" });
      if (d < bestKm) {
        bestKm = d;
        nearest = j;
      }
    }
    if (nearest) matchedIds.add(jurIdOf(nearest));
  }

  const matches = AppState.jurisdictions
    .filter((j) => matchedIds.has(jurIdOf(j)))
    .sort((a, b) => {
      const aAct = a.status === "active" ? 0 : 1;
      const bAct = b.status === "active" ? 0 : 1;
      if (aAct !== bAct) return aAct - bAct;
      const order = { city: 0, school_district: 1, county: 2 };
      const oa = order[normalizeLevel(a.level)] ?? 3;
      const ob = order[normalizeLevel(b.level)] ?? 3;
      if (oa !== ob) return oa - ob;
      return String(a.name || "").localeCompare(String(b.name || ""));
    });

  AppState.resolvedLocation = {
    label,
    lat,
    lng,
    matches,
    districtHints,
    federalDistricts,
  };

  renderResolvedPanel();
  if (AppState.selectedJurIds.size > 0 && AppState.activeTab === "reps") {
    renderWorkspace();
  }
}

function renderResolvedPanel() {
  const panel = document.getElementById("resolvedPanel");
  const loc = AppState.resolvedLocation;
  if (!panel || !loc) {
    if (panel) panel.classList.add("hidden");
    return;
  }

  const activeMatches = loc.matches.filter((j) => j.status === "active");
  const anyUnselectedActive = activeMatches.some((j) => !AppState.selectedJurIds.has(jurIdOf(j)));

  const cardsHtml = loc.matches.length
    ? loc.matches
        .map((j) => {
          const jid = jurIdOf(j);
          const isAct = j.status === "active";
          const isSel = AppState.selectedJurIds.has(jid);
          const distHint = loc.districtHints.get(jid);

          if (isAct) {
            return `
              <div class="rounded-xl border ${
                isSel ? "border-emerald-500 bg-emerald-50/40" : "border-[#1b3b4e]/15 bg-white"
              } p-3.5 flex items-start justify-between gap-2.5 shadow-xs transition">
                <button type="button" data-select-and-open="${esc(jid)}" class="text-left min-w-0 flex-1 cursor-pointer group">
                  <div class="text-[10px] font-bold uppercase tracking-wider text-emerald-800">
                    ${esc(formatLevelLabel(j.level))} • ACTIVE${distHint ? ` • ${esc(distHint)}` : ""}
                  </div>
                  <div class="text-sm font-bold text-[#142834] group-hover:text-[#366a8a] mt-0.5 break-words">
                    ${esc(j.name)}
                  </div>
                  <div class="text-[11px] font-semibold text-[#366a8a] mt-1">
                    ${isSel ? "In your filter — View below ↓" : "Click + to add or click to explore →"}
                  </div>
                </button>
                <button
                  type="button"
                  data-toggle-jur="${esc(jid)}"
                  title="${isSel ? "Remove from filter" : "Add to filter"}"
                  class="w-8 h-8 rounded-full inline-flex items-center justify-center text-base font-bold border transition shrink-0 cursor-pointer ${
                    isSel
                      ? "bg-emerald-600 text-white border-emerald-600 hover:bg-emerald-700"
                      : "bg-white text-[#1b3b4e] border-[#1b3b4e]/30 hover:bg-[#1b3b4e] hover:text-white"
                  }"
                >${isSel ? "✓" : "+"}</button>
              </div>
            `;
          }

          const reqUrl = buildGithubRequestUrl({
            name: j.name,
            ocdId: jid,
            level: normalizeLevel(j.level),
            portalUrl: j.portal_url || "",
          });
          return `
            <div class="rounded-xl border border-[#1b3b4e]/12 bg-white/75 p-3.5 flex flex-col justify-between gap-2">
              <div>
                <div class="text-[10px] font-bold uppercase tracking-wider text-slate-500">
                  ${esc(formatLevelLabel(j.level))} • UNCLAIMED
                </div>
                <div class="text-sm font-bold text-[#142834] mt-0.5 break-words">${esc(j.name)}</div>
              </div>
              <a href="${esc(reqUrl)}" target="_blank" rel="noopener noreferrer" class="text-[11px] font-semibold text-[#c67749] hover:underline">
                Request Automated Tracking ↗
              </a>
            </div>
          `;
        })
        .join("")
    : (() => {
        const rawLabel = String(loc.label || "").trim();
        const inferredPlace =
          rawLabel && !/^map location$|^your location$/i.test(rawLabel)
            ? rawLabel.replace(/^[^,]+,\s*/, "").replace(/\s*,?\s*\d{5}(?:-\d{4})?$/, "").trim() || rawLabel
            : `Location (${Number(loc.lat).toFixed(3)}, ${Number(loc.lng).toFixed(3)})`;
        return `
          <div class="col-span-full rounded-xl border border-[#c67749]/30 bg-white p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div class="space-y-1">
              <div class="text-xs font-bold text-[#142834]">Not tracked here yet &mdash; help us expand to ${esc(inferredPlace)}!</div>
              <p class="text-xs text-slate-600">CivicPulse started in Colorado and is expanding nationwide based on resident requests. Request this community and our onboarding pipeline will queue it.</p>
            </div>
            <button
              type="button"
              id="requestUnmatchedLocBtn"
              data-req-place="${esc(inferredPlace)}"
              class="shrink-0 px-3.5 py-2 rounded-xl bg-[#c67749] hover:bg-[#b56638] text-[#faf5eb] text-xs font-semibold transition cursor-pointer"
            >
              + Request Coverage
            </button>
          </div>
        `;
      })();

  // Group "Your Local Reps" cleanly by overlapping jurisdiction (cpV52GroupedReps)
  const repGroups = [];
  activeMatches.forEach((j) => {
    const jid = jurIdOf(j);
    const distHint = loc.districtHints.get(jid) || "";
    const isAtLargeBody = Boolean(j?.parity?.is_at_large) || normalizeLevel(j.level) !== "city";
    if (!distHint && !isAtLargeBody) return;

    const cachedP = AppState.jurPayloads.get(jid);
    if (!cachedP) {
      loadJurPayload(jid).then(() => renderResolvedPanel());
      return;
    }

    const allReps = getEntitiesFromPayload(cachedP);
    let matchedReps = [];
    if (distHint) {
      matchedReps = allReps.filter((rep) => {
        const rDist = String(rep.district || "").toLowerCase();
        const rRole = String(rep.role || "").toLowerCase();
        return (
          rDist === distHint.toLowerCase() ||
          rDist.includes("at-large") ||
          rRole === "mayor"
        );
      });
    } else {
      matchedReps = allReps;
    }
    if (!matchedReps.length) return;

    const maxVisible = 6;
    const shownReps = matchedReps.slice(0, maxVisible);
    const extraCount = matchedReps.length - shownReps.length;

    const pillsHtml = shownReps
      .map((rep) => {
        const seatText = rep.district || rep.role || "At-Large";
        return `<button type="button" data-resolved-rep="${esc(rep.ocd_person_id || rep.id)}" data-jur-id="${esc(jid)}" class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-white border border-[#c67749]/40 hover:border-[#c67749] hover:shadow-xs text-xs font-semibold text-[#142834] transition cursor-pointer">
          <span class="text-[#c67749]">&#9733;</span><span>${esc(rep.name)}</span><span class="text-slate-500 font-normal">(${esc(seatText)})</span>
        </button>`;
      })
      .join("");

    const morePill =
      extraCount > 0
        ? `<button type="button" data-select-and-open="${esc(jid)}" class="inline-flex items-center px-2.5 py-1 rounded-lg bg-[#faf5eb] border border-[#1b3b4e]/20 hover:border-[#1b3b4e] text-xs font-semibold text-[#1b3b4e] cursor-pointer">+${extraCount} more</button>`
        : "";

    repGroups.push(`
      <div class="flex flex-col sm:flex-row sm:items-center gap-2 py-1.5 first:pt-0 last:pb-0">
        <div class="sm:w-56 shrink-0">
          <div class="text-xs font-bold text-[#1b3b4e] leading-tight">${esc(j.name)}</div>
          <div class="text-[10px] font-semibold uppercase tracking-wide text-slate-500">${esc(distHint ? distHint : "At-Large / Districtwide")}</div>
        </div>
        <div class="flex flex-wrap items-center gap-1.5 flex-1">${pillsHtml}${morePill}</div>
      </div>
    `);
  });

  const myRepsStrip = repGroups.length
    ? `<div class="pt-2.5 border-t border-[#1b3b4e]/10 space-y-2">
         <div class="text-[11px] font-bold uppercase tracking-wider text-[#9c5128]">Your Local Reps</div>
         <div class="divide-y divide-[#1b3b4e]/10">${repGroups.join("")}</div>
       </div>`
    : "";

  const fedHtml = loc.federalDistricts.length
    ? `<div class="text-xs text-[#142834]/75 pt-1 space-y-1">
         ${loc.federalDistricts
           .map((f) => {
             const info = AppState.federalCo?.[f.id] || {};
             const label = info.district_label || f.name;
             const repPart = info.representative_name
               ? ` — Rep. <strong>${esc(info.representative_name)}</strong>${info.party ? ` (${esc(info.party)})` : ""}`
               : "";
             const linkUrl =
               info.congress_url ||
               "https://www.house.gov/representatives/find-your-representative";
             return `<div>Federal overlay: <strong>${esc(label)}</strong>${repPart} — <a href="${esc(linkUrl)}" target="_blank" rel="noopener noreferrer" class="text-[#366a8a] font-semibold hover:underline">Find Your U.S. Rep ↗</a></div>`;
           })
           .join("")}
       </div>`
    : "";

  panel.innerHTML = `
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <div class="text-[11px] font-bold uppercase tracking-wider text-[#366a8a]">
          Resolved Location &amp; Overlapping Governments
        </div>
        <h2 class="text-base font-bold text-[#142834] mt-0.5">
          ${esc(loc.label)} <span class="font-normal text-xs text-slate-500">(${loc.lat.toFixed(4)}, ${loc.lng.toFixed(4)})</span>
        </h2>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        ${
          activeMatches.length > 0 && anyUnselectedActive
            ? `<button type="button" id="addAllResolvedBtn" class="px-3 py-1.5 rounded-lg bg-[#1b3b4e] text-[#faf5eb] text-xs font-semibold hover:bg-[#366a8a] cursor-pointer">+ Add All Active (${activeMatches.length})</button>`
            : ""
        }
        ${
          AppState.selectedJurIds.size > 0
            ? `<button type="button" id="jumpToWorkspaceBtn" class="px-3 py-1.5 rounded-lg bg-[#c67749] text-[#faf5eb] text-xs font-semibold hover:bg-[#b56638] cursor-pointer">Explore Selected (${AppState.selectedJurIds.size}) ↓</button>`
            : ""
        }
        <button type="button" id="dismissResolvedBtn" class="text-xs text-slate-500 hover:text-slate-800 px-1.5 py-1 cursor-pointer">Dismiss ✕</button>
      </div>
    </div>
    <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">${cardsHtml}</div>
    ${myRepsStrip}
    ${fedHtml}
  `;

  panel.classList.remove("hidden");

  panel.querySelector("#dismissResolvedBtn")?.addEventListener("click", () => {
    AppState.resolvedLocation = null;
    panel.classList.add("hidden");
    if (AppState.locationMarker && AppState.map) {
      AppState.map.removeLayer(AppState.locationMarker);
      AppState.locationMarker = null;
    }
    if (AppState.map) {
      const c = AppState.map.getCenter();
      if (c.lat < 36.8 || c.lat > 41.2 || c.lng < -109.2 || c.lng > -101.9) {
        AppState.map.setView([39.85, -105.1], 8);
      }
    }
  });

  panel.querySelector("#requestUnmatchedLocBtn")?.addEventListener("click", (ev) => {
    const place = ev.currentTarget?.dataset?.reqPlace || loc.label || "Requested Community";
    if (window.CivicPulseIntake) {
      window.CivicPulseIntake.open({
        kind: "coverage",
        jurisdictionId: "",
        jurisdictionName: place,
        details: `Address / Map lookup: ${loc.label || place} (${Number(loc.lat).toFixed(4)}, ${Number(loc.lng).toFixed(4)})`,
      });
    } else {
      window.open(buildGithubRequestUrl({ name: place, ocdId: "", level: "city", portalUrl: "" }), "_blank", "noopener,noreferrer");
    }
  });

  panel.querySelector("#addAllResolvedBtn")?.addEventListener("click", () => {
    activeMatches.forEach((j) => AppState.selectedJurIds.add(jurIdOf(j)));
    persistState();
    onSelectionChanged(true);
  });

  panel.querySelector("#jumpToWorkspaceBtn")?.addEventListener("click", () => {
    document.getElementById("workspaceSection")?.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  panel.querySelectorAll("[data-resolved-rep]").forEach((btn) => {
    btn.addEventListener("click", () => openRepModal(btn.dataset.jurId, btn.dataset.resolvedRep));
  });
  panel.querySelectorAll("[data-toggle-jur]").forEach((btn) => {
    btn.addEventListener("click", () => toggleJurisdiction(btn.dataset.toggleJur, false));
  });

  panel.querySelectorAll("[data-select-and-open]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const jid = btn.dataset.selectAndOpen;
      if (!AppState.selectedJurIds.has(jid)) {
        AppState.selectedJurIds.add(jid);
        persistState();
      }
      onSelectionChanged(true);
    });
  });
}

async function handleAddressSubmit(e) {
  e.preventDefault();
  const q = (document.getElementById("addressInput")?.value || "").trim();
  if (!q) return;
  const btn = document.getElementById("addressLookupBtn");
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Locating...";

  const tryDirectoryFallback = () => {
    const ql = q.toLowerCase();
    const hit = AppState.jurisdictions.find((j) =>
      String(j.name || "").toLowerCase().includes(ql)
    );
    if (hit && (hit.lat || hit.latitude)) {
      const lat = Number(hit.lat ?? hit.latitude);
      const lng = Number(hit.lng ?? hit.longitude);
      AppState.map?.setView([lat, lng], 11);
      resolvePoint(lat, lng, hit.name);
      return true;
    }
    return false;
  };

  try {
    const hasExplicitStateOrZip =
      /\b(AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)\b|\bcolorado\b|\b\d{5}\b/i.test(
        q
      );
    const queryAddr = hasExplicitStateOrZip ? q : `${q}, CO`;

    // 1. Server-side Cloudflare Pages Function proxy to U.S. Census Geocoder (no CORS block)
    try {
      const res = await fetch(`/api/geocode?address=${encodeURIComponent(queryAddr)}`);
      if (res.ok) {
        const json = await res.json();
        if (json?.ok && json.found && Number.isFinite(Number(json.lat)) && Number.isFinite(Number(json.lng))) {
          const lat = Number(json.lat);
          const lng = Number(json.lng);
          AppState.map?.setView([lat, lng], 12);
          resolvePoint(lat, lng, json.matchedAddress || q);
          return;
        }
      }
    } catch {
      // Fall through to CORS-enabled Nominatim geocoder
    }

    // 2. Fallback: CORS-enabled OpenStreetMap Nominatim (works in local preview & offline from Pages Functions)
    try {
      const nomUrl = `https://nominatim.openstreetmap.org/search?format=json&limit=1&countrycodes=us&q=${encodeURIComponent(
        queryAddr
      )}`;
      const nRes = await fetch(nomUrl, { headers: { Accept: "application/json" } });
      if (nRes.ok) {
        const nJson = await nRes.json();
        const first = Array.isArray(nJson) ? nJson[0] : null;
        if (first && first.lat && first.lon) {
          const lat = Number(first.lat);
          const lng = Number(first.lon);
          AppState.map?.setView([lat, lng], 12);
          resolvePoint(lat, lng, first.display_name || q);
          return;
        }
      }
    } catch {
      // Fall through to local directory lookup
    }

    // 3. Always try matching a city/county/school district name from the loaded directory
    if (tryDirectoryFallback()) return;

    alert("Address not found. Try a full Colorado street address or click directly on the map.");
  } catch {
    if (!tryDirectoryFallback()) {
      alert("Could not reach the address geocoder right now. Please click anywhere on the map instead.");
    }
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

function handleUseMyLocation() {
  if (!navigator.geolocation) {
    alert("Geolocation is not supported by your browser. Click anywhere on the map instead.");
    return;
  }
  const btn = document.getElementById("useMyLocationBtn");
  const orig = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = "Locating...";

  navigator.geolocation.getCurrentPosition(
    (pos) => {
      btn.disabled = false;
      btn.innerHTML = orig;
      const lat = pos.coords.latitude;
      const lng = pos.coords.longitude;
      AppState.map?.setView([lat, lng], 12);
      resolvePoint(lat, lng, "My Current Location");
    },
    (err) => {
      btn.disabled = false;
      btn.innerHTML = orig;
      alert(
        err.code === 1
          ? "Location permission was denied. You can click anywhere on the map or enter an address instead."
          : "Unable to detect your location. Please click directly on the map instead."
      );
    },
    { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 }
  );
}

// ---------------------------------------------------------------------------
// Selection State Controller
// ---------------------------------------------------------------------------
function toggleJurisdiction(jid, scrollToWorkspace = false) {
  if (!jid) return;
  if (AppState.selectedJurIds.has(jid)) {
    AppState.selectedJurIds.delete(jid);
  } else {
    AppState.selectedJurIds.add(jid);
  }
  persistState();
  onSelectionChanged(scrollToWorkspace);
}

async function onSelectionChanged(scrollToWorkspace = false) {
  renderResolvedPanel();
  renderActiveDirectory();
  await renderWorkspace();
  if (scrollToWorkspace && AppState.selectedJurIds.size > 0) {
    document.getElementById("workspaceSection")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

// ---------------------------------------------------------------------------
// Stage 2: Unified Scoped Workspace (Controlled by ONE Filter Set)
// ---------------------------------------------------------------------------
function getScopedUpcomingItems() {
  const jSet = AppState.selectedJurIds;
  const byDate = new Map();

  function normMeetingKey(title) {
    return String(title || "")
      .toLowerCase()
      .replace(/\b\d{4}-\d{2}-\d{2}\b/g, " ")
      .replace(/[^a-z0-9]+/g, " ")
      .trim();
  }

  function add(dateStr, entry) {
    const key = (dateStr || "undated").slice(0, 10);
    if (!byDate.has(key)) byDate.set(key, []);
    const arr = byDate.get(key);
    const normTitle = normMeetingKey(entry.title);
    const existing = arr.find(
      (x) =>
        x.jurId === entry.jurId &&
        (normMeetingKey(x.title) === normTitle ||
          (x.url && entry.url && x.url === entry.url && normTitle.slice(0, 20) === normMeetingKey(x.title).slice(0, 20)))
    );

    if (existing) {
      if (!existing.kinds.includes(entry.kind)) {
        existing.kinds.push(entry.kind);
      }
      if (existing.kinds.includes("Agenda Preview") && existing.kinds.includes("Scheduled Meeting")) {
        existing.kinds = existing.kinds.filter((k) => k !== "Scheduled Meeting");
      }
      if ((entry.items || []).length > (existing.items || []).length) {
        existing.items = entry.items;
      }
      if (!existing.url && entry.url) {
        existing.url = entry.url;
      }
      if ((entry.title || "").length > (existing.title || "").length) {
        existing.title = entry.title;
      }
      return;
    }

    arr.push({ ...entry, kinds: [entry.kind] });
  }

  AppState.upcomingMeetings.forEach((m) => {
    const jid = m.jurisdiction_id || m.ocd_division_id;
    if (!jSet.has(jid)) return;
    add(m.meeting_date || m.date, {
      date: (m.meeting_date || m.date || "").slice(0, 10),
      jurId: jid,
      jurName: m.jurisdiction_name || getJurisdictionById(jid)?.name || jid,
      title: cleanMeetingTitle(m.title, m.doc_type),
      kind: "Scheduled Meeting",
      url: normalizeHumanPortalUrl(m.source_url || m.portal_url || getJurisdictionById(jid)?.portal_url || ""),
      items: [],
    });
  });

  AppState.agendaPreviews.forEach((p) => {
    const jid = p.jurisdiction_id || p.ocd_division_id;
    if (!jSet.has(jid)) return;
    add(p.meeting_date, {
      date: (p.meeting_date || "").slice(0, 10),
      jurId: jid,
      jurName: p.jurisdiction_name || getJurisdictionById(jid)?.name || jid,
      title: cleanMeetingTitle(p.meeting_title || p.title, "agenda"),
      kind: "Agenda Preview",
      url: normalizeHumanPortalUrl(p.source_url || getJurisdictionById(jid)?.portal_url || ""),
      items: p.items || [],
    });
  });

  AppState.earlyWarnings.forEach((w) => {
    const jid = w.jurisdiction_id || w.ocd_division_id;
    if (!jSet.has(jid)) return;
    add(w.meeting_date || w.date, {
      date: (w.meeting_date || w.date || "").slice(0, 10),
      jurId: jid,
      jurName: w.jurisdiction_name || getJurisdictionById(jid)?.name || jid,
      title: cleanMeetingTitle(w.title, "agenda"),
      kind: "Planning & Zoning Signal",
      url: normalizeHumanPortalUrl(w.source_url || getJurisdictionById(jid)?.portal_url || ""),
      items: [],
    });
  });

  return byDate;
}

async function renderWorkspace() {
  if (window.CivicPulseCoverage) window.CivicPulseCoverage.renderForJurisdictions(Array.from(AppState.selectedJurIds || []));
  const ws = document.getElementById("workspaceSection");
  if (!ws) return;

  const selectedJurs = Array.from(AppState.selectedJurIds)
    .map((id) => getJurisdictionById(id))
    .filter((j) => j && j.status === "active");

  if (!selectedJurs.length) {
    ws.classList.add("hidden");
    return;
  }

  ws.classList.remove("hidden");

  // Active Filter Chips
  const chipsEl = document.getElementById("activeFilterChips");
  chipsEl.innerHTML = selectedJurs
    .map((j) => {
      const jid = jurIdOf(j);
      const portal = normalizeHumanPortalUrl(j.portal_url);
      return `
        <span class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-[#1b3b4e] text-[#faf5eb] text-xs font-semibold shadow-xs">
          <span>${esc(j.name)}</span>
          ${
            portal
              ? `<a href="${esc(portal)}" target="_blank" rel="noopener noreferrer" class="text-[#faf5eb]/75 hover:text-white text-[11px]" title="Official Portal">↗</a>`
              : ""
          }
          <button type="button" data-remove-chip="${esc(jid)}" class="ml-0.5 text-[#faf5eb]/75 hover:text-white font-bold cursor-pointer" title="Remove from filter">×</button>
        </span>
      `;
    })
    .join("");

  chipsEl.querySelectorAll("[data-remove-chip]").forEach((btn) => {
    btn.addEventListener("click", () => toggleJurisdiction(btn.dataset.removeChip, false));
  });

  // Load JSON payloads for all selected jurisdictions in parallel
  const payloads = await Promise.all(selectedJurs.map((j) => loadJurPayload(jurIdOf(j))));

  // Collect all scoped reps and events
  const scopedReps = [];
  const scopedEvents = [];
  payloads.forEach((payload, i) => {
    if (!payload) return;
    const jMeta = selectedJurs[i];
    const jid = jurIdOf(jMeta);
    const distHint = AppState.resolvedLocation?.districtHints?.get(jid) || "";

    getEntitiesFromPayload(payload).forEach((rep) => {
      const repDist = String(rep.district || "").trim().toLowerCase();
      const repRole = String(rep.role || "").trim().toLowerCase();
      const hintLow = distHint.trim().toLowerCase();
      const isCitywideMayor = /\bmayor\b/.test(repRole) && !/pro\s*tem/.test(repRole);
      const isMyRep =
        Boolean(hintLow) &&
        ((Boolean(repDist) && (repDist.includes(hintLow) || hintLow.includes(repDist))) ||
          repDist.includes("at-large") ||
          isCitywideMayor);
      scopedReps.push({ rep, jurId: jid, jurName: jMeta.name, isMyRep });
    });

    getEventsFromPayload(payload).forEach((ev) => {
      scopedEvents.push({
        ...ev,
        _jurId: jid,
        _jurName: jMeta.name,
        _date: String(ev.meeting_date || ev.date || "").slice(0, 10),
        _topic: ev.topic || ev.event_type || "General",
        _impact: Math.round(Number(ev.impact_score ?? 0)),
        _votes: normalizeEventVotes(ev),
      });
    });
  });

  // Sort "Your Rep" first, then by jurisdiction + name
  scopedReps.sort((a, b) => {
    if (a.isMyRep !== b.isMyRep) return a.isMyRep ? -1 : 1;
    if (a.jurName !== b.jurName) return a.jurName.localeCompare(b.jurName);
    return String(a.rep.name || "").localeCompare(String(b.rep.name || ""));
  });

  const upcomingByDate = getScopedUpcomingItems();
  let upcomingTotal = 0;
  upcomingByDate.forEach((arr) => {
    upcomingTotal += arr.length;
  });

  // Update tab badges & active styles
  document.getElementById("tabCountReps").textContent = String(scopedReps.length);
  document.getElementById("tabCountBefore").textContent = String(upcomingTotal);
  document.getElementById("tabCountVotes").textContent = String(scopedEvents.length);

  document.querySelectorAll(".ws-tab").forEach((btn) => {
    const isAct = btn.dataset.wsTab === AppState.activeTab;
    btn.className = isAct
      ? "ws-tab pb-3 px-1 border-b-2 border-[#c67749] text-[#1b3b4e] transition cursor-pointer"
      : "ws-tab pb-3 px-1 border-b-2 border-transparent text-[#142834]/60 hover:text-[#1b3b4e] transition cursor-pointer";
  });

  const body = document.getElementById("workspaceTabContent");
  if (AppState.activeTab === "reps") {
    renderTabReps(body, scopedReps);
  } else if (AppState.activeTab === "before") {
    renderTabBeforeTheVote(body, upcomingByDate);
  } else if (AppState.activeTab === "votes") {
    renderTabVotesRadar(body, scopedEvents);
  } else {
    renderTabAlignment(body, selectedJurs, scopedReps);
  }
}

// ---------------------------------------------------------------------------
// Tab 1: Clickable Representative Bubbles (Contact Info Lives at Rep Level)
// ---------------------------------------------------------------------------
function renderTabReps(container, scopedReps) {
  if (!scopedReps.length) {
    container.innerHTML = `
      <div class="cp-card p-6 text-sm text-slate-600">
        Representative rosters are currently pending ingestion for the selected jurisdiction(s).
      </div>
    `;
    return;
  }

  const groupedReps = new Map();
  scopedReps.forEach((item) => {
    const key = item.jurId || item.jurName || "other";
    if (!groupedReps.has(key)) {
      groupedReps.set(key, { jurId: item.jurId, jurName: item.jurName || "Jurisdiction", items: [] });
    }
    groupedReps.get(key).items.push(item);
  });

  const cleanInitials = (name) => {
    const stripped = String(name || "")
      .replace(/^(?:dr|mr|mrs|ms|hon|mayor|council\s*member|commissioner|director)\.?\s+/i, "")
      .trim();
    return initialsFor(stripped || name);
  };

  const renderRepCard = ({ rep, jurId, jurName, isMyRep }) => {
    const pid = rep.ocd_person_id || rep.id;
    const stats = rep.metrics || rep.stats || {};
    const tv = Number(stats.total_votes ?? 0);
    const rawDist = String(rep.district || "").trim();
    const cleanDist = /^district$/i.test(rawDist) ? "" : rawDist;
    const avatar = rep.photo_url
      ? `<img onerror="window.__cpImgFallback(this)" src="${esc(rep.photo_url)}" alt="${esc(rep.name)}" class="w-11 h-11 rounded-full object-cover border border-slate-200 shrink-0" />`
      : `<span class="w-11 h-11 rounded-full bg-[#1b3b4e] text-[#faf5eb] text-xs font-bold inline-flex items-center justify-center shrink-0">${esc(cleanInitials(rep.name))}</span>`;

    return `
      <button
        type="button"
        data-open-rep="${esc(pid)}"
        data-jur-id="${esc(jurId)}"
        class="text-left cp-card p-4 hover:border-[#c67749] hover:shadow-md transition flex flex-col justify-between gap-3 cursor-pointer ${
          isMyRep ? "ring-2 ring-[#c67749]/40 bg-[#fffdf9]" : ""
        }"
      >
        <div class="flex items-start gap-3">
          ${avatar}
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="text-sm font-bold text-[#142834] break-words">${esc(rep.name)}</span>
              ${
                isMyRep
                  ? `<span class="px-2 py-0.5 rounded-full text-[10px] font-bold bg-[#c67749]/15 text-[#9c5128]">&#9733; Your Rep</span>`
                  : ""
              }
            </div>
            <div class="text-xs text-[#366a8a] font-medium mt-0.5">
              ${esc(rep.role || "Member")}${cleanDist ? ` &bull; ${esc(cleanDist)}` : ""}
            </div>
            <div class="text-[11px] text-slate-500 mt-0.5">${esc(jurName)}</div>
          </div>
        </div>

        ${
          rep.bio_summary
            ? `<p class="text-xs text-slate-600 leading-relaxed">${esc(rep.bio_summary.slice(0, 150))}${rep.bio_summary.length > 150 ? "&hellip;" : ""}</p>`
            : ""
        }

        <div class="pt-2.5 border-t border-slate-100 flex items-center justify-between text-xs text-slate-600">
          ${
            tv > 0
              ? `<span>Attendance: <strong>${stats.attendance_rate ?? 100}%</strong> &bull; Impact: <strong>${Math.round(stats.avg_impact_score ?? 0)}</strong></span>`
              : `<span class="px-2 py-0.5 rounded bg-amber-50 text-amber-800 font-medium">Pending roll-call votes</span>`
          }
          <span class="text-[#366a8a] font-semibold shrink-0 ml-2">Profile &amp; Contact &rarr;</span>
        </div>
      </button>
    `;
  };

  const cards = Array.from(groupedReps.values())
    .map((grp) => `
      <section class="space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[#1b3b4e]/15">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-bold text-[#142834]">${esc(grp.jurName)}</h3>
            <span class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-[#1b3b4e]/10 text-[#1b3b4e]">${grp.items.length} ${grp.items.length === 1 ? "representative" : "representatives"}</span>
          </div>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
          ${grp.items.map(renderRepCard).join("")}
        </div>
      </section>
    `)
    .join("");

  const parityNotes = [];
  Array.from(AppState.selectedJurIds).forEach((jid) => {
    const jm = getJurisdictionById(jid);
    (jm?.parity?.notes || []).forEach((n) => parityNotes.push(`<strong>${esc(jm.name)}:</strong> ${esc(n)}`));
  });
  const parityBanner = parityNotes.length
    ? `<div id="cpV51ParityBanner" class="p-3 rounded-xl bg-[#f4ecdc]/80 border border-[#1b3b4e]/15 text-xs text-[#142834]/85 space-y-1">${parityNotes.map((n) => `<div>&#8505;&#65039; ${n}</div>`).join("")}</div>`
    : "";
  const digestUrl = AppState.siteConfig?.weekly_digest_url || "";
  const digestBtn = digestUrl
    ? `<a href="${esc(digestUrl)}" target="_blank" rel="noopener noreferrer" class="shrink-0 px-3 py-1.5 rounded-lg bg-[#c67749] text-[#faf5eb] hover:bg-[#b56638] text-xs font-semibold">&#9993;&#65039; Email Alerts for These Jurisdictions</a>`
    : `<button type="button" data-open-modal="alertsModal" class="shrink-0 px-3 py-1.5 rounded-lg bg-[#1b3b4e] text-[#faf5eb] hover:bg-[#366a8a] text-xs font-semibold cursor-pointer">&#9993;&#65039; Email Alerts for These Jurisdictions</button>`;

  container.innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="text-xs text-[#142834]/75">
        Click any representative to open their full profile: direct email/phone, voting-record summary, floor comments, metrics, and roll-call log.
      </div>
      ${digestBtn}
    </div>
    ${parityBanner}
    <div class="space-y-6">${cards}</div>
  `;

  container.querySelectorAll("[data-open-modal]").forEach((btn) => { btn.addEventListener("click", () => openModal(btn.dataset.openModal)); });
  container.querySelectorAll("[data-open-rep]").forEach((btn) => {
    btn.addEventListener("click", () => openRepModal(btn.dataset.jurId, btn.dataset.openRep));
  });
  container.querySelectorAll("[data-open-bill]").forEach((btn) => {
    btn.addEventListener("click", () => openBillModal(btn.dataset.jurId, btn.dataset.openBill));
  });
}

// ---------------------------------------------------------------------------
// Tab 2: Before the Vote (Date-First Grouped, Zero Cut-Off Cards, .ics Export)
// ---------------------------------------------------------------------------
function downloadIcsEvent(entry) {
  const dt = String(entry.date || "").replace(/-/g, "");
  if (dt.length !== 8) return;
  const ics = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//CivicPulse//Local Meetings//EN",
    "BEGIN:VEVENT",
    `DTSTART;VALUE=DATE:${dt}`,
    `SUMMARY:${entry.jurName} — ${entry.title}`,
    `DESCRIPTION:${entry.kind}${entry.url ? `\\nOfficial Agenda: ${entry.url}` : ""}`,
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");
  const blob = new Blob([ics], { type: "text/calendar;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `civicpulse_${dt}.ics`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function renderTabBeforeTheVote(container, upcomingByDate) {
  const allDates = Array.from(upcomingByDate.keys()).sort();
  if (!allDates.length) {
    container.innerHTML = `
      <div class="cp-card p-6 text-sm text-slate-600 space-y-2">
        <div class="font-bold text-[#142834]">No upcoming agendas or P&amp;Z hearings currently posted for your selected jurisdiction(s).</div>
        <p class="text-xs">Switch to <strong>Votes &amp; Topic Radar</strong> to review recently completed roll-call votes, or click any jurisdiction chip's <strong>↗</strong> icon to open its official calendar.</p>
      </div>
    `;
    return;
  }

  const cutoff = new Date();
  cutoff.setDate(cutoff.getDate() + 60);
  const cutoffIso = cutoff.toISOString().slice(0, 10);
  const nearDates = allDates.filter((dt) => dt <= cutoffIso);
  const farDates = allDates.filter((dt) => dt > cutoffIso);
  const farMeetingCount = farDates.reduce((sum, dt) => sum + (upcomingByDate.get(dt)?.length || 0), 0);
  const showFar = Boolean(AppState.showFarFutureMeetings);
  const dates = showFar ? allDates : nearDates;

  const windowBannerHtml = farDates.length
    ? `
      <div class="cp-card px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-700 bg-[#faf5eb]/70">
        <span>
          ${
            showFar
              ? `Showing all upcoming dates, including <strong>${farMeetingCount}</strong> far-future meeting${farMeetingCount === 1 ? "" : "s"} beyond 60 days.`
              : `Showing the next <strong>60 days</strong> (through ${esc(cutoffIso)}). <strong>${farMeetingCount}</strong> far-future placeholder meeting${farMeetingCount === 1 ? "" : "s"} hidden.`
          }
        </span>
        <button type="button" data-toggle-far-future class="px-2.5 py-1 rounded-lg border border-[#1b3b4e]/25 bg-white hover:bg-[#f4ecdc] font-semibold text-[#1b3b4e] cursor-pointer">
          ${showFar ? "Next 60 days only" : `Show far-future dates (+${farMeetingCount})`}
        </button>
      </div>
    `
    : "";

  if (!dates.length) {
    container.innerHTML = `
      ${windowBannerHtml}
      <div class="cp-card p-6 text-sm text-slate-600 space-y-2">
        <div class="font-bold text-[#142834]">No meetings posted in the next 60 days for your selected jurisdiction(s).</div>
        <p class="text-xs">Use <strong>Show far-future dates</strong> above to view longer-range placeholder meetings.</p>
      </div>
    `;
    const toggleBtn = container.querySelector("[data-toggle-far-future]");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        AppState.showFarFutureMeetings = !AppState.showFarFutureMeetings;
        renderTabBeforeTheVote(container, upcomingByDate);
      });
    }
    return;
  }

  const allEntries = [];
  const groupsHtml = dates
    .map((dt) => {
      const list = upcomingByDate.get(dt);
      const rows = list
        .map((m) => {
          const idx = allEntries.length;
          allEntries.push(m);
          const kindBadgesHtml = (m.kinds || [m.kind])
            .map((k) => {
              const cls =
                k === "Planning & Zoning Signal"
                  ? "bg-amber-100 text-amber-900"
                  : k === "Agenda Preview"
                  ? "bg-indigo-100 text-indigo-900"
                  : "bg-[#1b3b4e]/10 text-[#1b3b4e]";
              return `<span class="px-2 py-0.5 rounded-md text-[11px] font-semibold ${cls}">${esc(k)}</span>`;
            })
            .join("");

          const bullets = (m.items || [])
            .slice(0, 4)
            .map(
              (it) => `
              <li class="text-xs text-slate-700 leading-relaxed">
                <strong class="text-slate-900">${esc(it.title || it)}</strong>
                ${it.plain_summary ? ` — ${esc(it.plain_summary)}` : ""}
              </li>
            `
            )
            .join("");

          return `
            <div class="p-4 rounded-xl bg-[#faf5eb]/80 border border-[#1b3b4e]/12 space-y-2.5">
              <div class="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
                <div class="min-w-0 flex-1 space-y-1.5">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="px-2 py-0.5 rounded-md text-[11px] font-bold bg-white border border-[#1b3b4e]/15 text-[#1b3b4e]">${esc(m.jurName)}</span>
                    ${kindBadgesHtml}
                  </div>
                  <h4 class="text-sm sm:text-base font-bold text-[#142834] leading-snug break-words">${esc(m.title)}</h4>
                </div>
                <div class="flex flex-wrap items-center gap-2 shrink-0">
                  <button type="button" data-email-meeting-idx="${idx}" class="px-2.5 py-1.5 rounded-lg border border-[#c67749]/40 bg-white hover:bg-[#faf5eb] text-xs font-semibold text-[#9c5128] cursor-pointer">
                    &#9993;&#65039; Email Council
                  </button>
                  <button type="button" data-ics-idx="${idx}" class="px-2.5 py-1.5 rounded-lg border border-[#1b3b4e]/20 bg-white hover:bg-[#f4ecdc] text-xs font-semibold text-[#1b3b4e] cursor-pointer">
                    + Calendar (.ics)
                  </button>
                  ${
                    m.url
                      ? `<a href="${esc(m.url)}" target="_blank" rel="noopener noreferrer" class="px-3 py-1.5 rounded-lg bg-[#1b3b4e] text-[#faf5eb] hover:bg-[#366a8a] text-xs font-semibold">Open Agenda ↗</a>`
                      : ""
                  }
                </div>
              </div>
              ${bullets ? `<ul class="list-disc pl-5 space-y-1 pt-1 border-t border-[#1b3b4e]/10">${bullets}</ul>` : ""}
            </div>
          `;
        })
        .join("");

      return `
        <article class="cp-card p-5 space-y-3 shadow-xs">
          <div class="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-[#1b3b4e]/10">
            <h3 class="text-base font-bold text-[#142834]">📅 ${esc(formatDateHeading(dt))}</h3>
            <span class="text-xs font-semibold text-[#366a8a]">${list.length} meeting${list.length === 1 ? "" : "s"} on this date</span>
          </div>
          <div class="space-y-3">${rows}</div>
        </article>
      `;
    })
    .join("");

  container.innerHTML = windowBannerHtml + groupsHtml;
  const toggleBtn = container.querySelector("[data-toggle-far-future]");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      AppState.showFarFutureMeetings = !AppState.showFarFutureMeetings;
      renderTabBeforeTheVote(container, upcomingByDate);
    });
  }
  container.querySelectorAll("[data-email-meeting-idx]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = allEntries[Number(btn.dataset.emailMeetingIdx)];
      const p = await loadJurPayload(m.jurId);
      const reps = getEntitiesFromPayload(p);
      const repEmails = reps.map((r) => r.email).filter(Boolean);
      const oc = AppState.officialContacts?.[m.jurId] || {};
      const fallback = oc.council_comment_email || oc.council_email || getJurisdictionById(m.jurId)?.council_email || "";
      const toEmail = repEmails.length ? repEmails.join(",") : fallback;
      openCommentComposer({
        toEmail: toEmail || "",
        recipientName: `${m.jurName} Members`,
        jurName: m.jurName,
        measureTitle: `${m.title} (${m.date})`,
      });
    });
  });
  container.querySelectorAll("[data-ics-idx]").forEach((btn) => {
    btn.addEventListener("click", () => downloadIcsEvent(allEntries[Number(btn.dataset.icsIdx)]));
  });
}

// ---------------------------------------------------------------------------
// Tab 3: Votes & Topic Radar (Scoped to Selected Jurs + CSV Export)
// ---------------------------------------------------------------------------
function exportEventsCsv(events) {
  const header = ["Date", "Jurisdiction", "Topic", "Title", "Outcome", "Impact_Score", "QA_Status", "Source_URL"];
  const lines = [header.join(",")];
  events.forEach((ev) => {
    const row = [
      ev._date,
      ev._jurName,
      ev._topic,
      ev.title || "",
      ev.outcome || "",
      ev._impact,
      ev.qa_status || "verified",
      ev.source_url || "",
    ].map((cell) => `"${String(cell).replace(/"/g, '""')}"`);
    lines.push(row.join(","));
  });
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `civicpulse_filtered_votes_${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function renderTabVotesRadar(container, scopedEvents) {
  const topics = Array.from(new Set(scopedEvents.map((e) => e._topic))).sort();

  const computeFiltered = () => {
    const filtered = scopedEvents.filter((ev) => {
      if (AppState.votesTopic !== "all" && ev._topic !== AppState.votesTopic) return false;
      if (AppState.votesCommercialOnly && !COMMERCIAL_TOPICS.has(ev._topic)) return false;
      if (AppState.votesSearch.trim()) {
        const q = AppState.votesSearch.trim().toLowerCase();
        const hay = `${ev.title || ""} ${ev.plain_summary || ""} ${ev._topic} ${ev._jurName}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (AppState.votesSort === "impact_desc") {
      filtered.sort((a, b) => b._impact - a._impact || b._date.localeCompare(a._date));
    } else if (AppState.votesSort === "closest") {
      filtered.sort((a, b) => {
        const ta = Number(a.yes_count ?? 0) + Number(a.no_count ?? 0);
        const tb = Number(b.yes_count ?? 0) + Number(b.no_count ?? 0);
        if ((ta > 0) !== (tb > 0)) return ta > 0 ? -1 : 1;
        const ma = Math.abs(Number(a.yes_count ?? 0) - Number(a.no_count ?? 0));
        const mb = Math.abs(Number(b.yes_count ?? 0) - Number(b.no_count ?? 0));
        return ma - mb || b._impact - a._impact;
      });
    } else {
      filtered.sort((a, b) => b._date.localeCompare(a._date) || b._impact - a._impact);
    }
    return filtered;
  };

  let currentFiltered = computeFiltered();

  const renderCardsInto = (listEl, exportBtn) => {
    currentFiltered = computeFiltered();
    if (exportBtn) {
      exportBtn.textContent = `⬇ Export CSV (${currentFiltered.length})`;
    }
    const cardsHtml = currentFiltered.length
      ? currentFiltered
          .slice(0, 60)
          .map((ev) => {
            const isPassed = /pass|adopt|approv/i.test(String(ev.outcome || ""));
            const outcomeCls = isPassed
              ? "bg-emerald-50 text-emerald-800 border-emerald-200"
              : "bg-slate-100 text-slate-700 border-slate-200";
            const tally =
              ev.yes_count !== undefined && ev.no_count !== undefined && (ev.yes_count > 0 || ev.no_count > 0)
                ? ` (${ev.yes_count}-${ev.no_count})`
                : "";
            return `
              <article data-open-bill-card="${esc(ev.event_id)}" data-jur-id="${esc(ev._jurId)}" class="cp-card p-4 sm:p-5 hover:border-[#c67749] transition space-y-2.5 cursor-pointer">
                <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="font-bold text-[#142834]">${esc(formatDateHeading(ev._date))}</span>
                    <span class="px-2 py-0.5 rounded bg-[#f4ecdc] text-[#1b3b4e] font-semibold">${esc(ev._jurName)}</span>
                    <span class="px-2 py-0.5 rounded bg-blue-50 text-blue-800 font-medium">${esc(ev._topic)}</span>
                  </div>
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="px-2.5 py-0.5 rounded-full font-semibold border ${outcomeCls}">${esc(ev.outcome || "Recorded")}${tally}</span>
                    <span class="px-2.5 py-0.5 rounded-full bg-[#1b3b4e] text-[#faf5eb] font-bold">Impact ${ev._impact}/100</span>
                  </div>
                </div>
                <button type="button" data-open-bill="${esc(ev.event_id)}" data-jur-id="${esc(ev._jurId)}" class="text-left block w-full group cursor-pointer">
                  <h4 class="text-base font-bold text-[#142834] group-hover:text-[#366a8a] break-words">${esc(ev.title)}</h4>
                </button>
                ${ev.plain_summary ? `<p class="text-xs sm:text-sm text-slate-700 leading-relaxed">${esc(ev.plain_summary)}</p>` : ""}
                <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100 text-xs">
                  <div class="flex flex-wrap items-center gap-3 text-slate-500">
                    <span>QA: <strong class="text-emerald-700">${esc(ev.qa_status || "verified")}</strong></span>${ev._votes.length === 0 ? '<span class="px-2 py-0.5 rounded bg-slate-100 text-slate-600 font-medium">Voice / Consent Vote</span>' : ""}
                    ${ev.source_url ? `<a href="${esc(ev.source_url)}" target="_blank" rel="noopener noreferrer" class="text-[#366a8a] font-semibold hover:underline">Official Record ↗</a>` : ""}
                  </div>
                  <button type="button" data-open-bill="${esc(ev.event_id)}" data-jur-id="${esc(ev._jurId)}" class="text-[#c67749] font-semibold hover:underline cursor-pointer">
                    Inspect Roll Call &amp; Quotes →
                  </button>
                </div>
              </article>
            `;
          })
          .join("")
      : `<div class="cp-card p-6 text-sm text-slate-600">No recorded measures match your current filter. Try clearing the topic filter or selecting another jurisdiction.</div>`;

    listEl.innerHTML = cardsHtml;
    listEl.querySelectorAll("[data-open-bill]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openBillModal(btn.dataset.jurId, btn.dataset.openBill);
      });
    });
    listEl.querySelectorAll("[data-open-bill-card]").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest("a, button")) return;
        openBillModal(card.dataset.jurId, card.dataset.openBillCard);
      });
    });
  };

  container.innerHTML = `
    <div class="cp-card p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-2 flex-1">
        <input
          id="wsVotesSearchInput"
          type="search"
          value="${esc(AppState.votesSearch)}"
          placeholder="Filter measures by keyword (e.g. zoning, water, budget)..."
          class="flex-1 min-w-[200px] rounded-xl border border-[#1b3b4e]/25 bg-[#faf5eb]/60 px-3 py-1.5 text-xs sm:text-sm focus:bg-white focus:border-[#c67749] focus:outline-none"
        />
        <select id="wsVotesTopicSelect" class="rounded-xl border border-[#1b3b4e]/25 bg-white px-3 py-1.5 text-xs font-semibold text-[#1b3b4e]">
          <option value="all">All Topics (${scopedEvents.length})</option>
          ${topics.map((t) => `<option value="${esc(t)}" ${AppState.votesTopic === t ? "selected" : ""}>${esc(t)}</option>`).join("")}
        </select>
        <label class="inline-flex items-center gap-1.5 text-xs font-semibold text-[#1b3b4e] cursor-pointer px-2">
          <input id="wsCommercialOnlyToggle" type="checkbox" ${AppState.votesCommercialOnly ? "checked" : ""} class="rounded" />
          <span>Commercial / Regulatory Only</span>
        </label>
      </div>
      <div class="flex items-center gap-2 shrink-0">
        <select id="wsVotesSortSelect" class="rounded-xl border border-[#1b3b4e]/25 bg-white px-3 py-1.5 text-xs font-semibold text-[#1b3b4e]">
          <option value="date_desc" ${AppState.votesSort === "date_desc" ? "selected" : ""}>Newest First</option>
          <option value="impact_desc" ${AppState.votesSort === "impact_desc" ? "selected" : ""}>Highest Impact</option>
          <option value="closest" ${AppState.votesSort === "closest" ? "selected" : ""}>Closest Margin</option>
        </select>
        <button type="button" id="wsExportCsvBtn" class="px-3 py-1.5 rounded-xl bg-[#1b3b4e] text-[#faf5eb] hover:bg-[#366a8a] text-xs font-semibold cursor-pointer">
          ⬇ Export CSV (${currentFiltered.length})
        </button>
      </div>
    </div>
    <div id="wsVotesList" class="space-y-3"></div>
  `;

  const listEl = container.querySelector("#wsVotesList");
  const exportBtn = container.querySelector("#wsExportCsvBtn");
  renderCardsInto(listEl, exportBtn);

  container.querySelector("#wsVotesSearchInput")?.addEventListener("input", (e) => {
    AppState.votesSearch = e.target.value;
    renderCardsInto(listEl, exportBtn);
  });
  container.querySelector("#wsVotesTopicSelect")?.addEventListener("change", (e) => {
    AppState.votesTopic = e.target.value;
    renderCardsInto(listEl, exportBtn);
  });
  container.querySelector("#wsCommercialOnlyToggle")?.addEventListener("change", (e) => {
    AppState.votesCommercialOnly = e.target.checked;
    renderCardsInto(listEl, exportBtn);
  });
  container.querySelector("#wsVotesSortSelect")?.addEventListener("change", (e) => {
    AppState.votesSort = e.target.value;
    renderCardsInto(listEl, exportBtn);
  });
  exportBtn?.addEventListener("click", () => exportEventsCsv(currentFiltered));
}

// ---------------------------------------------------------------------------
// Tab 4: Alignment & Representative Accountability Metrics
// ---------------------------------------------------------------------------
function renderTabAlignment(container, selectedJurs, scopedReps) {
  const alignMap = AppState.alignmentMatrix?.jurisdictions || AppState.alignmentMatrix?.by_jurisdiction || {};
  const alignBlocks = selectedJurs
    .map((j) => {
      const jid = jurIdOf(j);
      const a = alignMap[jid];
      if (!a) return "";
      const pairs = (a.most_divergent_pairs || a.divergent_pairs || []).slice(0, 4);
      const recentSplits = (a.recent_split_votes || []).slice(0, 3);
      const splitCount = a.split_events ?? a.split_vote_count ?? a.split_votes ?? 0;
      const unanRate =
        a.unanimity_rate !== undefined
          ? `${Math.round(a.unanimity_rate)}%`
          : a.split_rate_pct !== undefined
          ? `${Math.round(100 - Number(a.split_rate_pct))}%`
          : "—";
      return `
        <div class="cp-card p-4 sm:p-5 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="text-base font-bold text-[#142834]">${esc(j.name)} — Council Split Votes</h3>
            <span class="text-xs font-semibold px-2.5 py-1 rounded-full bg-[#f4ecdc] text-[#1b3b4e]">
              ${splitCount} Split Vote${splitCount === 1 ? "" : "s"} • Unanimity ${unanRate}
            </span>
          </div>
          ${
            pairs.length
              ? `<div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
                  ${pairs
                    .map(
                      (p) => `
                      <div class="p-3 rounded-xl bg-[#faf5eb] border border-[#1b3b4e]/12 flex items-center justify-between gap-2">
                        <span class="font-semibold text-[#142834]">${esc(p.rep_a || p.member_a || p.a)} &amp; ${esc(p.rep_b || p.member_b || p.b)}</span>
                        <span class="font-bold text-[#c67749]">${Math.round(p.agreement_pct ?? p.agreement_rate ?? 0)}% agree</span>
                      </div>
                    `
                    )
                    .join("")}
                </div>`
              : recentSplits.length
              ? `<div class="space-y-2 text-xs">
                  <div class="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Notable Recent Split Votes</div>
                  ${recentSplits
                    .map(
                      (sv) => `
                      <button type="button" data-open-bill="${esc(sv.event_id)}" data-jur-id="${esc(jid)}" class="w-full text-left p-2.5 rounded-xl bg-[#faf5eb] border border-[#1b3b4e]/12 hover:border-[#c67749] flex items-center justify-between gap-2 cursor-pointer">
                        <span class="font-semibold text-[#142834] truncate">${esc(sv.meeting_date || "")} — ${esc(sv.title || "")}</span>
                        <span class="shrink-0 font-bold text-[#c67749]">${esc(sv.tally || sv.outcome || "")}</span>
                      </button>
                    `
                    )
                    .join("")}
                </div>`
              : `<p class="text-xs text-slate-500">Not enough contested split votes yet to compute pairwise divergence.</p>`
          }
        </div>
      `;
    })
    .filter(Boolean)
    .join("");

  const rowsHtml = scopedReps
    .map(({ rep, jurId, jurName }) => {
      const pid = rep.ocd_person_id || rep.id;
      const st = rep.metrics || rep.stats || {};
      const tv = Number(st.total_votes ?? 0);
      return `
        <tr class="hover:bg-[#faf5eb]/70">
          <td class="py-3 px-4">
            <button type="button" data-open-rep="${esc(pid)}" data-jur-id="${esc(jurId)}" class="font-bold text-[#366a8a] hover:underline text-left cursor-pointer">
              ${esc(rep.name)}
            </button>
            <div class="text-[11px] text-slate-500">${esc(jurName)}</div>
          </td>
          <td class="py-3 px-4 text-xs text-slate-700">${esc(rep.district || "At-Large")}</td>
          <td class="py-3 px-4 text-xs font-semibold">${tv > 0 ? tv : "Pending"}</td>
          <td class="py-3 px-4 text-xs font-semibold">${tv > 0 ? `${st.attendance_rate ?? 100}%` : "—"}</td>
          <td class="py-3 px-4 text-xs font-semibold text-[#1b3b4e]">${tv > 0 ? `${Math.round(st.avg_impact_score ?? 0)}/100` : "—"}</td>
          <td class="py-3 px-4 text-xs font-semibold text-[#c67749]">${st.pivotal_votes ?? 0}</td>
        </tr>
      `;
    })
    .join("");

  container.innerHTML = `
    ${alignBlocks}
    <div class="cp-card overflow-x-auto shadow-xs">
      <table class="w-full text-left border-collapse text-sm">
        <thead>
          <tr class="bg-[#f4ecdc] border-b border-[#1b3b4e]/15 text-[11px] uppercase tracking-wider text-[#1b3b4e]">
            <th class="py-3 px-4">Representative (Click for Profile)</th>
            <th class="py-3 px-4">District</th>
            <th class="py-3 px-4">Votes</th>
            <th class="py-3 px-4">Attendance</th>
            <th class="py-3 px-4">Avg Impact</th>
            <th class="py-3 px-4">Pivotal</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100">${rowsHtml}</tbody>
      </table>
    </div>
  `;

  container.querySelectorAll("[data-open-rep]").forEach((btn) => {
    btn.addEventListener("click", () => openRepModal(btn.dataset.jurId, btn.dataset.openRep));
  });
  container.querySelectorAll("[data-open-bill]").forEach((btn) => {
    btn.addEventListener("click", () => openBillModal(btn.dataset.jurId, btn.dataset.openBill));
  });
}

// ---------------------------------------------------------------------------
// Representative Profile Modal (Contact, Photo, AI Bio, Comments & Votes)
// ---------------------------------------------------------------------------
async function openRepModal(jurId, personId) {
  const payload = await loadJurPayload(jurId);
  if (!payload) return;
  const jur = payload.jurisdiction || getJurisdictionById(jurId) || {};
  const rep = getEntitiesFromPayload(payload).find((r) => (r.ocd_person_id || r.id) === personId);
  if (!rep) return;

  history.replaceState(null, "", `#/rep/${encodeURIComponent(jurId)}/${encodeURIComponent(personId)}`);

  const repVotes = [];
  getEventsFromPayload(payload).forEach((ev) => {
    const vList = normalizeEventVotes(ev);
    const hit = vList.find((v) => v.entity_id === personId);
    if (hit) {
      repVotes.push({
        event_id: ev.event_id,
        title: ev.title,
        date: String(ev.meeting_date || ev.date || "").slice(0, 10),
        topic: ev.topic || ev.event_type || "General",
        outcome: ev.outcome || "",
        impact_score: Math.round(Number(ev.impact_score ?? 0)),
        source_url: ev.source_url || "",
        ...hit,
      });
    }
  });
  repVotes.sort((a, b) => b.date.localeCompare(a.date));

  const stats = rep.metrics || rep.stats || {};
  const totalVotes = Number(stats.total_votes ?? repVotes.length);
  const attendance = totalVotes > 0 ? `${stats.attendance_rate ?? 100}%` : "Pending";
  const avgImpact = totalVotes > 0 ? `${Math.round(stats.avg_impact_score ?? 0)}/100` : "—";
  const pivotal = stats.pivotal_votes ?? repVotes.filter((v) => v.is_pivotal).length;

  const oc = AppState.officialContacts?.[jurId] || {};
  const repEmail = cleanContactEmail(rep.email);
  const fallbackEmail = cleanContactEmail(oc.council_comment_email || oc.council_email || jur.council_email);
  const directEmail = repEmail || fallbackEmail;
  const repPhone = cleanContactPhone(rep.phone);
  const officialUrl = normalizeHumanPortalUrl(rep.website_url || rep.website || jur.roster_url || jur.portal_url);

  const contactBtns = [];
  if (directEmail) {
    contactBtns.push(
      `<button type="button" id="repDraftCommentBtn" class="px-3.5 py-1.5 rounded-lg bg-[#1b3b4e] text-[#faf5eb] hover:bg-[#366a8a] text-xs font-semibold cursor-pointer">✉️ Draft Email to ${esc(repEmail ? rep.name : "Council Office")}</button>`
    );
  }
  if (repPhone) {
    contactBtns.push(
      `<a href="tel:${esc(repPhone)}" class="px-3 py-1.5 rounded-lg border border-[#1b3b4e]/25 bg-white hover:bg-[#f4ecdc] text-[#1b3b4e] text-xs font-semibold">📞 ${esc(repPhone)}</a>`
    );
  }
  if (officialUrl) {
    contactBtns.push(
      `<a href="${esc(officialUrl)}" target="_blank" rel="noopener noreferrer" class="px-3 py-1.5 rounded-lg border border-[#1b3b4e]/25 bg-white hover:bg-[#f4ecdc] text-[#1b3b4e] text-xs font-semibold">Official Page ↗</a>`
    );
  }

  const avatar = rep.photo_url
    ? `<img onerror="window.__cpImgFallback(this)" src="${esc(rep.photo_url)}" alt="${esc(rep.name)}" class="w-16 h-16 rounded-2xl object-cover border border-slate-200 shrink-0" />`
    : `<div class="w-16 h-16 rounded-2xl bg-[#1b3b4e] text-[#faf5eb] text-xl font-bold flex items-center justify-center shrink-0">${esc(initialsFor(rep.name))}</div>`;

  const bioText = synthesizeClientFallbackBio(rep, jur.name || jurId, repVotes);
  const comments = repVotes.filter((v) => v.quote || v.summary);

  const body = document.getElementById("repModalBody");
  body.innerHTML = `
    <div class="flex items-start justify-between gap-4">
      <div class="flex items-start gap-4">
        ${avatar}
        <div>
          <div class="text-xs font-bold uppercase tracking-wide text-[#366a8a]">
            ${esc(jur.name || "")} • ${esc(rep.role || "Member")}${rep.district ? ` (${esc(rep.district)})` : ""}
          </div>
          <h2 class="text-2xl font-bold text-[#142834] mt-0.5">${esc(rep.name)}</h2>
          <div class="text-xs text-slate-500 mt-0.5">
            Term: ${esc(rep.elected_date || "Active")} • Records since ${esc(jur.docs_since || "2026-01-01")}
          </div>
        </div>
      </div>
      <button type="button" data-close-modal="repModal" class="px-3 py-1.5 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 hover:bg-slate-100 cursor-pointer">✕ Close</button>
    </div>

    <div class="flex flex-wrap gap-2">${contactBtns.join("")}</div>

    <div class="p-4 rounded-xl bg-[#f4ecdc]/75 border border-[#1b3b4e]/15 space-y-1.5">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-bold uppercase tracking-wide text-[#1b3b4e]">Legislative Profile &amp; Voting Summary</span>
        <span class="text-[11px] text-[#366a8a]">Grounded in official votes &amp; minutes</span>
      </div>
      <p class="text-sm text-[#142834] leading-relaxed">${esc(bioText)}</p>
    </div>

    <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
      <div class="p-3 rounded-xl bg-slate-50 border border-slate-200/80"><div class="text-xs text-slate-500">Recorded Votes</div><div class="text-xl font-bold text-[#142834] mt-0.5">${totalVotes}</div></div>
      <div class="p-3 rounded-xl bg-slate-50 border border-slate-200/80"><div class="text-xs text-slate-500">Attendance</div><div class="text-xl font-bold text-[#142834] mt-0.5">${attendance}</div></div>
      <div class="p-3 rounded-xl bg-slate-50 border border-slate-200/80"><div class="text-xs text-slate-500">Avg Impact</div><div class="text-xl font-bold text-[#366a8a] mt-0.5">${avgImpact}</div></div>
      <div class="p-3 rounded-xl bg-slate-50 border border-slate-200/80"><div class="text-xs text-slate-500">Pivotal Votes</div><div class="text-xl font-bold text-[#c67749] mt-0.5">${pivotal}</div></div>
    </div>

    <div class="space-y-2">
      <h3 class="text-sm font-bold text-[#142834]">Comments &amp; Remarks on Measures</h3>
      ${
        comments.length
          ? comments
              .slice(0, 6)
              .map(
                (c) => `
                <div class="p-3 rounded-xl bg-[#faf5eb] border border-[#1b3b4e]/12 text-xs space-y-1">
                  <div class="font-semibold text-[#142834]">${esc(c.date)} • ${esc(c.title)}</div>
                  ${c.quote ? `<blockquote class="italic text-slate-700 border-l-2 border-[#c67749] pl-2.5">"${esc(c.quote)}"</blockquote>` : ""}
                  ${!c.quote && c.summary ? `<p class="text-slate-600">${esc(c.summary)}</p>` : ""}
                </div>
              `
              )
              .join("")
          : `<p class="text-xs text-slate-500">No direct floor remarks extracted from ingested minutes yet.</p>`
      }
    </div>

    <div class="space-y-2">
      <h3 class="text-sm font-bold text-[#142834]">Recorded Roll-Call Votes (${repVotes.length})</h3>
      ${
        repVotes.length
          ? `<div class="space-y-2.5">${repVotes
              .map((v) => {
                const isYes = /^(yes|aye|yea)$/i.test(v.vote);
                const isNo = /^(no|nay)$/i.test(v.vote);
                const cls = isYes
                  ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                  : isNo
                  ? "bg-rose-50 text-rose-800 border-rose-200"
                  : "bg-slate-100 text-slate-700 border-slate-200";
                return `
                  <div class="p-3.5 rounded-xl border border-slate-200 bg-white flex flex-col sm:flex-row sm:items-start justify-between gap-2.5">
                    <div class="min-w-0 space-y-1">
                      <div class="text-xs text-slate-500">
                        <strong class="text-slate-700">${esc(v.date)}</strong> • ${esc(v.topic)} • Impact ${v.impact_score}/100
                        ${v.is_pivotal ? '<span class="ml-1 px-2 py-0.5 rounded-full bg-amber-100 text-amber-900 font-semibold">Pivotal</span>' : ""}
                      </div>
                      <button type="button" data-open-bill="${esc(v.event_id)}" data-jur-id="${esc(jurId)}" class="text-left text-sm font-bold text-[#142834] hover:text-[#366a8a] break-words cursor-pointer">
                        ${esc(v.title)}
                      </button>
                    </div>
                    <span class="shrink-0 px-3 py-1 rounded-full text-xs font-semibold border ${cls}">${esc(v.vote)}</span>
                  </div>
                `;
              })
              .join("")}</div>`
          : `<p class="text-xs text-slate-500">No individual roll-call votes ingested for this representative yet.</p>`
      }
    </div>
  `;

  body.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("repModal"));
  body.querySelector("#repDraftCommentBtn")?.addEventListener("click", () => {
    openCommentComposer({
      toEmail: directEmail,
      recipientName: rep.name,
      jurName: jur.name || "",
      measureTitle: "",
    });
  });
  body.querySelectorAll("[data-open-bill]").forEach((btn) => {
    btn.addEventListener("click", () => {
      closeModal("repModal");
      openBillModal(btn.dataset.jurId, btn.dataset.openBill);
    });
  });

  openModal("repModal");
}

// ---------------------------------------------------------------------------
// Bill / Measure Detail Modal (Roll-Call Matrix, Lifecycles, Error Report)
// ---------------------------------------------------------------------------
async function openBillModal(jurId, eventId) {
  const payload = await loadJurPayload(jurId);
  if (!payload) return;
  const jur = payload.jurisdiction || getJurisdictionById(jurId) || {};
  const ev = getEventsFromPayload(payload).find((e) => String(e.event_id) === String(eventId));
  if (!ev) return;

  history.replaceState(null, "", `#/bill/${encodeURIComponent(jurId)}/${encodeURIComponent(eventId)}`);

  const votes = normalizeEventVotes(ev);
  const entitiesById = new Map(getEntitiesFromPayload(payload).map((r) => [r.ocd_person_id || r.id, r]));
  const chains = AppState.billLifecycles?.[jurId] || [];
  const chain = chains.find((c) => (c.stages || []).some((s) => String(s.event_id) === String(eventId)));
  const errUrl = buildGithubErrorReportUrl({
    eventId: ev.event_id,
    jurId,
    jurName: jur.name || jurId,
    title: ev.title,
    sourceUrl: ev.source_url,
  });

  const allPayloadEvents = getEventsFromPayload(payload);
  const payloadEventIds = new Set(allPayloadEvents.map((e) => String(e.event_id)));
  const summaryDetails = ev.summary_details || {};
  const highLevelTopics = Array.isArray(ev.high_level_topics || summaryDetails.high_level_topics)
    ? (ev.high_level_topics || summaryDetails.high_level_topics).filter(Boolean)
    : [];
  const potentialImpacts = Array.isArray(ev.potential_impacts || summaryDetails.potential_impacts)
    ? (ev.potential_impacts || summaryDetails.potential_impacts).filter(Boolean)
    : [];
  const fiscalScope = ev.fiscal_scope || summaryDetails.fiscal_scope || "";
  const isBudgetItem = /budget|amendment|appropriation|tax|fee/i.test(`${ev.topic || ""} ${ev.title || ""}`);

  const eventComments = Array.isArray(ev.key_comments || summaryDetails.key_comments)
    ? (ev.key_comments || summaryDetails.key_comments).filter(Boolean)
    : [];
  const publicCommentThemes = Array.isArray(ev.public_comment_themes || summaryDetails.public_comment_themes)
    ? (ev.public_comment_themes || summaryDetails.public_comment_themes).filter(Boolean)
    : [];
  const repRemarks = votes
    .filter((v) => v.quote || v.rationale || v.rationale_summary)
    .map((v) => {
      const repObj = entitiesById.get(v.entity_id);
      return {
        speaker: v.name || repObj?.name || v.entity_id,
        vote: v.vote || "",
        text: v.quote || v.rationale || v.rationale_summary,
        isQuote: Boolean(v.quote),
      };
    });
  const hasAnyComments = eventComments.length > 0 || publicCommentThemes.length > 0 || repRemarks.length > 0;

  const body = document.getElementById("billModalBody");
  body.innerHTML = `
    <div class="flex items-start justify-between gap-4">
      <div class="space-y-1.5">
        <div class="flex flex-wrap items-center gap-2 text-xs">
          <span class="font-bold text-[#1b3b4e]">${esc(jur.name || "")}</span>
          <span class="text-slate-500">${esc(formatDateHeading(ev.meeting_date || ev.date))}</span>
          <span class="px-2 py-0.5 rounded bg-blue-50 text-blue-800 font-semibold">${esc(ev.topic || "General")}</span>
          <span class="px-2 py-0.5 rounded bg-[#1b3b4e] text-[#faf5eb] font-bold">Impact ${Math.round(ev.impact_score ?? 0)}/100</span>
        </div>
        <h2 class="text-xl font-bold text-[#142834] break-words">${esc(ev.title)}</h2>
      </div>
      <button type="button" data-close-modal="billModal" class="px-3 py-1.5 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 hover:bg-slate-100 cursor-pointer">✕ Close</button>
    </div>

    ${
      ev.plain_summary || highLevelTopics.length || potentialImpacts.length || fiscalScope
        ? `<div class="p-4 rounded-xl bg-[#f4ecdc]/75 border border-[#1b3b4e]/15 space-y-2.5">
             <div class="flex flex-wrap items-center justify-between gap-2">
               <div class="text-xs font-bold uppercase tracking-wide text-[#1b3b4e]">Plain-English Summary</div>
               ${fiscalScope ? `<span class="px-2 py-0.5 rounded-md bg-white/90 border border-[#1b3b4e]/20 text-[11px] font-semibold text-[#1b3b4e]">${esc(fiscalScope)}</span>` : ""}
             </div>
             ${ev.plain_summary ? `<p class="text-sm text-[#142834] leading-relaxed">${esc(ev.plain_summary)}</p>` : ""}
             ${
               highLevelTopics.length
                 ? `<div class="flex flex-wrap items-center gap-1.5 pt-0.5">
                      <span class="text-[11px] font-semibold text-slate-600 mr-0.5">Key Topics:</span>
                      ${highLevelTopics
                        .map((t) => `<span class="px-2 py-0.5 rounded-full bg-white border border-[#1b3b4e]/15 text-[11px] font-semibold text-[#1b3b4e]">${esc(t)}</span>`)
                        .join("")}
                    </div>`
                 : ""
             }
             ${
               potentialImpacts.length
                 ? `<div class="pt-2 border-t border-[#1b3b4e]/10 space-y-1">
                      <div class="text-[11px] font-bold uppercase tracking-wide text-[#1b3b4e]">Potential Impacts</div>
                      <ul class="list-disc pl-4 space-y-1 text-xs text-[#142834] leading-relaxed">
                        ${potentialImpacts.map((imp) => `<li>${esc(imp)}</li>`).join("")}
                      </ul>
                    </div>`
                 : isBudgetItem
                 ? `<p class="text-[11px] text-slate-600 pt-1 border-t border-[#1b3b4e]/10">Line-item budget topics and fiscal impacts have not been extracted from the amendment packet yet — see Official Minutes / PDF below.</p>`
                 : ""
             }
           </div>`
        : ""
    }
    ${
      ev.diff_summary
        ? `<div class="p-3.5 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-950"><strong>What Changed:</strong> ${esc(ev.diff_summary)}</div>`
        : ""
    }

    ${
      chain
        ? `<div class="p-4 rounded-xl bg-indigo-50/60 border border-indigo-200 space-y-2">
             <div class="flex flex-wrap items-center justify-between gap-2">
               <div class="text-xs font-bold text-indigo-900">Multi-Meeting Lifecycle (${esc(chain.match_basis || "Tracked Measure")})</div>
               <span class="text-[11px] text-indigo-700">Click any linked stage to inspect</span>
             </div>
             <div class="space-y-1 border-l-2 border-indigo-300 pl-2.5 text-xs">
               ${(chain.stages || [])
                 .map((st) => {
                   const isCurrent = String(st.event_id) === String(eventId);
                   const canOpen = Boolean(st.event_id) && payloadEventIds.has(String(st.event_id));
                   const tallyTxt = st.tally ? ` (${st.tally})` : "";
                   const stageTitle = st.stage_label || st.title || "";
                   const rowLabel = `${st.meeting_date || ""} \u2014 ${st.outcome || "Recorded"}${tallyTxt}: ${stageTitle}`;
                   if (isCurrent) {
                     return `<div aria-current="step" class="px-2 py-1.5 rounded-lg bg-indigo-100/80 text-indigo-950 font-bold flex items-center justify-between gap-2">
                       <span>${esc(rowLabel)}</span>
                       <span class="shrink-0 text-[10px] uppercase tracking-wide text-indigo-700">Viewing</span>
                     </div>`;
                   }
                   if (canOpen) {
                     return `<button type="button" data-open-lifecycle-event="${esc(st.event_id)}" class="w-full text-left px-2 py-1.5 rounded-lg text-slate-700 hover:bg-white hover:text-indigo-950 hover:shadow-xs transition flex items-center justify-between gap-2 cursor-pointer">
                       <span>${esc(rowLabel)}</span>
                       <span class="shrink-0 text-[11px] font-semibold text-indigo-700">View \u2192</span>
                     </button>`;
                   }
                   return `<div class="px-2 py-1 text-slate-500">${esc(rowLabel)}</div>`;
                 })
                 .join("")}
             </div>
           </div>`
        : ""
    }

    ${
      hasAnyComments
        ? `<div class="p-4 rounded-xl bg-slate-50 border border-slate-200 space-y-2.5">
             <div class="text-xs font-bold uppercase tracking-wide text-[#1b3b4e]">Key Comments &amp; Floor Remarks</div>
             ${
               eventComments.length
                 ? `<ul class="list-disc pl-4 space-y-1 text-xs text-slate-800 leading-relaxed">
                      ${eventComments.map((c) => `<li>${esc(typeof c === "string" ? c : (c.summary || c.text || ""))}</li>`).join("")}
                    </ul>`
                 : ""
             }
             ${
               publicCommentThemes.length
                 ? `<div class="space-y-1 pt-1 border-t border-slate-200">
                      <div class="text-[11px] font-bold text-slate-700">Public Comment Themes</div>
                      <ul class="list-disc pl-4 space-y-1 text-xs text-slate-700 leading-relaxed">
                        ${publicCommentThemes.map((c) => `<li>${esc(c)}</li>`).join("")}
                      </ul>
                    </div>`
                 : ""
             }
             ${
               repRemarks.length
                 ? `<div class="space-y-1.5 pt-1 ${eventComments.length || publicCommentThemes.length ? "border-t border-slate-200" : ""}">
                      ${repRemarks
                        .slice(0, 6)
                        .map(
                          (r) => `<div class="p-2.5 rounded-lg bg-white border border-slate-200/80 text-xs space-y-0.5">
                            <div class="font-semibold text-[#142834]">${esc(r.speaker)}${r.vote ? ` <span class="text-slate-500 font-normal">(${esc(r.vote)})</span>` : ""}</div>
                            <div class="${r.isQuote ? "italic text-slate-700" : "text-slate-600"}">${r.isQuote ? `&ldquo;${esc(r.text)}&rdquo;` : esc(r.text)}</div>
                          </div>`
                        )
                        .join("")}
                    </div>`
                 : ""
             }
           </div>`
        : ""
    }

    <div class="space-y-2.5">
      <h3 class="text-sm font-bold text-[#142834]">Roll-Call Breakdown (${votes.length})</h3>
      ${
        votes.length
          ? `<div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">${votes
              .map((v) => {
                const repObj = entitiesById.get(v.entity_id);
                const rName = v.name || repObj?.name || v.entity_id;
                const isYes = /^(yes|aye|yea)$/i.test(v.vote);
                const isNo = /^(no|nay)$/i.test(v.vote);
                const cls = isYes
                  ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                  : isNo
                  ? "bg-rose-50 text-rose-800 border-rose-200"
                  : "bg-slate-100 text-slate-700 border-slate-200";
                return `
                  <button type="button" data-open-rep="${esc(v.entity_id)}" data-jur-id="${esc(jurId)}" class="text-left p-3 rounded-xl border border-slate-200 hover:border-[#c67749] transition space-y-1 cursor-pointer">
                    <div class="flex items-center justify-between gap-2">
                      <span class="text-xs font-bold text-[#142834]">${esc(rName)}</span>
                      <span class="px-2 py-0.5 rounded-full text-[11px] font-semibold border ${cls}">${esc(v.vote)}</span>
                    </div>
                    ${v.quote ? `<div class="text-[11px] italic text-slate-600">"${esc(v.quote.slice(0, 110))}"</div>` : ""}
                  </button>
                `;
              })
              .join("")}</div>`
          : `<p class="text-xs text-slate-500">Adopted by consent / voice vote or individual roll call was not listed in source minutes.</p>`
      }
    </div>

    <div class="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-slate-100 text-xs">
      <div class="flex flex-wrap items-center gap-3">
        ${ev.source_url ? `<a href="${esc(ev.source_url)}" target="_blank" rel="noopener noreferrer" class="font-semibold text-[#366a8a] hover:underline">Official Minutes / PDF ↗</a>` : ""}
        <a href="${esc(errUrl)}" target="_blank" rel="noopener noreferrer" class="text-slate-500 hover:text-rose-700 hover:underline">Report a Data Error ↗</a>
      </div>
      <span class="text-slate-500">QA: <strong class="text-emerald-700">${esc(ev.qa_status || "verified")}</strong></span>
    </div>
  `;

  body.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("billModal"));
  body.querySelectorAll("[data-open-rep]").forEach((btn) => {
    btn.addEventListener("click", () => {
      closeModal("billModal");
      openRepModal(btn.dataset.jurId, btn.dataset.openRep);
    });
  });

  body.querySelectorAll("[data-open-lifecycle-event]").forEach((btn) => {
    btn.addEventListener("click", () => {
      openBillModal(jurId, btn.dataset.openLifecycleEvent);
    });
  });

  openModal("billModal");
}

function openCommentComposer({ toEmail, recipientName, jurName, measureTitle }) {
  const body = document.getElementById("commentComposerBody");
  const subj = measureTitle ? `Constituent Comment: ${measureTitle}` : `Constituent Feedback — ${jurName}`;
  const draft = `Dear ${recipientName},\n\nAs a resident of ${jurName}, I am writing to share my input${
    measureTitle ? ` regarding "${measureTitle}"` : ""
  }.\n\n[Share your brief perspective or specific ask here.]\n\nThank you for your service,\n[Your Name & Neighborhood/Ward]`;

  body.innerHTML = `
    <div class="flex items-center justify-between">
      <h3 class="text-lg font-bold text-[#142834]">Draft Constituent Email</h3>
      <button type="button" data-close-modal="commentComposerModal" class="px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 cursor-pointer">✕ Close</button>
    </div>
    <div class="text-xs text-slate-600">To: <strong>${esc(toEmail)}</strong></div>
    <div class="space-y-2">
      <label class="block text-xs font-semibold text-slate-700">Subject</label>
      <input id="ccSubject" type="text" value="${esc(subj)}" class="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs" />
      <label class="block text-xs font-semibold text-slate-700">Message</label>
      <textarea id="ccBody" rows="6" class="w-full rounded-xl border border-slate-300 px-3 py-2 text-xs leading-relaxed">${esc(draft)}</textarea>
    </div>
    <div class="flex flex-wrap justify-end gap-2">
      <button type="button" id="ccCopyBtn" class="px-3.5 py-2 rounded-xl border border-slate-300 text-xs font-semibold text-slate-700 hover:bg-slate-50 cursor-pointer">Copy Text</button>
      <a id="ccMailtoBtn" href="#" class="px-4 py-2 rounded-xl bg-[#1b3b4e] text-[#faf5eb] text-xs font-semibold hover:bg-[#366a8a]">Open in Email Client ↗</a>
    </div>
  `;

  function syncMailto() {
    const s = document.getElementById("ccSubject").value;
    const b = document.getElementById("ccBody").value;
    const encodedRecipients = String(toEmail || "")
      .split(",")
      .map((addr) => encodeURIComponent(addr.trim()))
      .filter(Boolean)
      .join(",");
    document.getElementById("ccMailtoBtn").href = `mailto:${encodedRecipients}?subject=${encodeURIComponent(s)}&body=${encodeURIComponent(b)}`;
  }
  syncMailto();
  body.querySelector("#ccSubject")?.addEventListener("input", syncMailto);
  body.querySelector("#ccBody")?.addEventListener("input", syncMailto);
  body.querySelector("#ccCopyBtn")?.addEventListener("click", () => {
    navigator.clipboard?.writeText(document.getElementById("ccBody").value);
    body.querySelector("#ccCopyBtn").textContent = "Copied ✓";
  });
  body.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("commentComposerModal"));
  openModal("commentComposerModal");
}

// ---------------------------------------------------------------------------
// Directory Views (Active + Searchable/Paginated Unclaimed)
// ---------------------------------------------------------------------------
function renderActiveDirectory() {}

function renderUnclaimedDirectory() {
  const badgeEl = document.getElementById("unclaimedTotalBadge");
  const grid = document.getElementById("unclaimedCardsGrid");
  if (!badgeEl || !grid) return;

  const unclaimed = AppState.jurisdictions.filter((j) => j.status !== "active");
  badgeEl.textContent = `${unclaimed.length} available to request`;

  const q = AppState.unclaimedSearch.trim().toLowerCase();
  const matching = unclaimed.filter((j) => {
    const lvl = normalizeLevel(j.level);
    if (AppState.unclaimedTier !== "all" && lvl !== AppState.unclaimedTier) return false;
    if (q && !String(j.name || "").toLowerCase().includes(q)) return false;
    return true;
  });

  const shown = matching.slice(0, AppState.unclaimedCap);

  grid.innerHTML = shown.length
    ? shown
        .map((j) => {
          const jid = jurIdOf(j);
          const reqUrl = buildGithubRequestUrl({
            name: j.name,
            ocdId: jid,
            level: normalizeLevel(j.level),
            portalUrl: j.portal_url || "",
          });
          return `
            <a href="${esc(reqUrl)}" target="_blank" rel="noopener noreferrer" class="rounded-xl border border-[#1b3b4e]/15 bg-[#faf5eb]/70 hover:bg-white hover:border-[#c67749] p-3 transition block">
              <div class="text-[10px] font-bold uppercase text-slate-500">${esc(formatLevelLabel(j.level))}</div>
              <div class="text-xs font-bold text-[#142834] mt-0.5 break-words">${esc(j.name)}</div>
              <div class="text-[11px] text-[#c67749] font-semibold mt-1.5">+ Request Tracking ↗</div>
            </a>
          `;
        })
        .join("")
    : `<div class="col-span-full text-xs text-slate-500 p-3">No unclaimed jurisdictions match that search.</div>`;

  const pagBar = document.getElementById("unclaimedPaginationBar");
  const showMoreBtn = document.getElementById("unclaimedShowMoreBtn");
  const collapseBtn = document.getElementById("unclaimedCollapseBtn");
  const rem = matching.length - shown.length;

  pagBar.classList.toggle("hidden", rem <= 0 && AppState.unclaimedCap <= UNCLAIMED_PAGE_SIZE);
  showMoreBtn.classList.toggle("hidden", rem <= 0);
  if (rem > 0) showMoreBtn.textContent = `Show ${Math.min(UNCLAIMED_PAGE_SIZE, rem)} More (${rem} remaining)`;
  collapseBtn.classList.toggle("hidden", AppState.unclaimedCap <= UNCLAIMED_PAGE_SIZE);
}

// ---------------------------------------------------------------------------
// Global Lazy Search
// ---------------------------------------------------------------------------
async function ensureSearchRecordsLoaded() {
  if (AppState.searchRecords !== null) return AppState.searchRecords;
  const raw = await fetchJsonSafe("data/search_index.json", []);
  AppState.searchRecords = Array.isArray(raw) ? raw : raw?.events || raw?.items || [];
  return AppState.searchRecords;
}

function wireGlobalSearch() {
  const inp = document.getElementById("globalSearchInput");
  const box = document.getElementById("globalSearchResults");
  if (!inp || !box) return;

  inp.addEventListener("focus", () => {
    ensureSearchRecordsLoaded();
  });

  inp.addEventListener("input", async () => {
    const q = foldText(inp.value.trim());
    if (!q) {
      box.classList.add("hidden");
      return;
    }

    const evs = await ensureSearchRecordsLoaded();

    // 1. Active Jurisdictions
    const matchedActiveJurs = AppState.jurisdictions.filter(
      (j) =>
        j.status === "active" &&
        foldText(`${j.name || ""} ${formatLevelLabel(j.level)}`).includes(q)
    );
    const jurHits = matchedActiveJurs.slice(0, 3).map((j) => ({
      group: "Jurisdictions",
      title: j.name,
      sub: `${formatLevelLabel(j.level)} • ${j.entity_count ?? 0} Reps • Click to add to workspace`,
      badge: "+ Filter",
      jurId: jurIdOf(j),
    }));

    // 2. Representatives (global lightweight reps_index + cached payloads)
    const jursToInspect = new Set(matchedActiveJurs.slice(0, 3).map(jurIdOf));
    AppState.selectedJurIds.forEach((id) => jursToInspect.add(id));
    await Promise.all(Array.from(jursToInspect).map((id) => loadJurPayload(id)));

    const repHits = [];
    const seenRepIds = new Set();
    const pushRepHit = (rep, jid, jName) => {
      const pid = rep.ocd_person_id || rep.id;
      if (!pid || seenRepIds.has(pid)) return;
      const hay = foldText(`${rep.name || ""} ${rep.role || ""} ${rep.district || ""} ${jName}`);
      if (hay.includes(q)) {
        seenRepIds.add(pid);
        repHits.push({
          group: "Representatives",
          title: rep.name,
          sub: `${rep.role || "Member"}${rep.district ? ` (${rep.district})` : ""} • ${jName}`,
          badge: "Profile →",
          jurId: jid,
          personId: pid,
        });
      }
    };
    (AppState.repsIndex || []).forEach((rep) => {
      const jid = rep.jurisdiction_id || "";
      const jName = rep.jurisdiction_name || getJurisdictionById(jid)?.name || "";
      pushRepHit(rep, jid, jName);
    });
    AppState.jurPayloads.forEach((payload, jid) => {
      const jName = payload?.jurisdiction?.name || getJurisdictionById(jid)?.name || "";
      getEntitiesFromPayload(payload).forEach((rep) => pushRepHit(rep, jid, jName));
    });

    // 3. Upcoming Meetings & Agenda Previews
    const upHits = [];
    const seenUp = new Set();
    [...AppState.upcomingMeetings, ...AppState.agendaPreviews].forEach((m) => {
      const jid = m.jurisdiction_id || m.ocd_division_id || "";
      const jName = m.jurisdiction_name || getJurisdictionById(jid)?.name || "";
      const title = cleanMeetingTitle(m.title || m.meeting_title, m.doc_type);
      const dt = String(m.meeting_date || m.date || "").slice(0, 10);
      const hay = foldText(`${title} ${jName} ${dt}`);
      const key = `${jid}_${dt}_${title.toLowerCase()}`;
      if (hay.includes(q) && !seenUp.has(key)) {
        seenUp.add(key);
        upHits.push({
          group: "Upcoming Meetings",
          title,
          sub: `${jName} • ${formatDateHeading(dt)}`,
          badge: "Agenda",
          jurId: jid,
          openBeforeTab: true,
        });
      }
    });

    // 4. Measures & Votes (deduplicated & ranked by impact so repetitive items don't crowd results)
    const rawMeasures = evs.filter((e) =>
      foldText(
        `${e.title || ""} ${e.plain_summary || ""} ${e.topic || ""} ${e.jurisdiction_name || ""} ${e.quotes_text || ""} ${e.voters_text || ""}`
      ).includes(q)
    );
    rawMeasures.sort(
      (a, b) =>
        Number(b.impact_score ?? 0) - Number(a.impact_score ?? 0) ||
        String(b.meeting_date || "").localeCompare(String(a.meeting_date || ""))
    );

    const billHits = [];
    const seenTitles = new Set();
    for (const e of rawMeasures) {
      const normTitle = String(e.title || "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim()
        .slice(0, 48);
      const dedupKey = `${e.jurisdiction_id}_${e.meeting_date}_${normTitle}`;
      if (seenTitles.has(dedupKey)) continue;
      seenTitles.add(dedupKey);
      billHits.push({
        group: "Measures & Votes",
        title: e.title,
        sub: `${e.jurisdiction_name || ""} • ${e.meeting_date || ""} • ${e.topic || "General"}`,
        badge: `Impact ${Math.round(Number(e.impact_score ?? 0))}`,
        jurId: e.jurisdiction_id,
        eventId: e.event_id,
      });
      if (billHits.length >= 4) break;
    }

    // 5. Unclaimed Colorado Jurisdictions (Demand Capture — deduplicated against active jurisdictions)
    const activeJurIds = new Set(AppState.jurisdictions.filter((j) => j.status === "active").map(jurIdOf));
    const activeJurNames = new Set(
      AppState.jurisdictions.filter((j) => j.status === "active").map((j) => foldText(j.name))
    );
    const seenUnclaimedNames = new Set();
    const unclaimedHits = AppState.jurisdictions
      .filter((j) => {
        if (j.status === "active") return false;
        const jid = jurIdOf(j);
        const fName = foldText(j.name);
        if (!fName.includes(q)) return false;
        if (activeJurIds.has(jid) || activeJurNames.has(fName)) return false;
        if (seenUnclaimedNames.has(fName)) return false;
        seenUnclaimedNames.add(fName);
        return true;
      })
      .slice(0, 2)
      .map((j) => ({
        group: "Request Coverage",
        title: j.name,
        sub: `${formatLevelLabel(j.level)} • Not yet tracked • Click to request`,
        badge: "+ Request",
        unclaimedJurId: jurIdOf(j),
        unclaimedJurName: j.name,
        requestUrl: buildGithubRequestUrl({
          name: j.name,
          ocdId: jurIdOf(j),
          level: normalizeLevel(j.level),
          portalUrl: j.portal_url || "",
        }),
      }));

    const sections = [
      { label: "Jurisdictions", items: jurHits },
      { label: "Representatives", items: repHits.slice(0, 4) },
      { label: "Upcoming Meetings", items: upHits.slice(0, 3) },
      { label: "Measures & Votes", items: billHits },
      { label: "Request Coverage", items: unclaimedHits },
    ].filter((sec) => sec.items.length > 0);

    if (!sections.length) {
      box.innerHTML = `<div class="p-4 text-xs text-slate-500">No matching jurisdictions, representatives, meetings, or measures found for &ldquo;${esc(inp.value.trim())}&rdquo;.</div>`;
      box.classList.remove("hidden");
      return;
    }

    const flatHits = [];
    box.innerHTML = sections
      .map((sec) => {
        const rows = sec.items
          .map((h) => {
            const idx = flatHits.length;
            flatHits.push(h);
            return `
              <button type="button" data-search-idx="${idx}" class="w-full text-left px-3.5 py-2.5 hover:bg-[#faf5eb] transition flex items-start justify-between gap-2.5 border-t border-slate-100 cursor-pointer">
                <div class="min-w-0 flex-1">
                  <div class="text-xs font-bold text-[#142834] leading-snug break-words">${esc(h.title)}</div>
                  <div class="text-[11px] text-slate-500 mt-0.5 truncate">${esc(h.sub)}</div>
                </div>
                <span class="shrink-0 px-2 py-0.5 rounded-md bg-[#f4ecdc] text-[#1b3b4e] text-[10px] font-bold">${esc(h.badge)}</span>
              </button>
            `;
          })
          .join("");

        return `
          <div>
            <div class="sticky top-0 z-10 bg-slate-100/95 backdrop-blur-xs px-3.5 py-1.5 flex items-center justify-between text-[10px] font-bold uppercase tracking-wider text-[#1b3b4e]">
              <span>${esc(sec.label)}</span>
              <span class="text-slate-500">${sec.items.length}</span>
            </div>
            ${rows}
          </div>
        `;
      })
      .join("");

    box.querySelectorAll("[data-search-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hit = flatHits[Number(btn.dataset.searchIdx)];
        box.classList.add("hidden");
        inp.value = "";
        if (hit.requestUrl) {
          if (window.CivicPulseIntake && hit.unclaimedJurId) {
            window.CivicPulseIntake.open({
              requestType: "jurisdiction_request",
              jurisdictionId: hit.unclaimedJurId,
              jurisdictionName: hit.unclaimedJurName || hit.title,
              component: "general",
            });
          } else {
            window.open(hit.requestUrl, "_blank", "noopener,noreferrer");
          }
          return;
        }
        if (hit.jurId) {
          AppState.selectedJurIds.add(hit.jurId);
          if (hit.openBeforeTab) AppState.activeTab = "before";
          else if (hit.personId) AppState.activeTab = "reps";
          persistState();
          onSelectionChanged(!hit.eventId && !hit.personId);
        }
        if (hit.personId) openRepModal(hit.jurId, hit.personId);
        else if (hit.eventId) openBillModal(hit.jurId, hit.eventId);
      });
    });

    box.classList.remove("hidden");
  });

  document.addEventListener("click", (e) => {
    if (!inp.contains(e.target) && !box.contains(e.target)) {
      box.classList.add("hidden");
    }
  });
}

// ---------------------------------------------------------------------------
// Utility Modals (Formula, RSS Alerts, Embed Widget, Voluntary Support)
// ---------------------------------------------------------------------------
function populateUtilityModals() {
  // 1. Formula Modal
  const fm = AppState.scoringMethodology;
  const fBody = document.getElementById("formulaModalBody");
  if (fBody) {
    fBody.innerHTML = `
      <div class="flex items-center justify-between">
        <div>
          <h3 class="text-lg font-bold text-[#142834]">Impact Score Methodology</h3>
          <div class="text-xs text-slate-500">Version ${esc(fm?.formula_version || "2.0.0")} • Hash ${esc(fm?.formula_hash || "verified")}</div>
        </div>
        <button type="button" data-close-modal="formulaModal" class="px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 cursor-pointer">✕ Close</button>
      </div>
      <p class="text-xs text-slate-700 leading-relaxed">${esc(fm?.plain_english_summary || "CivicPulse computes an open, nonpartisan 0–100 Vote Impactfulness score based on fiscal scope, citywide reach, contested margin, and policy permanence.")}</p>
      <div class="flex flex-wrap gap-2 pt-2">
        <a href="docs/civicpulse_impact_formula.md" target="_blank" class="px-3 py-1.5 rounded-lg bg-[#1b3b4e] text-[#faf5eb] text-xs font-semibold">Download Formula (.md) ↗</a>
        <a href="docs/civicpulse_impact_formula.json" target="_blank" class="px-3 py-1.5 rounded-lg border border-slate-300 text-xs font-semibold text-slate-700">Download JSON ↗</a>
      </div>
    `;
    fBody.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("formulaModal"));
  }

  // 2. Email Alerts Modal (Scalable Search + Chips Multi-Select -> POST /api/subscribe)
  window.renderEmailAlertsModal = function renderEmailAlertsModal() {
    const aBody = document.getElementById("alertsModalBody");
    if (!aBody) return;

    const activeJurs = AppState.jurisdictions
      .filter((j) => j.status === "active")
      .sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
    const activeById = new Map(activeJurs.map((j) => [jurIdOf(j), j]));

    // Pre-populate strictly from the user's current workspace filter
    const modalSelectedIds = new Set(
      Array.from(AppState.selectedJurIds).filter((id) => activeById.has(id))
    );
    const preselectedCount = modalSelectedIds.size;

    aBody.innerHTML = `
      <div class="flex items-start justify-between gap-3">
        <div>
          <h3 class="text-lg font-bold text-[#142834]">Local Government Email Alerts</h3>
          <p class="text-xs text-slate-600 mt-0.5">
            Get upcoming agendas before the vote and key roll-call recaps, filtered strictly to the communities you follow. Free, zero spam, 1-click unsubscribe.
          </p>
        </div>
        <button type="button" data-close-modal="alertsModal" class="px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 hover:bg-slate-100 cursor-pointer shrink-0">&#10005; Close</button>
      </div>

      <form id="emailAlertsForm" class="space-y-4">
        <input type="text" name="website_hp" id="alertWebsiteHp" tabindex="-1" autocomplete="off" style="display:none;" />
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label for="alertEmailInput" class="block text-xs font-bold text-[#1b3b4e] mb-1">Email Address</label>
            <input
              id="alertEmailInput"
              type="email"
              required
              placeholder="you@example.com"
              class="w-full rounded-xl border border-[#1b3b4e]/25 bg-[#faf5eb]/60 px-3 py-2 text-sm text-[#142834] focus:bg-white focus:border-[#c67749] focus:outline-none"
            />
          </div>
          <div>
            <label for="alertFreqSelect" class="block text-xs font-bold text-[#1b3b4e] mb-1">Alert Cadence</label>
            <select id="alertFreqSelect" class="w-full rounded-xl border border-[#1b3b4e]/25 bg-white px-3 py-2 text-sm font-medium text-[#142834]">
              <option value="weekly">Weekly Briefing (Agendas + Key Votes)</option>
              <option value="before_vote">Before-the-Vote Agenda Alerts Only</option>
            </select>
          </div>
        </div>

        <div class="space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <label for="alertJurSearchInput" class="text-xs font-bold text-[#1b3b4e]">Jurisdictions to Follow</label>
            <span id="alertSelectedMeta" class="text-[11px] text-slate-500"></span>
          </div>

          <!-- Selected Jurisdiction Chips -->
          <div id="alertSelectedChips" class="flex flex-wrap items-center gap-1.5 min-h-[34px] p-2 rounded-xl bg-[#faf5eb]/80 border border-[#1b3b4e]/15"></div>

          <!-- Scalable Search Bar + Live Picker Dropdown -->
          <div class="relative">
            <input
              id="alertJurSearchInput"
              type="search"
              autocomplete="off"
              placeholder="Search cities, counties, or school boards to add (e.g., Fort Collins, Denver, Boulder)..."
              class="w-full rounded-xl border border-[#1b3b4e]/25 bg-white px-3.5 py-2 text-xs sm:text-sm text-[#142834] placeholder:text-slate-400 focus:border-[#c67749] focus:outline-none"
            />
            <div
              id="alertJurDropdown"
              class="hidden absolute left-0 right-0 mt-1 bg-white rounded-xl border border-slate-200 shadow-xl max-h-56 overflow-y-auto z-30 divide-y divide-slate-100"
            ></div>
          </div>
        </div>

        <div id="emailAlertsFeedback" class="hidden p-3 rounded-xl text-xs font-semibold"></div>

        <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100">
          <span class="text-[11px] text-slate-500">Your email is never sold or shared. Unsubscribe in 1 click anytime.</span>
          <button type="submit" id="emailAlertsSubmitBtn" class="px-4 py-2 rounded-xl bg-[#c67749] hover:bg-[#b56638] text-[#faf5eb] text-xs sm:text-sm font-semibold transition cursor-pointer">
            Subscribe to Alerts
          </button>
        </div>
      </form>
      <div id="alertsRssSection" class="pt-3 border-t border-slate-200 space-y-2"></div>
    `;

    const rssEl = aBody.querySelector("#alertsRssSection");
    function renderAlertsRss() {
      if (!rssEl || !AppState.feedsIndex) return;
      const feedJurs = AppState.feedsIndex.jurisdictions || {};
      const selFeeds = Array.from(modalSelectedIds)
        .map((id) => feedJurs[jurSlugFromId(id)])
        .filter(Boolean);
      const allFeedUrl = AppState.feedsIndex.all || "feeds/all.xml";
      const pills = [
        `<a href="${esc(allFeedUrl)}" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[#faf5eb] border border-[#1b3b4e]/20 hover:border-[#c67749] text-[11px] font-semibold text-[#1b3b4e]">All Colorado RSS ↗</a>`,
        ...selFeeds.map(
          (f) =>
            `<a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-[#1b3b4e]/20 hover:border-[#c67749] text-[11px] font-semibold text-[#366a8a]">${esc(f.name)} RSS ↗</a>`
        ),
      ].join("");
      rssEl.innerHTML = `
        <div class="text-[11px] font-bold uppercase tracking-wider text-[#366a8a]">RSS 2.0 Feeds (Feedly, Slack, Teams, Zapier)</div>
        <div class="flex flex-wrap gap-1.5">${pills}</div>
      `;
    }
    renderAlertsRss();

    const chipsEl = aBody.querySelector("#alertSelectedChips");
    const metaEl = aBody.querySelector("#alertSelectedMeta");
    const searchInp = aBody.querySelector("#alertJurSearchInput");
    const dropdownEl = aBody.querySelector("#alertJurDropdown");

    function renderSelectedChips() {
      renderAlertsRss();
      const selectedList = Array.from(modalSelectedIds)
        .map((id) => activeById.get(id))
        .filter(Boolean);

      if (metaEl) {
        if (selectedList.length === 0) {
          metaEl.textContent = "Search below to add 1 or more";
        } else if (
          preselectedCount > 0 &&
          selectedList.length === preselectedCount &&
          Array.from(modalSelectedIds).every((id) => AppState.selectedJurIds.has(id))
        ) {
          metaEl.textContent = `${selectedList.length} pre-selected from your filter`;
        } else {
          metaEl.textContent = `${selectedList.length} selected`;
        }
      }

      if (!selectedList.length) {
        chipsEl.innerHTML = `<span class="text-xs text-slate-400 px-1">No jurisdictions selected yet. Search below to add communities.</span>`;
        return;
      }

      chipsEl.innerHTML = selectedList
        .map(
          (j) => `
          <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[#1b3b4e] text-[#faf5eb] text-xs font-semibold">
            <span>${esc(j.name)}</span>
            <button type="button" data-alert-remove="${esc(jurIdOf(j))}" class="text-[#faf5eb]/75 hover:text-white font-bold cursor-pointer" title="Remove">&times;</button>
          </span>
        `
        )
        .join("");

      chipsEl.querySelectorAll("[data-alert-remove]").forEach((btn) => {
        btn.addEventListener("click", () => {
          modalSelectedIds.delete(btn.dataset.alertRemove);
          renderSelectedChips();
          if (!dropdownEl.classList.contains("hidden")) renderSearchDropdown();
        });
      });
    }

    function renderSearchDropdown() {
      const q = foldText((searchInp?.value || "").trim());
      const matches = activeJurs
        .filter((j) => {
          if (!q) return !modalSelectedIds.has(jurIdOf(j));
          return foldText(`${j.name || ""} ${formatLevelLabel(j.level)}`).includes(q);
        })
        .slice(0, 8);

      const unclaimedMatch =
        q.length >= 2 && matches.length === 0
          ? AppState.jurisdictions.find(
              (j) => j.status !== "active" && foldText(j.name).includes(q)
            )
          : null;

      if (!matches.length) {
        if (unclaimedMatch) {
          const reqUrl = buildGithubRequestUrl({
            name: unclaimedMatch.name,
            ocdId: jurIdOf(unclaimedMatch),
            level: normalizeLevel(unclaimedMatch.level),
            portalUrl: unclaimedMatch.portal_url || "",
          });
          dropdownEl.innerHTML = `
            <div class="p-3 text-xs text-slate-600 flex items-center justify-between gap-2">
              <span><strong>${esc(unclaimedMatch.name)}</strong> is not tracked yet.</span>
              <a href="${esc(reqUrl)}" target="_blank" rel="noopener noreferrer" class="shrink-0 font-semibold text-[#c67749] hover:underline">+ Request Coverage &#8599;</a>
            </div>
          `;
        } else {
          dropdownEl.innerHTML = `<div class="p-3 text-xs text-slate-500">${q ? `No tracked jurisdictions match "${esc(searchInp.value.trim())}".` : "All active jurisdictions are already added."}</div>`;
        }
        dropdownEl.classList.remove("hidden");
        return;
      }

      dropdownEl.innerHTML = matches
        .map((j) => {
          const jid = jurIdOf(j);
          const isAdded = modalSelectedIds.has(jid);
          return `
            <button
              type="button"
              data-alert-toggle="${esc(jid)}"
              class="w-full text-left px-3.5 py-2 hover:bg-[#faf5eb] transition flex items-center justify-between gap-2 text-xs cursor-pointer"
            >
              <div class="min-w-0">
                <div class="font-bold text-[#142834] truncate">${esc(j.name)}</div>
                <div class="text-[11px] text-slate-500">${esc(formatLevelLabel(j.level))}</div>
              </div>
              <span class="shrink-0 px-2 py-0.5 rounded-full text-[11px] font-bold ${
                isAdded
                  ? "bg-emerald-100 text-emerald-800"
                  : "bg-[#f4ecdc] text-[#1b3b4e]"
              }">${isAdded ? "&#10003; Added" : "+ Add"}</span>
            </button>
          `;
        })
        .join("");

      dropdownEl.querySelectorAll("[data-alert-toggle]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const jid = btn.dataset.alertToggle;
          if (modalSelectedIds.has(jid)) modalSelectedIds.delete(jid);
          else modalSelectedIds.add(jid);
          renderSelectedChips();
          searchInp.value = "";
          searchInp.focus();
          renderSearchDropdown();
        });
      });

      dropdownEl.classList.remove("hidden");
    }

    searchInp?.addEventListener("focus", renderSearchDropdown);
    searchInp?.addEventListener("input", renderSearchDropdown);
    searchInp?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const firstBtn = dropdownEl.querySelector("[data-alert-toggle]");
        if (firstBtn) firstBtn.click();
      } else if (e.key === "Escape") {
        dropdownEl.classList.add("hidden");
      }
    });

    aBody.addEventListener("click", (e) => {
      if (!searchInp?.contains(e.target) && !dropdownEl?.contains(e.target)) {
        dropdownEl?.classList.add("hidden");
      }
    });

    renderSelectedChips();

    aBody.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("alertsModal"));
    aBody.querySelector("#emailAlertsForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const email = (document.getElementById("alertEmailInput")?.value || "").trim();
      const frequency = document.getElementById("alertFreqSelect")?.value || "weekly";
      const website_hp = (document.getElementById("alertWebsiteHp")?.value || "").trim();
      const jurisdiction_ids = Array.from(modalSelectedIds);
      const jurisdiction_names = jurisdiction_ids.map((id) => activeById.get(id)?.name || id);
      const fb = document.getElementById("emailAlertsFeedback");
      const btn = document.getElementById("emailAlertsSubmitBtn");

      if (!jurisdiction_ids.length) {
        fb.className = "p-3 rounded-xl text-xs font-semibold bg-amber-50 text-amber-900 border border-amber-200";
        fb.textContent = "Please search and add at least one jurisdiction above.";
        return;
      }

      btn.disabled = true;
      btn.textContent = "Subscribing...";

      try {
        const res = await fetch("/api/subscribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email, jurisdiction_ids, jurisdiction_names, frequency, website_hp }),
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          fb.className = "p-3 rounded-xl text-xs font-semibold bg-emerald-50 text-emerald-900 border border-emerald-200";
          fb.textContent = data.message || `Subscribed to ${jurisdiction_ids.length} jurisdiction(s)!`;
        } else {
          fb.className = "p-3 rounded-xl text-xs font-semibold bg-rose-50 text-rose-900 border border-rose-200";
          fb.textContent = data.error || "Subscription endpoint is not active on this host yet (deploy on Cloudflare Pages with D1 bound).";
        }
      } catch {
        fb.className = "p-3 rounded-xl text-xs font-semibold bg-amber-50 text-amber-900 border border-amber-200";
        fb.textContent = "Local preview detected -- deploy to Cloudflare Pages with your free D1 binding to activate live subscriptions.";
      } finally {
        btn.disabled = false;
        btn.textContent = "Subscribe to Alerts";
      }
    });
  };
  window.renderEmailAlertsModal();

  // 3. Embed Modal (updates dynamically to match selected jurisdiction or statewide digest)
  window.renderEmbedModal = function renderEmbedModal() {
    const eBody = document.getElementById("embedModalBody");
    if (!eBody) return;
    const base = `${window.location.origin}${window.location.pathname.replace(/\/[^/]*$/, "/")}`;
    const firstSelectedId = Array.from(AppState.selectedJurIds)[0] || "";
    const firstSelected = firstSelectedId ? getJurisdictionById(firstSelectedId) : null;
    const embedUrl = firstSelected
      ? `${base}embed.html?jur=${encodeURIComponent(jurSlugFromId(firstSelectedId))}`
      : `${base}embed.html?type=digest`;
    const label = firstSelected ? firstSelected.name : "Colorado Statewide Digest";
    const snippet = `<iframe src="${embedUrl}" width="100%" height="460" style="border:1px solid #d6c7ac;border-radius:12px;" loading="lazy"></iframe>`;
    eBody.innerHTML = `
      <div class="flex items-center justify-between">
        <h3 class="text-lg font-bold text-[#142834]">Embed CivicPulse Widget</h3>
        <button type="button" data-close-modal="embedModal" class="px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 cursor-pointer">✕ Close</button>
      </div>
      <p class="text-xs text-slate-600">Free for Colorado newsrooms, Substacks, and neighborhood blogs — currently configured for <strong>${esc(label)}</strong>:</p>
      <textarea readonly rows="3" class="w-full rounded-xl border border-slate-300 bg-slate-50 p-3 font-mono text-xs">${esc(snippet)}</textarea>
    `;
    eBody.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("embedModal"));
  };
  window.renderEmbedModal();

  // 3b. Tailored Public Comment Guide Modal (uses engagement_guides.json + official_contacts.json)
  window.renderEngageModal = function renderEngageModal() {
    const slot = document.getElementById("engageModalTailored");
    if (!slot) return;
    const selIds = Array.from(AppState.selectedJurIds || []);
    if (!selIds.length) {
      slot.innerHTML = "";
      return;
    }
    const cards = selIds
      .map((jid) => {
        const g = AppState.engagementGuides?.[jid];
        const oc = AppState.officialContacts?.[jid] || {};
        const jm = getJurisdictionById(jid);
        const name = g?.name || jm?.name || jid;
        const portal = normalizeHumanPortalUrl(g?.portal_url || jm?.portal_url || "");
        const commentEmail = oc.council_comment_email || oc.council_email || "";
        const recentDoc = (g?.recent_agendas_and_docs || [])[0];
        if (!portal && !commentEmail && !recentDoc) return "";
        return `
          <div class="p-3.5 rounded-xl bg-[#faf5eb] border border-[#1b3b4e]/15 space-y-1.5 text-xs">
            <div class="font-bold text-[#1b3b4e]">${esc(name)}</div>
            <div class="flex flex-wrap items-center gap-2">
              ${commentEmail ? `<a href="mailto:${encodeURIComponent(commentEmail)}" class="px-2.5 py-1 rounded-lg bg-[#1b3b4e] text-[#faf5eb] font-semibold hover:bg-[#366a8a]">✉️ ${esc(commentEmail)}</a>` : ""}
              ${portal ? `<a href="${esc(portal)}" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded-lg bg-white border border-[#1b3b4e]/20 text-[#1b3b4e] font-semibold hover:border-[#c67749]">Official Portal ↗</a>` : ""}
              ${recentDoc?.source_url ? `<a href="${esc(recentDoc.source_url)}" target="_blank" rel="noopener noreferrer" class="px-2.5 py-1 rounded-lg bg-white border border-[#1b3b4e]/20 text-[#366a8a] font-semibold hover:border-[#c67749]">Latest Agenda${recentDoc.meeting_date ? ` (${esc(recentDoc.meeting_date)})` : ""} ↗</a>` : ""}
            </div>
          </div>
        `;
      })
      .filter(Boolean)
      .join("");
    slot.innerHTML = cards
      ? `<div class="space-y-2"><div class="text-[11px] font-bold uppercase tracking-wider text-[#366a8a]">Quick Links for Your Selected Jurisdiction${selIds.length === 1 ? "" : "s"}</div>${cards}</div>`
      : "";
  };

  // 4. Patron / Voluntary Support Modal
  const pBody = document.getElementById("patronModalBody");
  if (pBody) {
    pBody.innerHTML = `
      <div class="flex items-center justify-between">
        <h3 class="text-lg font-bold text-[#142834]">Support CivicPulse</h3>
        <button type="button" data-close-modal="patronModal" class="px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 cursor-pointer">✕ Close</button>
      </div>
      <p class="text-xs text-slate-700 leading-relaxed">
        CivicPulse is <strong>100% free with zero paywalls</strong>. Voluntary support helps expand automated coverage to more Colorado municipalities, counties, and school districts.
      </p>
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs">
        <a href="${esc(AppState.siteConfig?.support_links?.coffee_5 || "mailto:bryanateisl@gmail.com?subject=CivicPulse%20Support%20(%245%20Coffee)")}" class="p-3 rounded-xl border border-slate-200 hover:border-[#c67749] text-center block"><div class="font-bold text-[#1b3b4e]">$5 Coffee</div><div class="text-slate-500 mt-0.5">One-time pitch-in</div></a>
        <a href="${esc(AppState.siteConfig?.support_links?.supporter_15 || "mailto:bryanateisl@gmail.com?subject=CivicPulse%20Support%20(%2415%20Supporter)")}" class="p-3 rounded-xl border border-slate-200 hover:border-[#c67749] text-center block"><div class="font-bold text-[#1b3b4e]">$15 Supporter</div><div class="text-slate-500 mt-0.5">Community backer</div></a>
        <a href="${esc(AppState.siteConfig?.support_links?.patron || "mailto:bryanateisl@gmail.com?subject=CivicPulse%20Business%20Patron")}" class="p-3 rounded-xl border border-slate-200 hover:border-[#c67749] text-center block"><div class="font-bold text-[#c67749]">Business Patron</div><div class="text-slate-500 mt-0.5">Sponsor city coverage</div></a>
      </div>
      <p class="text-[11px] text-slate-500 bg-slate-50 p-3 rounded-xl border border-slate-200/80">
        Transparency Notice: CivicPulse is an independent civic technology project, not a registered 501(c)(3) nonprofit. Voluntary contributions are not tax-deductible as charitable donations.
      </p>
    `;
    pBody.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("patronModal"));
  }
}

// ---------------------------------------------------------------------------
// Deep Link Hash Router (#/jur/..., #/rep/..., #/bill/...)
// ---------------------------------------------------------------------------
async function handleHashRoute() {
  const h = window.location.hash || "";
  if (h.startsWith("#/jur/")) {
    const jid = decodeURIComponent(h.slice(6));
    if (getJurisdictionById(jid)) {
      AppState.selectedJurIds.add(jid);
      persistState();
      await onSelectionChanged(true);
    }
  } else if (h.startsWith("#/rep/")) {
    const parts = h.slice(6).split("/");
    if (parts.length >= 2) {
      const jid = decodeURIComponent(parts[0]);
      const pid = decodeURIComponent(parts[1]);
      if (getJurisdictionById(jid)) {
        AppState.selectedJurIds.add(jid);
        persistState();
        await onSelectionChanged(false);
      }
      await openRepModal(jid, pid);
    }
  } else if (h.startsWith("#/bill/")) {
    const parts = h.slice(7).split("/");
    if (parts.length >= 2) {
      const jid = decodeURIComponent(parts[0]);
      const eid = decodeURIComponent(parts[1]);
      if (getJurisdictionById(jid)) {
        AppState.selectedJurIds.add(jid);
        persistState();
        await onSelectionChanged(false);
      }
      await openBillModal(jid, eid);
    }
  }
}

// ---------------------------------------------------------------------------
// Bootstrap
// ---------------------------------------------------------------------------
async function boot() {
  // Load persisted selections
  try {
    const savedJurs = JSON.parse(localStorage.getItem(LS_SELECTED_JURS) || "[]");
    if (Array.isArray(savedJurs)) savedJurs.forEach((id) => AppState.selectedJurIds.add(id));
    const savedTab = localStorage.getItem(LS_ACTIVE_TAB);
    if (savedTab && ["reps", "before", "votes", "alignment"].includes(savedTab)) {
      AppState.activeTab = savedTab;
    }
  } catch {
    // ignore
  }

  // Parallel static JSON fetch ($0/mo Cloudflare Pages)
  const [dirRaw, geo, upRaw, prevRaw, warnRaw, alignRaw, lifeRaw, scoreRaw, feedRaw, contactsRaw, siteCfg, engageRaw, fedRaw] =
    await Promise.all([
      fetchJsonSafe("data/directory.json", null),
      fetchJsonSafe("geo/boundaries.geojson", null),
      fetchJsonSafe("data/upcoming_meetings.json", []),
      fetchJsonSafe("data/agenda_previews.json", []),
      fetchJsonSafe("data/planning_early_warning.json", []),
      fetchJsonSafe("data/alignment_explorer.json", null),
      fetchJsonSafe("data/bill_lifecycles.json", {}),
      fetchJsonSafe("data/scoring_methodology.json", null),
      fetchJsonSafe("data/feeds_index.json", null),
      fetchJsonSafe("data/official_contacts.json", {}),
      fetchJsonSafe("data/site_config.json", null),
      fetchJsonSafe("data/engagement_guides.json", {}),
      fetchJsonSafe("data/federal_co.json", {}),
    ]);

  const dir = dirRaw || (await fetchJsonSafe("data/index.json", { jurisdictions: [] }));
  AppState.jurisdictions = dir?.jurisdictions || [];
  AppState.repsIndex = dir?.reps_index || [];
  AppState.lastUpdated = dir?.last_updated || dir?.generated_at || "";
  AppState.boundariesGeo = geo;
  AppState.upcomingMeetings = Array.isArray(upRaw) ? upRaw : upRaw?.meetings || upRaw?.upcoming || [];
  AppState.agendaPreviews = Array.isArray(prevRaw) ? prevRaw : prevRaw?.previews || prevRaw?.items || [];
  AppState.earlyWarnings = Array.isArray(warnRaw) ? warnRaw : warnRaw?.hearings || warnRaw?.items || [];
  AppState.alignmentMatrix = alignRaw;
  AppState.billLifecycles = lifeRaw?.by_jurisdiction || lifeRaw || {};
  AppState.scoringMethodology = scoreRaw;
  AppState.feedsIndex = feedRaw;
  AppState.officialContacts = contactsRaw?.by_jurisdiction || contactsRaw?.jurisdictions || contactsRaw || {};
  AppState.engagementGuides = engageRaw?.guides || engageRaw || {};
  AppState.federalCo = fedRaw?.districts || fedRaw || {};
  AppState.siteConfig = siteCfg || {};
  if (AppState.siteConfig?.cloudflare_analytics_token && !document.getElementById("cpCfBeacon")) {
    const s = document.createElement("script");
    s.id = "cpCfBeacon";
    s.defer = true;
    s.src = "https://static.cloudflareinsights.com/beacon.min.js";
    s.setAttribute("data-cf-beacon", JSON.stringify({ token: AppState.siteConfig.cloudflare_analytics_token }));
    document.head.appendChild(s);
  }

  // Drop any stale saved IDs that aren't active jurisdictions anymore
  const activeIdSet = new Set(AppState.jurisdictions.filter((j) => j.status === "active").map(jurIdOf));
  Array.from(AppState.selectedJurIds).forEach((id) => {
    if (!activeIdSet.has(id)) AppState.selectedJurIds.delete(id);
  });

  document.getElementById("lastUpdatedBadge").textContent = AppState.lastUpdated
    ? `Updated ${AppState.lastUpdated}`
    : `${activeIdSet.size} active Colorado jurisdictions`;

  // Wire Special District GitHub intake link
  const sdLink = document.getElementById("requestSpecialDistrictLink");
  if (sdLink) {
    sdLink.href = buildGithubRequestUrl({
      name: "Colorado Special District (Enter Name)",
      level: "special_district",
    });
  }

  // Wire static UI controls
  document.getElementById("addressLookupForm")?.addEventListener("submit", handleAddressSubmit);
  document.getElementById("useMyLocationBtn")?.addEventListener("click", handleUseMyLocation);

  document.getElementById("clearAllFiltersBtn")?.addEventListener("click", () => {
    AppState.selectedJurIds.clear();
    AppState.votesSearch = "";
    AppState.votesTopic = "all";
    AppState.votesCommercialOnly = false;
    AppState.votesSort = "date_desc";
    AppState.resolvedLocation = null;
    document.getElementById("resolvedPanel")?.classList.add("hidden");
    if (AppState.locationMarker && AppState.map) {
      AppState.map.removeLayer(AppState.locationMarker);
      AppState.locationMarker = null;
    }
    persistState();
    onSelectionChanged(false);
  });

  document.getElementById("printBriefingBtn")?.addEventListener("click", () => window.print());

  document.querySelectorAll(".ws-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      AppState.activeTab = btn.dataset.wsTab;
      persistState();
      renderWorkspace();
    });
  });

  document.querySelectorAll(".active-level-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      AppState.activeLevelFilter = pill.dataset.level;
      document.querySelectorAll(".active-level-pill").forEach((p) => {
        const isSel = p === pill;
        p.className = isSel
          ? "active-level-pill px-3 py-1.5 rounded-full text-xs font-semibold bg-[#1b3b4e] text-[#faf5eb] cursor-pointer"
          : "active-level-pill px-3 py-1.5 rounded-full text-xs font-semibold bg-white border border-[#1b3b4e]/20 text-[#1b3b4e] hover:bg-[#f4ecdc] cursor-pointer";
      });
      renderActiveDirectory();
    });
  });

  document.getElementById("unclaimedSearchInput")?.addEventListener("input", (e) => {
    AppState.unclaimedSearch = e.target.value;
    AppState.unclaimedCap = UNCLAIMED_PAGE_SIZE;
    renderUnclaimedDirectory();
  });

  document.querySelectorAll(".unc-tier-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      AppState.unclaimedTier = pill.dataset.tier;
      AppState.unclaimedCap = UNCLAIMED_PAGE_SIZE;
      document.querySelectorAll(".unc-tier-pill").forEach((p) => {
        const isSel = p === pill;
        p.className = isSel
          ? "unc-tier-pill px-3 py-1.5 rounded-full text-xs font-semibold bg-[#1b3b4e] text-[#faf5eb] cursor-pointer"
          : "unc-tier-pill px-3 py-1.5 rounded-full text-xs font-semibold bg-white border border-[#1b3b4e]/20 text-[#1b3b4e] cursor-pointer";
      });
      renderUnclaimedDirectory();
    });
  });

  document.getElementById("unclaimedShowMoreBtn")?.addEventListener("click", () => {
    AppState.unclaimedCap += UNCLAIMED_PAGE_SIZE;
    renderUnclaimedDirectory();
  });
  document.getElementById("unclaimedCollapseBtn")?.addEventListener("click", () => {
    AppState.unclaimedCap = UNCLAIMED_PAGE_SIZE;
    renderUnclaimedDirectory();
  });

  document.querySelectorAll("[data-open-modal]").forEach((btn) => {
    btn.addEventListener("click", () => openModal(btn.dataset.openModal));
  });
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  // Close modals on Escape key
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      ["repModal", "billModal", "commentComposerModal", "engageModal", "measures101Modal", "formulaModal", "alertsModal", "embedModal", "patronModal"].forEach(closeModal);
    }
  });

  initMap();
  wireGlobalSearch();
  populateUtilityModals();

  // Wire interactive tabs & cross-links inside the expanded 101 Guide modal
  function selectGuide101Tab(tabKey) {
    document.querySelectorAll(".guide101-tab").forEach((btn) => {
      const isAct = btn.dataset.guideTab === tabKey;
      btn.className = isAct
        ? "guide101-tab pb-2.5 border-b-2 border-[#c67749] text-[#1b3b4e] cursor-pointer"
        : "guide101-tab pb-2.5 border-b-2 border-transparent text-slate-500 hover:text-[#1b3b4e] cursor-pointer";
    });
    document.querySelectorAll(".guide101-panel").forEach((panel) => {
      panel.classList.toggle("hidden", panel.dataset.guidePanel !== tabKey);
    });
  }
  document.querySelectorAll(".guide101-tab").forEach((btn) => {
    btn.addEventListener("click", () => selectGuide101Tab(btn.dataset.guideTab));
  });
  document.getElementById("guide101OpenFormulaBtn")?.addEventListener("click", () => {
    closeModal("measures101Modal");
    openModal("formulaModal");
  });
  document.getElementById("guide101OpenAlertsBtn")?.addEventListener("click", () => {
    closeModal("measures101Modal");
    openModal("alertsModal");
  });
  renderActiveDirectory();
  renderUnclaimedDirectory();
  const urlParams = new URLSearchParams(window.location.search);
  const preJurRaw = urlParams.get("jur");
  let didPreScope = false;
  if (preJurRaw) {
    const requestedIds = preJurRaw.split(",").map((s) => s.trim()).filter(Boolean);
    const validIds = requestedIds.filter((id) => Boolean(getJurisdictionById(id)));
    if (validIds.length) {
      AppState.selectedJurIds.clear();
      validIds.forEach((id) => AppState.selectedJurIds.add(id));
      didPreScope = true;
    }
  }
  await renderWorkspace();
  if (didPreScope && !window.location.hash) {
    const wsEl =
      document.getElementById("workspaceSection") ||
      document.getElementById("workspaceTabs") ||
      document.getElementById("workspaceContent");
    if (wsEl) {
      setTimeout(() => wsEl.scrollIntoView({ behavior: "smooth", block: "start" }), 150);
    }
  }
  await handleHashRoute();
  window.addEventListener("hashchange", handleHashRoute);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}

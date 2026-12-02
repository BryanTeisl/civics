(function () {
  "use strict";

  var cachedDualLayer = null;
  var fetchPromise = null;

  function loadCoverageMap() {
    if (cachedDualLayer) return Promise.resolve(cachedDualLayer);
    if (!fetchPromise) {
      fetchPromise = fetch("data/parity_report.json")
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (doc) {
          cachedDualLayer = (doc && doc.dual_layer) ? doc.dual_layer : {};
          return cachedDualLayer;
        })
        .catch(function () {
          cachedDualLayer = {};
          return cachedDualLayer;
        });
    }
    return fetchPromise;
  }

  function currentJurisdictionIdFromHash() {
    var h = window.location.hash || "";
    var m = h.match(/^#\/jur\/([^?&#]+)/);
    return m ? decodeURIComponent(m[1]) : null;
  }

  function badgeTone(text) {
    var low = String(text || "").toLowerCase();
    if (low.indexOf("verified") >= 0 || low.indexOf("exact") >= 0 || low.indexOf("auditable") >= 0) {
      return "background:#e6f4ea;color:#137333;border:1px solid #ceead6;";
    }
    if (low.indexOf("at-large") >= 0 || low.indexOf("voice-vote") >= 0) {
      return "background:#e8f0fe;color:#1967d2;border:1px solid #d2e3fc;";
    }
    return "background:#fef7e0;color:#b06000;border:1px solid #fde293;";
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderDrawerForJurisdiction(jid) {
    var existing = document.getElementById("cp-coverage-trust-drawer");
    if (!jid) {
      if (existing) existing.remove();
      return;
    }

    loadCoverageMap().then(function (dual) {
      var entry = dual[jid];
      if (!entry || !entry.public_coverage) {
        if (existing) existing.remove();
        return;
      }
      var cov = entry.public_coverage;
      var host =
        document.querySelector("#jur-view, #jurisdiction-view, .jur-header, main") ||
        document.body;

      var wrap = document.getElementById("cp-coverage-trust-drawer");
      if (!wrap) {
        wrap = document.createElement("details");
        wrap.id = "cp-coverage-trust-drawer";
        wrap.style.cssText =
          "margin:12px 0;padding:10px 14px;border:1px solid #d7e2ea;border-radius:10px;" +
          "background:#f8fbfd;font-size:13px;color:#1f2937;";
        host.insertBefore(wrap, host.firstChild);
      }

      var badges = [cov.roster_badge, cov.district_badge, cov.votes_badge]
        .filter(Boolean)
        .map(function (b) {
          return (
            '<span style="display:inline-block;margin:3px 6px 3px 0;padding:3px 9px;' +
            'border-radius:999px;font-weight:600;font-size:12px;' + badgeTone(b) + '">' +
            escapeHtml(b) + "</span>"
          );
        })
        .join("");

      wrap.innerHTML =
        '<summary style="cursor:pointer;font-weight:700;list-style:none;display:flex;' +
        'justify-content:space-between;align-items:center;gap:8px;">' +
        '<span>Data Coverage &amp; Trust — ' + escapeHtml(entry.name) + '</span>' +
        '<span style="font-weight:400;color:#64748b;font-size:12px;">Last Synced: ' +
        escapeHtml(cov.last_synced || "—") + " ▾</span></summary>" +
        '<div style="margin-top:8px;">' + badges + "</div>" +
        '<div style="margin-top:8px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">' +
        '<span style="color:#475569;font-size:12px;">All records link directly to official municipal portals.</span>' +
        '<button type="button" id="cp-report-fix-btn" ' +
        'style="padding:5px 10px;border:none;border-radius:6px;background:#0f172a;color:#fff;' +
        'font-weight:600;font-size:12px;cursor:pointer;">Report Missing Data / Request Fix</button>' +
        "</div>";

      var btn = document.getElementById("cp-report-fix-btn");
      if (btn) {
        btn.onclick = function () {
          if (window.CivicPulseIntake && typeof window.CivicPulseIntake.open === "function") {
            window.CivicPulseIntake.open(cov.intake_payload || {
              requestType: "data_fix",
              jurisdictionId: jid,
              jurisdictionName: entry.name,
              component: "data_coverage",
            });
          }
        };
      }
    });
  }

  function syncDrawer() {
    renderDrawerForJurisdiction(currentJurisdictionIdFromHash());
  }

  window.addEventListener("hashchange", syncDrawer);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", syncDrawer);
  } else {
    syncDrawer();
  }
})();

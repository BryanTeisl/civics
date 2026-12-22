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

  function renderForJurisdictions(jurIds) {
    var existing = document.getElementById("cp-coverage-trust-drawer");
    var ids = Array.isArray(jurIds) ? jurIds.filter(Boolean) : [];
    if (!ids.length) {
      if (existing) existing.remove();
      return;
    }

    loadCoverageMap().then(function (dual) {
      var entries = ids.map(function (id) { return dual[id]; }).filter(function (e) { return e && e.public_coverage; });
      if (!entries.length) {
        if (existing) existing.remove();
        return;
      }

      var host =
        document.getElementById("workspaceSection") ||
        document.getElementById("workspace-section") ||
        document.getElementById("workspace-content") ||
        document.querySelector("main") ||
        document.body;

      var wrap = document.getElementById("cp-coverage-trust-drawer");
      if (!wrap) {
        wrap = document.createElement("details");
        wrap.id = "cp-coverage-trust-drawer";
        wrap.style.cssText =
          "margin:10px 0 14px 0;padding:10px 14px;border:1px solid #d7e2ea;border-radius:10px;" +
          "background:#f8fbfd;font-size:13px;color:#1f2937;";
        host.insertBefore(wrap, host.firstChild);
      }

      var rowsHtml = entries.map(function (entry) {
        var cov = entry.public_coverage;
        var badges = [cov.roster_badge, cov.district_badge, cov.votes_badge]
          .filter(Boolean)
          .map(function (b) {
            return (
              '<span style="display:inline-block;margin:2px 6px 2px 0;padding:2px 8px;' +
              'border-radius:999px;font-weight:600;font-size:11px;' + badgeTone(b) + '">' +
              escapeHtml(b) + "</span>"
            );
          })
          .join("");
        return (
          '<div style="padding:6px 0;border-top:1px solid #e2e8f0;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">' +
          '  <div><strong style="font-size:12px;">' + escapeHtml(entry.name) + '</strong> ' +
          '    <span style="color:#64748b;font-size:11px;">(Synced ' + escapeHtml(cov.last_synced || "—") + ')</span>' +
          '    <div style="margin-top:3px;">' + badges + '</div>' +
          '  </div>' +
          '  <button type="button" data-cp-fix-jur="' + escapeHtml(entry.jurisdiction_id) + '" ' +
          '    style="padding:4px 9px;border:none;border-radius:6px;background:#0f172a;color:#fff;font-weight:600;font-size:11px;cursor:pointer;">Report Fix</button>' +
          '</div>'
        );
      }).join("");

      wrap.innerHTML =
        '<summary style="cursor:pointer;font-weight:700;list-style:none;display:flex;justify-content:space-between;align-items:center;">' +
        '<span>Data Coverage &amp; Trust (' + entries.length + ' selected)</span>' +
        '<span style="font-weight:400;color:#64748b;font-size:12px;">Inspect sources &amp; badges ▾</span></summary>' +
        '<div style="margin-top:6px;">' + rowsHtml + '</div>';

      wrap.querySelectorAll("[data-cp-fix-jur]").forEach(function (btn) {
        btn.onclick = function () {
          var targetId = btn.getAttribute("data-cp-fix-jur");
          var item = dual[targetId];
          if (window.CivicPulseIntake && item && item.public_coverage) {
            window.CivicPulseIntake.open(item.public_coverage.intake_payload || {
              requestType: "data_fix",
              jurisdictionId: targetId,
              jurisdictionName: item.name,
              component: "data_coverage",
            });
          }
        };
      });
    });
  }

  window.CivicPulseCoverage = { renderForJurisdictions: renderForJurisdictions };
})();

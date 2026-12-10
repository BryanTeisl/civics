(function () {
  "use strict";

  var modalEl = null;
  function escText(s) { return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  var currentPayload = {};

  function ensureModal() {
    if (modalEl) return modalEl;
    modalEl = document.createElement("div");
    modalEl.id = "cp-intake-modal";
    modalEl.style.cssText =
      "display:none;position:fixed;inset:0;background:rgba(15,23,42,0.58);z-index:9999;" +
      "align-items:center;justify-content:center;padding:16px;";
    modalEl.innerHTML =
      '<div style="background:#fff;border-radius:14px;max-width:440px;width:100%;padding:20px;box-shadow:0 20px 50px rgba(0,0,0,0.22);font-family:system-ui,sans-serif;">' +
      '  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">' +
      '    <strong id="cp-intake-title" style="font-size:16px;color:#0f172a;">Request Coverage / Report Fix</strong>' +
      '    <button type="button" id="cp-intake-close" style="border:none;background:none;font-size:18px;cursor:pointer;color:#64748b;">✕</button>' +
      '  </div>' +
      '  <p id="cp-intake-subtitle" style="font-size:12px;color:#475569;margin:0 0 12px 0;">No account required. Your request goes straight into our prioritization queue.</p>' +
      '  <form id="cp-intake-form">' +
      '    <input type="text" name="website_hp" tabindex="-1" autocomplete="off" style="display:none;" />' +
      '    <label style="display:block;font-size:12px;font-weight:600;color:#334155;margin-bottom:4px;">Details (optional for city requests)</label>' +
      '    <textarea id="cp-intake-details" rows="3" placeholder="e.g., Missing Ward 2 councilmember or link to city meeting portal..." style="width:100%;box-sizing:border-box;border:1px solid #cbd5e1;border-radius:8px;padding:8px;font-size:13px;margin-bottom:10px;"></textarea>' +
      '    <label style="display:block;font-size:12px;font-weight:600;color:#334155;margin-bottom:4px;">Email for update (optional)</label>' +
      '    <input id="cp-intake-email" type="email" placeholder="you@example.com" style="width:100%;box-sizing:border-box;border:1px solid #cbd5e1;border-radius:8px;padding:8px;font-size:13px;margin-bottom:12px;" />' +
      '    <div id="cp-intake-status" style="font-size:12px;margin-bottom:10px;display:none;"></div>' +
      '    <button type="submit" id="cp-intake-submit" style="width:100%;padding:10px;border:none;border-radius:8px;background:#2563eb;color:#fff;font-weight:600;font-size:13px;cursor:pointer;">Submit Request</button>' +
      '  </form>' +
      '</div>';

    document.body.appendChild(modalEl);
    document.getElementById("cp-intake-close").onclick = closeModal;
    modalEl.addEventListener("click", function (e) { if (e.target === modalEl) closeModal(); });
    document.getElementById("cp-intake-form").addEventListener("submit", handleSubmit);
    return modalEl;
  }

  function openModal(opts) {
    ensureModal();
    currentPayload = {
      request_type: opts.requestType || "jurisdiction_request",
      jurisdiction_id: opts.jurisdictionId || "",
      jurisdiction_name: opts.jurisdictionName || "",
      component: opts.component || "general",
    };
    document.getElementById("cp-intake-title").textContent =
      currentPayload.request_type === "data_fix"
        ? "Report Missing Data — " + (currentPayload.jurisdiction_name || "Jurisdiction")
        : "Request Coverage — " + (currentPayload.jurisdiction_name || "Jurisdiction");
    document.getElementById("cp-intake-details").value = "";
    document.getElementById("cp-intake-status").style.display = "none";
    document.getElementById("cp-intake-submit").disabled = false;
    modalEl.style.display = "flex";
  }

  function closeModal() {
    if (modalEl) modalEl.style.display = "none";
  }

  function handleSubmit(e) {
    e.preventDefault();
    var btn = document.getElementById("cp-intake-submit");
    var statusEl = document.getElementById("cp-intake-status");
    btn.disabled = true;
    statusEl.style.display = "block";
    statusEl.style.color = "#475569";
    statusEl.textContent = "Submitting...";

    var body = Object.assign({}, currentPayload, {
      details: document.getElementById("cp-intake-details").value.trim(),
      reporter_email: document.getElementById("cp-intake-email").value.trim(),
      website_hp: e.target.elements.website_hp.value,
    });

    fetch("/api/intake", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    })
      .then(function (r) {
        return r.text().then(function (rawText) {
          var parsed = {};
          if (rawText) {
            try {
              parsed = JSON.parse(rawText);
            } catch (_) {
              var plain = rawText.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim().slice(0, 120);
              throw new Error(
                "Intake API returned non-JSON (HTTP " + r.status + ")" + (plain ? ": " + plain : "")
              );
            }
          }
          return { ok: r.ok, status: r.status, data: parsed };
        });
      })
      .then(function (res) {
        if (!res.ok) {
          throw new Error((res.data && res.data.error) || ("Submission failed (HTTP " + res.status + ")"));
        }
        statusEl.style.color = "#15803d";
        statusEl.textContent = "Logged! Your request is now in the CivicPulse queue.";
        setTimeout(closeModal, 1400);
      })
      .catch(function (err) {
        statusEl.style.color = "#b91c1c";
        var msg = (err && err.message) || "Could not submit right now.";
        var ghUrl =
          "https://github.com/BryanTeisl/civics/issues/new?labels=jurisdiction-request&title=" +
          encodeURIComponent("Request coverage: " + (currentPayload.jurisdiction_name || currentPayload.jurisdiction_id || "Jurisdiction"));
        statusEl.innerHTML =
          escText(msg) +
          ' <a href="' + ghUrl + '" target="_blank" rel="noopener noreferrer" style="color:#1d4ed8;text-decoration:underline;margin-left:4px;">Submit via GitHub instead</a>';
        btn.disabled = false;
      });
  }


  // Automatically intercept GitHub issues/new links so residents never need a GitHub account
  document.addEventListener("click", function (e) {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;
    var link = e.target && e.target.closest ? e.target.closest('a[href*="github.com/BryanTeisl/civics/issues/new"]') : null;
    if (!link) return;
    e.preventDefault();
    try {
      var u = new URL(link.href);
      var title = u.searchParams.get("title") || "";
      var body = u.searchParams.get("body") || "";
      var labels = (u.searchParams.get("labels") || "").toLowerCase();
      var ocdMatch = body.match(/ocd-division\/[^\s`)]+/i);
      var cleanName = title.replace(/^\[.*?\]\s*/, "").split(":")[0].trim() || "Selected Jurisdiction";
      openModal({
        requestType: labels.indexOf("data-fix") >= 0 ? "data_fix" : "jurisdiction_request",
        jurisdictionId: ocdMatch ? ocdMatch[0] : cleanName.toLowerCase().replace(/[^a-z0-9]+/g, "_"),
        jurisdictionName: cleanName,
        component: labels.indexOf("data-fix") >= 0 ? "data_coverage" : "general",
      });
    } catch (_) {
      openModal({ requestType: "jurisdiction_request", jurisdictionId: "unknown", jurisdictionName: "Jurisdiction" });
    }
  });

  window.CivicPulseIntake = { open: openModal, close: closeModal };
})();

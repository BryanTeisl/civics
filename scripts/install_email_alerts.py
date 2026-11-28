"""Upgrades CivicPulse UI from RSS feeds to native per-jurisdiction Email Alerts."""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

NEW_EMAIL_MODAL_JS = '// 2. Email Alerts Modal (Per-Jurisdiction Subscription -> POST /api/subscribe)\n  window.renderEmailAlertsModal = function renderEmailAlertsModal() {\n    const aBody = document.getElementById("alertsModalBody");\n    if (!aBody) return;\n    const activeJurs = AppState.jurisdictions\n      .filter((j) => j.status === "active")\n      .sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));\n\n    const preChecked = new Set(AppState.selectedJurIds);\n    const checksHtml = activeJurs\n      .map((j) => {\n        const jid = jurIdOf(j);\n        const checked = preChecked.has(jid) ? "checked" : "";\n        return `\n          <label class="flex items-center gap-2 p-2 rounded-lg border border-slate-200 hover:bg-[#faf5eb] cursor-pointer text-xs">\n            <input type="checkbox" name="alertJur" value="${esc(jid)}" data-jur-name="${esc(j.name)}" ${checked} class="rounded text-[#1b3b4e]" />\n            <span class="font-medium text-[#142834] truncate">${esc(j.name)}</span>\n          </label>\n        `;\n      })\n      .join("");\n\n    aBody.innerHTML = `\n      <div class="flex items-start justify-between gap-3">\n        <div>\n          <h3 class="text-lg font-bold text-[#142834]">Local Government Email Alerts</h3>\n          <p class="text-xs text-slate-600 mt-0.5">\n            Get upcoming agendas before the vote and key roll-call recaps, filtered strictly to the communities you care about. Free, zero spam, 1-click unsubscribe.\n          </p>\n        </div>\n        <button type="button" data-close-modal="alertsModal" class="px-2.5 py-1 rounded-lg border border-slate-200 text-xs font-semibold text-slate-600 hover:bg-slate-100 cursor-pointer shrink-0">&#10005; Close</button>\n      </div>\n\n      <form id="emailAlertsForm" class="space-y-4">\n        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">\n          <div>\n            <label for="alertEmailInput" class="block text-xs font-bold text-[#1b3b4e] mb-1">Email Address</label>\n            <input\n              id="alertEmailInput"\n              type="email"\n              required\n              placeholder="you@example.com"\n              class="w-full rounded-xl border border-[#1b3b4e]/25 bg-[#faf5eb]/60 px-3 py-2 text-sm text-[#142834] focus:bg-white focus:border-[#c67749] focus:outline-none"\n            />\n          </div>\n          <div>\n            <label for="alertFreqSelect" class="block text-xs font-bold text-[#1b3b4e] mb-1">Alert Cadence</label>\n            <select id="alertFreqSelect" class="w-full rounded-xl border border-[#1b3b4e]/25 bg-white px-3 py-2 text-sm font-medium text-[#142834]">\n              <option value="weekly">Weekly Briefing (Agendas + Key Votes)</option>\n              <option value="before_vote">Before-the-Vote Agenda Alerts Only</option>\n            </select>\n          </div>\n        </div>\n\n        <div class="space-y-2">\n          <div class="flex items-center justify-between">\n            <span class="text-xs font-bold text-[#1b3b4e]">Choose Jurisdictions to Follow</span>\n            <span class="text-[11px] text-slate-500">${preChecked.size ? `${preChecked.size} pre-selected from your filter` : "Pick 1 or more"}</span>\n          </div>\n          <div class="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-56 overflow-y-auto pr-1">${checksHtml}</div>\n        </div>\n\n        <div id="emailAlertsFeedback" class="hidden p-3 rounded-xl text-xs font-semibold"></div>\n\n        <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100">\n          <span class="text-[11px] text-slate-500">Your email is never sold or shared. Unsubscribe in 1 click anytime.</span>\n          <button type="submit" id="emailAlertsSubmitBtn" class="px-4 py-2 rounded-xl bg-[#c67749] hover:bg-[#b56638] text-[#faf5eb] text-xs sm:text-sm font-semibold transition cursor-pointer">\n            Subscribe to Alerts\n          </button>\n        </div>\n      </form>\n    `;\n\n    aBody.querySelector("[data-close-modal]")?.addEventListener("click", () => closeModal("alertsModal"));\n    aBody.querySelector("#emailAlertsForm")?.addEventListener("submit", async (e) => {\n      e.preventDefault();\n      const email = (document.getElementById("alertEmailInput")?.value || "").trim();\n      const frequency = document.getElementById("alertFreqSelect")?.value || "weekly";\n      const boxes = Array.from(aBody.querySelectorAll(\'input[name="alertJur"]:checked\'));\n      const jurisdiction_ids = boxes.map((b) => b.value);\n      const jurisdiction_names = boxes.map((b) => b.dataset.jurName || b.value);\n      const fb = document.getElementById("emailAlertsFeedback");\n      const btn = document.getElementById("emailAlertsSubmitBtn");\n\n      if (!jurisdiction_ids.length) {\n        fb.className = "p-3 rounded-xl text-xs font-semibold bg-amber-50 text-amber-900 border border-amber-200";\n        fb.textContent = "Please check at least one jurisdiction above.";\n        return;\n      }\n\n      btn.disabled = true;\n      btn.textContent = "Subscribing...";\n\n      try {\n        const res = await fetch("/api/subscribe", {\n          method: "POST",\n          headers: { "Content-Type": "application/json" },\n          body: JSON.stringify({ email, jurisdiction_ids, jurisdiction_names, frequency }),\n        });\n        const data = await res.json().catch(() => ({}));\n        if (res.ok && data.ok) {\n          fb.className = "p-3 rounded-xl text-xs font-semibold bg-emerald-50 text-emerald-900 border border-emerald-200";\n          fb.textContent = data.message || `Subscribed to ${jurisdiction_ids.length} jurisdiction(s)!`;\n        } else {\n          fb.className = "p-3 rounded-xl text-xs font-semibold bg-rose-50 text-rose-900 border border-rose-200";\n          fb.textContent = data.error || "Subscription endpoint is not active on this host yet (deploy on Cloudflare Pages with D1 bound).";\n        }\n      } catch {\n        fb.className = "p-3 rounded-xl text-xs font-semibold bg-amber-50 text-amber-900 border border-amber-200";\n        fb.textContent = "Local preview detected — deploy to Cloudflare Pages with your free D1 binding to activate live subscriptions.";\n      } finally {\n        btn.disabled = false;\n        btn.textContent = "Subscribe to Alerts";\n      }\n    });\n  };\n  window.renderEmailAlertsModal();\n\n  // 3. Embed Modal'


def patch_index_html() -> None:
    p = REPO_ROOT / "public" / "index.html"
    assert p.exists(), "Missing public/index.html"
    src = p.read_text(encoding="utf-8")

    src = src.replace("RSS Alerts", "&#9993;&#65039; Email Alerts")
    src = src.replace(">RSS Feeds</button>", ">Email Alerts</button>")
    src = src.replace('<a href="feeds/all.xml">All Colorado Votes (RSS)</a>\n', "")
    src = src.replace("<!-- RSS Alerts Modal -->", "<!-- Email Alerts Subscription Modal -->")

    p.write_text(src, encoding="utf-8")
    print("[PATCHED] Replaced RSS buttons with Email Alerts in public/index.html")


def patch_civicpulse_app_js() -> None:
    p = REPO_ROOT / "public" / "js" / "civicpulse_app.js"
    assert p.exists(), "Missing public/js/civicpulse_app.js"
    src = p.read_text(encoding="utf-8")

    src = src.replace("Subscribe to RSS Alerts", "&#9993;&#65039; Email Alerts for These Jurisdictions")
    src = src.replace("Get Weekly Email Alerts &#8599;", "&#9993;&#65039; Email Alerts for These Jurisdictions")

    m = re.search(
        r"// 2\. (?:RSS|Email) Alerts Modal.*?// 3\. Embed Modal",
        src,
        re.DOTALL,
    )
    assert m, "Could not locate Alerts Modal block in public/js/civicpulse_app.js"
    src = src.replace(m.group(0), NEW_EMAIL_MODAL_JS, 1)

    old_open = """function openModal(id) {
  const el = document.getElementById(id);
  if (el) el.classList.remove("hidden");
}"""
    new_open = """function openModal(id) {
  if (id === "alertsModal" && typeof window.renderEmailAlertsModal === "function") {
    window.renderEmailAlertsModal();
  }
  const el = document.getElementById(id);
  if (el) el.classList.remove("hidden");
}"""
    if old_open in src:
        src = src.replace(old_open, new_open, 1)

    assert src.count("{") == src.count("}"), "JS brace mismatch in civicpulse_app.js"
    assert src.count("(") == src.count(")"), "JS paren mismatch in civicpulse_app.js"
    p.write_text(src, encoding="utf-8")
    print("[PATCHED] Replaced RSS modal with live per-jurisdiction Email Alerts modal in public/js/civicpulse_app.js")


def main() -> None:
    parser = argparse.ArgumentParser(description="Switch CivicPulse UI from RSS to per-jurisdiction Email Alerts")
    parser.add_argument("--purge-rss-files", action="store_true", help="Also delete public/feeds/ XML files")
    args = parser.parse_args()

    patch_index_html()
    patch_civicpulse_app_js()

    if args.purge_rss_files:
        feeds_dir = REPO_ROOT / "public" / "feeds"
        if feeds_dir.exists():
            shutil.rmtree(feeds_dir)
            print("[REMOVED] Deleted public/feeds/ XML directory")


if __name__ == "__main__":
    main()

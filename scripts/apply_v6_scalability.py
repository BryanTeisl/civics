"""One-command idempotent installer for CivicPulse v6 Scalability & Link Resilience.

Performs:
  1. Applies SQLite link-health / circuit-breaker schema migration on `core_civic.db`
  2. Applies declarative `config/jurisdictions.json` (switches Poudre SD -> `diligent`)
  3. Hardens `public/js/civicpulse_app.js`:
       - Adds bulletproof `onerror` CSS monogram fallback to all rep portrait <img> tags
       - Adds safe URL canonicalization / dead-placeholder guard
       - Adds default 60-day near-term window + toggle to "Before the Vote"
  4. Hooks `diligent` sync and offline `link_health` canonicalization into `scripts/run_daily.ps1`
"""
from __future__ import annotations

import argparse
import re
import sqlite3
from pathlib import Path

from civicpulse.pipeline.link_health import canonicalize_database_urls, ensure_health_schema
from civicpulse.pipeline.sync_config import sync_declarative_config


def patch_frontend_resilience(js_path: Path) -> bool:
    if not js_path.exists():
        print(f"[SKIP] {js_path} not found.")
        return False
    src = js_path.read_text(encoding="utf-8")
    changed = False

    if "window.__cpImgFallback" not in src:
        helper = (
            '\n// v6 Scalability: swap broken external .gov rep headshots to clean initials monogram\n'
            'window.__cpImgFallback = function(imgEl) {\n'
            '  if (!imgEl || imgEl.dataset.cpFallbackDone) return;\n'
            '  imgEl.dataset.cpFallbackDone = "1";\n'
            '  const name = imgEl.getAttribute("alt") || "CP";\n'
            '  const initials = name.split(/\\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "CP";\n'
            '  const span = document.createElement("span");\n'
            '  span.className = "w-11 h-11 rounded-full bg-[#1b3b4e] text-[#faf5eb] text-xs font-bold flex items-center justify-center shrink-0";\n'
            '  span.textContent = initials;\n'
            '  imgEl.replaceWith(span);\n'
            '};\n'
        )
        src = helper + src
        changed = True

    def _add_onerror(m: re.Match) -> str:
        tag = m.group(0)
        if "onerror=" in tag or "assets/logo.png" in tag:
            return tag
        return tag.replace("<img ", '<img onerror="window.__cpImgFallback(this)" ', 1)

    new_src = re.sub(r"<img\s[^>]+>", _add_onerror, src)
    if new_src != src:
        src = new_src
        changed = True

    if "blob.core.windows.net" not in src and "function normalizeHumanPortalUrl(" in src:
        m = re.search(r"function normalizeHumanPortalUrl\([^)]*\)\s*\{", src)
        if m:
            guard = (
                '\n  const _low = String(url || "").toLowerCase();\n'
                '  if (!_low || _low.includes("example.com") || _low.includes("city.gov") || '
                '(_low.includes("blob.core.windows.net") && _low.includes("sig="))) return "";\n'
            )
            src = src[: m.end()] + guard + src[m.end() :]
            changed = True

    if "showFarFutureMeetings" not in src and "function renderTabBeforeTheVote()" in src:
        src = src.replace(
            "  activeTab: ",
            "  showFarFutureMeetings: false,\n  activeTab: ",
            1,
        )
        m_dates = re.search(
            r"const dates = Array\.from\(byDate\.keys\(\)\)\.sort\(\);",
            src,
        )
        if m_dates:
            replacement = (
                'const allDates = Array.from(byDate.keys()).sort();\n'
                '  const cutoffDate = new Date(Date.now() + 60 * 86400000).toISOString().slice(0, 10);\n'
                '  const nearDates = allDates.filter((d) => d === "undated" || d <= cutoffDate);\n'
                '  const farCount = allDates.length - nearDates.length;\n'
                '  const dates = (AppState.showFarFutureMeetings || nearDates.length === 0) ? allDates : nearDates;'
            )
            src = src.replace(m_dates.group(0), replacement, 1)

            toggle_anchor = 'panel.innerHTML = sections.join("");'
            if toggle_anchor in src:
                toggle_block = (
                    'const farToggleHtml = farCount > 0\n'
                    '    ? `<div class="pt-2 text-center">\n'
                    '         <button type="button" id="toggleFarFutureBtn" class="px-3.5 py-1.5 rounded-xl border border-slate-300 bg-white hover:bg-slate-50 text-xs font-semibold text-[#1b3b4e] cursor-pointer">\n'
                    '           ${AppState.showFarFutureMeetings ? "Hide far-future placeholder dates (>60 days)" : `Show ${farCount} far-future placeholder date(s) (>60 days)`}\n'
                    '         </button>\n'
                    '       </div>`\n'
                    '    : "";\n'
                    '  panel.innerHTML = sections.join("") + farToggleHtml;\n'
                    '  document.getElementById("toggleFarFutureBtn")?.addEventListener("click", () => {\n'
                    '    AppState.showFarFutureMeetings = !AppState.showFarFutureMeetings;\n'
                    '    renderTabBeforeTheVote();\n'
                    '  });'
                )
                src = src.replace(toggle_anchor, toggle_block, 1)
            changed = True

    if changed:
        assert src.count("{") == src.count("}"), "JS brace mismatch after v6 patch!"
        assert src.count("(") == src.count(")"), "JS paren mismatch after v6 patch!"
        js_path.write_text(src, encoding="utf-8")
        print(f"[PATCHED] Hardened {js_path} (img onerror fallback, SAS guard, 60-day agenda window).")
    else:
        print(f"[OK] {js_path} already hardened.")
    return changed


def patch_run_daily_ps1(ps1_path: Path) -> bool:
    if not ps1_path.exists():
        print(f"[SKIP] {ps1_path} not found.")
        return False
    src = ps1_path.read_text(encoding="utf-8")
    changed = False

    if "civicpulse.pipeline.link_health" not in src:
        ps1_path.with_suffix(".ps1.v6.bak").write_text(src, encoding="utf-8")
        anchor = "python -m civicpulse.pipeline.export_enhancements"
        if anchor in src:
            hook = (
                f"{anchor}\n"
                "python -m civicpulse.pipeline.link_health --db core_civic.db --public-dir public --canonicalize-only"
            )
            src = src.replace(anchor, hook, 1)
            changed = True

    if "civicpulse.adapters.diligent" not in src:
        anchor_w = "python -m civicpulse.cli watch"
        if anchor_w in src:
            src = src.replace(
                anchor_w,
                f"{anchor_w}\n    python -m civicpulse.adapters.diligent --db core_civic.db --sync-all",
                1,
            )
            changed = True

    if changed:
        ps1_path.write_text(src, encoding="utf-8")
        print(f"[PATCHED] Hooked diligent sync & offline link_health canonicalizer into {ps1_path}.")
    else:
        print(f"[OK] {ps1_path} already includes v6 hooks.")
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply CivicPulse v6 Scalability & Link Resilience")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--public-dir", default="public")
    parser.add_argument("--apply-rosters", action="store_true")
    args = parser.parse_args()

    db = Path(args.db)
    pub = Path(args.public_dir)

    if db.exists():
        conn = sqlite3.connect(db)
        added = ensure_health_schema(conn)
        canon = canonicalize_database_urls(conn)
        conn.close()
        print("[SCHEMA]", added)
        print("[DB-CANON]", canon)
        cfg_res = sync_declarative_config(
            db_path=db,
            jurisdictions_cfg_path=Path("config/jurisdictions.json"),
            rosters_cfg_path=Path("config/rosters/verified_overrides.json"),
            apply_rosters=args.apply_rosters,
        )
        print("[CONFIG]", cfg_res)
    else:
        print(f"[WARN] {db} not found; skipping DB migration.")

    patch_frontend_resilience(pub / "js" / "civicpulse_app.js")
    patch_run_daily_ps1(Path("scripts/run_daily.ps1"))
    print("[DONE] CivicPulse v6 scalability & link-resilience installation complete.")


if __name__ == "__main__":
    main()

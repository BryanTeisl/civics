"""Zero-Node Tailwind CSS Production Builder (scripts/build_frontend_css.py).

Replaces runtime `cdn.tailwindcss.com` with a pre-compiled, tiny static stylesheet
(`public/assets/styles.css`) using Tailwind CSS's official standalone Windows binary
(no Node.js / npm required).

Usage:
  python scripts/build_frontend_css.py --build          # download CLI if needed & compile CSS
  python scripts/build_frontend_css.py --build --swap   # compile CSS and switch index.html off CDN
  python scripts/build_frontend_css.py --status         # check whether static CSS is active
"""
from __future__ import annotations

import argparse
import subprocess
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "build" / "bin"
TAILWIND_BIN = BIN_DIR / "tailwindcss.exe"
TAILWIND_RELEASE_URL = (
    "https://github.com/tailwindlabs/tailwindcss/releases/download/v3.4.17/tailwindcss-windows-x64.exe"
)
INPUT_CSS = REPO_ROOT / "build" / "tailwind_input.css"
CONFIG_JS = REPO_ROOT / "build" / "tailwind.config.js"
OUTPUT_CSS = REPO_ROOT / "public" / "assets" / "styles.css"
INDEX_HTML = REPO_ROOT / "public" / "index.html"
CDN_TAG = '<script src="https://cdn.tailwindcss.com"></script>'
STATIC_TAG = '<link rel="stylesheet" href="assets/styles.css" />'


def ensure_tailwind_binary() -> Path:
    if TAILWIND_BIN.exists() and TAILWIND_BIN.stat().st_size > 1_000_000:
        return TAILWIND_BIN
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[CSS] Downloading Tailwind standalone CLI to {TAILWIND_BIN}...")
    urllib.request.urlretrieve(TAILWIND_RELEASE_URL, TAILWIND_BIN)
    return TAILWIND_BIN


def build_static_css() -> Path:
    exe = ensure_tailwind_binary()
    INPUT_CSS.parent.mkdir(parents=True, exist_ok=True)
    INPUT_CSS.write_text("@tailwind base;\n@tailwind components;\n@tailwind utilities;\n", encoding="utf-8")
    CONFIG_JS.write_text(
        'module.exports = { content: ["./public/**/*.html", "./public/js/**/*.js"], theme: { extend: {} }, plugins: [] };\n',
        encoding="utf-8",
    )
    OUTPUT_CSS.parent.mkdir(parents=True, exist_ok=True)
    subprocess.check_call(
        [str(exe), "-c", str(CONFIG_JS), "-i", str(INPUT_CSS), "-o", str(OUTPUT_CSS), "--minify"],
        cwd=str(REPO_ROOT),
    )
    kb = round(OUTPUT_CSS.stat().st_size / 1024, 1)
    print(f"[CSS] Compiled static Tailwind CSS -> {OUTPUT_CSS} ({kb} KB)")
    return OUTPUT_CSS


def swap_index_to_static_css(index_path: Path = INDEX_HTML) -> bool:
    if not index_path.exists():
        return False
    src = index_path.read_text(encoding="utf-8")
    if STATIC_TAG in src:
        print("[CSS] public/index.html already uses static assets/styles.css")
        return False
    if CDN_TAG not in src:
        print("[CSS][WARN] CDN tag not found in public/index.html; leaving unchanged.")
        return False
    index_path.write_text(src.replace(CDN_TAG, STATIC_TAG, 1), encoding="utf-8")
    print("[CSS] Switched public/index.html from runtime Play CDN -> static assets/styles.css")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Build static Tailwind CSS for CivicPulse without Node.js.")
    parser.add_argument("--build", action="store_true", help="Compile public/assets/styles.css")
    parser.add_argument("--swap", action="store_true", help="Replace cdn.tailwindcss.com with static link in index.html")
    parser.add_argument("--status", action="store_true", help="Print current CSS setup status")
    args = parser.parse_args()

    if args.status or (not args.build and not args.swap):
        idx = INDEX_HTML.read_text(encoding="utf-8") if INDEX_HTML.exists() else ""
        print(
            f"[CSS] static_css_exists={OUTPUT_CSS.exists()} | "
            f"uses_cdn={CDN_TAG in idx} | uses_static={STATIC_TAG in idx}"
        )
        return 0

    if args.build:
        build_static_css()
    if args.swap:
        swap_index_to_static_css()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

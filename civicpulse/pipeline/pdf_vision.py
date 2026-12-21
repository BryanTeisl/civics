"""Multimodal Vision / OCR fallback for scanned image PDFs (civicpulse/pipeline/pdf_vision.py).

Only invoked when standard pypdf text extraction yields < 120 chars.
Supports two zero-bloat backends in priority order:
  1. Gemini Multimodal PDF (if GEMINI_API_KEY is set and google-genai is installed) —
     reads raw PDF bytes directly with zero image-rendering dependencies.
  2. Local Ollama Vision (if OLLAMA_VISION_MODEL is set/available, e.g. `qwen2.5vl:3b`) —
     extracts embedded page images directly via pypdf (`page.images`) or PyMuPDF (`fitz`).
If neither backend is available, returns "" gracefully without breaking the pipeline.
"""
from __future__ import annotations

import argparse
import base64
import io
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from civicpulse.agents.flash_fallback import get_gemini_api_key
from civicpulse.config import SETTINGS

DEFAULT_GEMINI_VISION_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OLLAMA_VISION_MODEL = os.getenv("OLLAMA_VISION_MODEL", "")
MIN_TEXT_THRESHOLD = 120
MAX_VISION_PAGES = int(os.getenv("CIVICPULSE_VISION_MAX_PAGES", "12"))

TRANSCRIPTION_PROMPT = (
    "Transcribe all readable text from this scanned local government meeting minutes document verbatim. "
    "Preserve headings, ordinance/resolution numbers, motion text, vote tallies, and individual member roll-call votes. "
    "Output plain text only without commentary."
)


def _extract_embedded_images_from_pdf(pdf_bytes: bytes, max_pages: int = MAX_VISION_PAGES) -> List[bytes]:
    """Extracts page image bytes using PyMuPDF (if installed) or pypdf embedded images (zero extra deps)."""
    try:
        import fitz  # type: ignore

        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        out: List[bytes] = []
        for page in list(doc)[:max_pages]:
            pix = page.get_pixmap(dpi=150)
            out.append(pix.tobytes("png"))
        doc.close()
        return out
    except Exception:
        pass

    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        out = []
        for page in reader.pages[:max_pages]:
            imgs = getattr(page, "images", None) or []
            for img in imgs:
                data = getattr(img, "data", None)
                if data:
                    out.append(bytes(data))
                    break  # one full-page scan image per page
        return out
    except Exception:
        return []


def _transcribe_via_gemini(pdf_bytes: bytes, model: Optional[str] = None) -> str:
    api_key = get_gemini_api_key()
    if not api_key:
        return ""
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except Exception:
        return ""

    client = genai.Client(api_key=api_key)
    target_model = model or os.getenv("CIVICPULSE_VISION_MODEL", DEFAULT_GEMINI_VISION_MODEL)
    resp = client.models.generate_content(
        model=target_model,
        contents=[
            types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
            TRANSCRIPTION_PROMPT,
        ],
    )
    return (getattr(resp, "text", None) or "").strip()


def _detect_ollama_vision_model() -> str:
    explicit = os.getenv("OLLAMA_VISION_MODEL", "").strip()
    if explicit:
        return explicit
    try:
        base = SETTINGS.ollama_url.rsplit("/api/", 1)[0]
        r = requests.get(f"{base}/api/tags", timeout=2.0)
        if not r.ok:
            return ""
        models = [str(m.get("name") or "") for m in (r.json().get("models") or [])]
        for cand in models:
            low = cand.lower()
            if any(tok in low for tok in ("vl", "vision", "llava", "minicpm-v", "moondream", "gemma3")):
                return cand
    except Exception:
        pass
    return ""


def _transcribe_via_ollama_vision(pdf_bytes: bytes, model: str, max_pages: int = MAX_VISION_PAGES) -> str:
    images = _extract_embedded_images_from_pdf(pdf_bytes, max_pages=max_pages)
    if not images:
        return ""
    page_texts: List[str] = []
    for idx, img_bytes in enumerate(images, start=1):
        b64 = base64.b64encode(img_bytes).decode("ascii")
        resp = requests.post(
            SETTINGS.ollama_url,
            json={
                "model": model,
                "prompt": f"{TRANSCRIPTION_PROMPT}\n(Page {idx} of {len(images)})",
                "images": [b64],
                "stream": False,
                "options": {"temperature": 0.0},
            },
            timeout=int(os.getenv("OLLAMA_TIMEOUT", "300")),
        )
        resp.raise_for_status()
        txt = (resp.json().get("response") or "").strip()
        if txt:
            page_texts.append(txt)
    return "\n\n".join(page_texts).strip()


def evaluate_ocr_transcript(text: str) -> Tuple[bool, str]:
    """Deterministic quality evaluator for OCR / vision transcripts."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) < MIN_TEXT_THRESHOLD:
        return False, f"too_short:{len(cleaned)}"
    alnum = sum(ch.isalnum() for ch in cleaned)
    if alnum / max(1, len(cleaned)) < 0.55:
        return False, "low_alnum_ratio"
    words = [w for w in cleaned.split() if len(w) >= 2]
    if len(words) < 20:
        return False, f"too_few_words:{len(words)}"
    return True, "ok"


def get_available_vision_backend() -> Dict[str, Any]:
    """Reports the primary available vision backend (prefers local Ollama, then Gemini Flash)."""
    ollama_v = _detect_ollama_vision_model()
    if ollama_v:
        return {"available": True, "backend": "ollama", "model": ollama_v}
    if get_gemini_api_key():
        try:
            import google.genai  # noqa: F401

            return {
                "available": True,
                "backend": "gemini_flash",
                "model": os.getenv("CIVICPULSE_VISION_MODEL", DEFAULT_GEMINI_VISION_MODEL),
            }
        except Exception:
            pass
    return {
        "available": False,
        "backend": "none",
        "model": "",
        "hint": "Run `ollama pull qwen2.5vl:3b` (local $0) and/or set GEMINI_API_KEY (Flash fallback).",
    }


def transcribe_scanned_pdf(
    pdf_bytes: bytes,
    *,
    max_pages: int = MAX_VISION_PAGES,
) -> Tuple[str, str]:
    """Escalation ladder: Local Ollama Vision -> Evaluate -> Gemini Flash (free tier)."""
    if not pdf_bytes:
        return "", "none"

    # Tier 1: Local Ollama Vision ($0) -> Deterministic Evaluator
    ollama_v = _detect_ollama_vision_model()
    if ollama_v:
        try:
            txt = _transcribe_via_ollama_vision(pdf_bytes, model=ollama_v, max_pages=max_pages)
            ok, _reason = evaluate_ocr_transcript(txt)
            if ok:
                return txt, f"ollama:{ollama_v}"
        except Exception as exc:
            print(f"[VISION][WARN] Local Ollama vision ({ollama_v}) failed: {exc}", flush=True)

    # Tier 2: Escalate to Gemini Flash free tier only if local failed or unavailable
    if get_gemini_api_key():
        try:
            txt = _transcribe_via_gemini(pdf_bytes)
            ok, _reason = evaluate_ocr_transcript(txt)
            if ok:
                return txt, "gemini_flash"
        except Exception as exc:
            print(f"[VISION][WARN] Gemini Flash PDF fallback failed: {exc}", flush=True)

    return "", "none"


def recover_empty_pdfs(
    db_path: Path | str = "core_civic.db",
    *,
    limit: int = 5,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Downloads dead-letter empty PDFs, runs vision OCR fallback, and requeues recovered docs."""
    from civicpulse.pipeline.worker import _http_get_with_403_fallback

    backend_info = get_available_vision_backend()
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")

    stats: Dict[str, Any] = {
        "backend": backend_info,
        "dry_run": bool(dry_run),
        "candidates": 0,
        "recovered": 0,
        "failed": 0,
        "details": [],
    }
    try:
        rows = conn.execute(
            """
            SELECT doc_id, jurisdiction_id, meeting_date, source_url, error_message
            FROM documents
            WHERE status = 'dead_letter'
              AND LOWER(COALESCE(doc_type, '')) = 'minutes'
              AND LENGTH(COALESCE(raw_text, '')) < ?
            ORDER BY COALESCE(meeting_date, '') DESC, doc_id DESC
            LIMIT ?
            """,
            (MIN_TEXT_THRESHOLD, max(1, int(limit))),
        ).fetchall()
        stats["candidates"] = len(rows)

        if dry_run or not backend_info["available"]:
            stats["details"] = [
                {"doc_id": r["doc_id"], "meeting_date": r["meeting_date"], "source_url": r["source_url"]}
                for r in rows
            ]
            return stats

        for r in rows:
            doc_id = r["doc_id"]
            url = str(r["source_url"] or "").strip()
            if not url:
                stats["failed"] += 1
                continue
            try:
                resp = _http_get_with_403_fallback(url, timeout=45)
                resp.raise_for_status()
                text, used = transcribe_scanned_pdf(resp.content)
                if len(text) >= MIN_TEXT_THRESHOLD:
                    with conn:
                        conn.execute(
                            "UPDATE documents SET raw_text = ?, status = 'pending', retry_count = 0, error_message = NULL WHERE doc_id = ?",
                            (text[:50_000], doc_id),
                        )
                    stats["recovered"] += 1
                    stats["details"].append({"doc_id": doc_id, "status": "recovered", "backend": used, "chars": len(text)})
                else:
                    stats["failed"] += 1
                    stats["details"].append({"doc_id": doc_id, "status": "no_text_extracted", "backend": used})
            except Exception as exc:
                stats["failed"] += 1
                stats["details"].append({"doc_id": doc_id, "status": "error", "error": str(exc)[:160]})
    finally:
        conn.close()

    return stats


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Recover scanned dead-letter PDFs via multimodal vision OCR.")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    res = recover_empty_pdfs(db_path=args.db, limit=args.limit, dry_run=args.dry_run)
    b = res["backend"]
    mode = "DRY-RUN" if res["dry_run"] else "RUN"
    print(
        f"[VISION-OCR:{mode}] backend={b['backend']} ({b.get('model') or 'none'}) | "
        f"candidates={res['candidates']} | recovered={res['recovered']} | failed={res['failed']}"
    )
    if not b["available"]:
        print(f"[VISION-OCR] {b.get('hint', '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

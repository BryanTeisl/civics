from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

from civicpulse.pipeline.pdf_vision import (
    get_available_vision_backend,
    recover_empty_pdfs,
    transcribe_scanned_pdf,
)


def test_transcribe_scanned_pdf_prefers_local_ollama_then_escalates_to_flash(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    good_local = "Sterling City Council Regular Meeting Minutes. Ordinance No. 14 passed 6-0 on roll call vote. " * 3
    good_flash = "Sterling City Council Minutes via Flash. Ordinance No. 15 passed 7-0 on roll call vote. " * 3

    # 1. Local Ollama succeeds and passes evaluator -> Flash is NEVER called
    with patch("civicpulse.pipeline.pdf_vision._detect_ollama_vision_model", return_value="qwen2.5vl:3b"), patch(
        "civicpulse.pipeline.pdf_vision._transcribe_via_ollama_vision", return_value=good_local
    ) as mock_ol, patch("civicpulse.pipeline.pdf_vision._transcribe_via_gemini", return_value=good_flash) as mock_gem:
        text, backend = transcribe_scanned_pdf(b"%PDF-1.4 scanned")
    mock_ol.assert_called_once()
    mock_gem.assert_not_called()
    assert backend == "ollama:qwen2.5vl:3b"
    assert "Ordinance No. 14" in text

    # 2. Local Ollama fails evaluator (too short/garbled) -> escalates to Gemini Flash
    with patch("civicpulse.pipeline.pdf_vision._detect_ollama_vision_model", return_value="qwen2.5vl:3b"), patch(
        "civicpulse.pipeline.pdf_vision._transcribe_via_ollama_vision", return_value="??? !!!"
    ) as mock_ol2, patch("civicpulse.pipeline.pdf_vision._transcribe_via_gemini", return_value=good_flash) as mock_gem2:
        text2, backend2 = transcribe_scanned_pdf(b"%PDF-1.4 scanned")
    mock_ol2.assert_called_once()
    mock_gem2.assert_called_once()
    assert backend2 == "gemini_flash"
    assert "Ordinance No. 15" in text2


def test_transcribe_scanned_pdf_falls_back_to_ollama_vision(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    long_transcript = "Sterling City Council Regular Meeting Minutes. Resolution No. 5 adopted 7-0. " * 3
    with patch("civicpulse.pipeline.pdf_vision._detect_ollama_vision_model", return_value="qwen2.5vl:3b"), patch(
        "civicpulse.pipeline.pdf_vision._transcribe_via_ollama_vision", return_value=long_transcript
    ) as mock_ol:
        text, backend = transcribe_scanned_pdf(b"%PDF-1.4 scanned")
    mock_ol.assert_called_once()
    assert backend == "ollama:qwen2.5vl:3b"
    assert "Resolution No. 5" in text


def test_transcribe_scanned_pdf_graceful_when_no_backend(monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with patch("civicpulse.pipeline.pdf_vision.get_gemini_api_key", return_value=""), patch(
        "civicpulse.pipeline.pdf_vision._detect_ollama_vision_model", return_value=""
    ):
        info = get_available_vision_backend()
        assert info["available"] is False
        text, backend = transcribe_scanned_pdf(b"%PDF-1.4 scanned")
    assert text == "" and backend == "none"


def test_recover_empty_pdfs_updates_sqlite_and_requeues(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "vision.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE documents (
            doc_id INTEGER PRIMARY KEY,
            jurisdiction_id TEXT,
            meeting_date TEXT,
            doc_type TEXT,
            source_url TEXT,
            raw_text TEXT,
            status TEXT,
            retry_count INTEGER,
            error_message TEXT
        );
        INSERT INTO documents VALUES
            (8493, 'ocd-division/country:us/state:co/place:sterling', '2026-11-10', 'minutes',
             'https://example.org/scan.pdf', '', 'dead_letter', 3, 'Insufficient text (<120 chars)');
        """
    )
    conn.commit()
    conn.close()

    fake_resp = MagicMock()
    fake_resp.content = b"%PDF-1.4 scanned"
    fake_resp.raise_for_status = MagicMock()
    recovered_text = "Sterling City Council Minutes Nov 10 2026. Ordinance No. 14 passed 6-0. " * 3

    with patch("civicpulse.pipeline.pdf_vision.get_available_vision_backend", return_value={"available": True, "backend": "gemini_flash", "model": "gemini-3.5-flash-lite"}), patch(
        "civicpulse.pipeline.worker._http_get_with_403_fallback", return_value=fake_resp
    ), patch("civicpulse.pipeline.pdf_vision.transcribe_scanned_pdf", return_value=(recovered_text, "gemini")):
        res = recover_empty_pdfs(db, limit=5, dry_run=False)

    assert res["candidates"] == 1
    assert res["recovered"] == 1
    assert res["failed"] == 0

    conn = sqlite3.connect(str(db))
    row = conn.execute("SELECT status, retry_count, error_message, LENGTH(raw_text) FROM documents WHERE doc_id=8493").fetchone()
    conn.close()
    assert row[0] == "pending"
    assert row[1] == 0
    assert row[2] is None
    assert row[3] >= 120

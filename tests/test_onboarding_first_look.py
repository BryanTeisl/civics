"""Unit tests for Onboarding First-Look diagnostics and operator handoff briefs."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from civicpulse.agents.scout import build_onboarding_first_look
from civicpulse.agents.swarm_handlers import make_scout_job_handler

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))


def test_first_look_ready_to_activate_writes_brief(tmp_path):
    fake_adapter = MagicMock()
    fake_adapter.is_structured = True
    fake_adapter.fetch_documents.return_value = [
        SimpleNamespace(doc_type="minutes", title="Regular Council Minutes"),
        SimpleNamespace(doc_type="agenda", title="Regular Council Agenda"),
    ]
    onboard_res = {
        "ocd_division_id": "ocd-division/country:us/state:co/place:craig",
        "name": "Craig City Council",
        "adapter_type": "civicclerk",
        "status": "active",
        "portal_url": "https://craigco.portal.civicclerk.com/",
        "roster_url": "",
    }
    with patch("civicpulse.agents.scout.get_adapter", return_value=fake_adapter):
        brief = build_onboarding_first_look(
            onboard_res,
            state="CO",
            level="city",
            proposals_dir=tmp_path,
            probe_documents=True,
        )

    assert brief["readiness"] == "ready_to_activate"
    assert brief["blockers"] == []
    assert brief["findings"]["minutes_count"] == 1
    assert brief["findings"]["agenda_count"] == 1
    out_file = tmp_path / "craig.json"
    assert out_file.exists()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["kind"] == "onboarding_first_look"
    assert saved["readiness"] == "ready_to_activate"


def test_first_look_flags_agendas_only_portal_for_operator_action(tmp_path):
    fake_adapter = MagicMock()
    fake_adapter.is_structured = True
    fake_adapter.fetch_documents.return_value = [
        SimpleNamespace(doc_type="agenda", title="City Council Agenda"),
        SimpleNamespace(doc_type="agenda", title="City Council Agenda Packet"),
    ]
    onboard_res = {
        "ocd_division_id": "ocd-division/country:us/state:co/place:arvada",
        "name": "Arvada City Council",
        "adapter_type": "civicclerk",
        "status": "active",
        "portal_url": "https://arvadaco.portal.civicclerk.com/",
        "roster_url": "",
    }
    with patch("civicpulse.agents.scout.get_adapter", return_value=fake_adapter):
        brief = build_onboarding_first_look(
            onboard_res,
            state="CO",
            level="city",
            proposals_dir=tmp_path,
            probe_documents=True,
        )

    assert brief["readiness"] == "needs_operator_action"
    assert "agendas_only_no_minutes" in brief["blockers"]
    assert any("0 separate Minutes" in a for a in brief["operator_actions"])
    assert any("--portal-url" in c for c in brief["suggested_commands"])


def test_scout_job_handler_emits_first_look_handoff_and_dashboard_parses_it(tmp_path, sample_db):
    import ops_dashboard

    def _fake_unclaimed(**kwargs):
        return {
            "ocd_division_id": "ocd-division/country:us/state:co/place:holden",
            "name": "Holden Town Council",
            "adapter_type": "unclaimed",
            "status": "unclaimed",
            "portal_url": "",
            "roster_url": "",
        }

    handler = make_scout_job_handler(
        db_path=sample_db,
        dry_run=False,
        onboard_fn=_fake_unclaimed,
        proposals_dir=tmp_path / "onboarding",
        probe_documents=False,
    )
    job = {
        "jurisdiction_id": "ocd-division/country:us/state:co/place:holden",
        "payload_json": json.dumps({"jurisdiction_name": "Holden Town Council", "state": "CO", "level": "city"}),
    }
    ok, out, mode = handler(job)

    assert ok is False
    assert mode == "deterministic"
    assert out["readiness"] == "needs_operator_action"
    assert "no_portal_found" in out["blockers"]
    assert out["operator_actions"]
    assert out["suggested_commands"]
    assert Path(out["brief_path"]).exists()

    scanned = ops_dashboard._scan_proposals(tmp_path)
    assert len(scanned) == 1
    assert scanned[0]["kind"] == "onboarding_first_look"
    assert scanned[0]["name"] == "Holden Town Council"
    assert scanned[0]["readiness"] == "needs_operator_action"
    assert scanned[0]["operator_actions"]

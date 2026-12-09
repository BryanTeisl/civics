from __future__ import annotations

import sqlite3
from pathlib import Path

from civicpulse.agents.swarm_handlers import (
    build_ocd_division_id,
    make_parity_gate_handler,
    make_scout_job_handler,
)
from civicpulse.cli import main


def test_build_ocd_division_id_and_cli_dry_runs(tmp_path: Path):
    assert build_ocd_division_id("Loveland City Council", "CO", "city") == "ocd-division/country:us/state:co/place:loveland"
    assert build_ocd_division_id("Larimer County Board of Commissioners", "CO", "county") == "ocd-division/country:us/state:co/county:larimer"

    db = tmp_path / "cli_swarm.db"
    assert main(["--db", str(db), "swarm", "--onboard", "Loveland City Council", "--dry-run"]) == 0
    assert main(["--db", str(db), "swarm", "--parity", "--dry-run", "--limit", "5"]) == 0


def test_scout_and_parity_gate_handlers_promote_only_on_pass(tmp_path: Path):
    db = tmp_path / "gate.db"
    jid = "ocd-division/country:us/state:co/place:loveland"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT, status TEXT)")
    conn.execute("INSERT INTO jurisdictions VALUES (?, 'Loveland City Council', 'unclaimed')", (jid,))
    conn.commit()
    conn.close()

    scout = make_scout_job_handler(
        db_path=db,
        onboard_fn=lambda **kw: {
            "ocd_division_id": jid,
            "portal_url": "https://www.lovgov.org/AgendaCenter",
            "adapter_type": "civicplus",
        },
    )
    ok, res, _ = scout({"jurisdiction_id": jid, "payload_json": '{"jurisdiction_name":"Loveland City Council"}'})
    assert ok is True
    assert res["detected_adapter"] == "civicplus"

    # Failing critical gate keeps status unclaimed
    bad_gate = make_parity_gate_handler(
        db_path=db,
        checklist_fn=lambda **kw: {
            "dual_layer": {
                jid: {"internal_gate": {"components": {"elected_roster": {"status": "fail", "severity": "critical", "detail": "synthetic"}}}}
            }
        },
    )
    ok_bad, _, _ = bad_gate({"jurisdiction_id": jid})
    assert ok_bad is False

    # Passing gate promotes to active
    good_gate = make_parity_gate_handler(
        db_path=db,
        checklist_fn=lambda **kw: {
            "dual_layer": {
                jid: {"internal_gate": {"components": {"elected_roster": {"status": "pass", "severity": "ok"}}}}
            }
        },
    )
    ok_good, res_good, _ = good_gate({"jurisdiction_id": jid})
    assert ok_good is True
    assert res_good["activated"] is True

    conn = sqlite3.connect(str(db))
    status = conn.execute("SELECT status FROM jurisdictions WHERE ocd_division_id=?", (jid,)).fetchone()[0]
    conn.close()
    assert status == "active"

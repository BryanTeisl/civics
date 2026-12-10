from __future__ import annotations

import json
from pathlib import Path

from civicpulse.agents.adapter_agent import run_adapter_agent
from civicpulse.agents.job_queue import enqueue_job
from civicpulse.agents.local_runner import RunnerConfig
from civicpulse.agents.spatial_agent import esri_rings_to_geojson_geom, run_spatial_agent
from civicpulse.cli import main as cli_main


def test_spatial_agent_selects_layer_converts_esri_rings_and_writes_shard(tmp_path: Path):
    candidates = [
        {
            "title": "Greeley City Council Wards",
            "url": "https://gis.greeleygov.com/arcgis/rest/services/Wards/MapServer/0",
            "owner": "greeley_gis",
            "fields": ["OBJECTID", "WARD", "COUNCILMEMBER"],
        }
    ]
    esri_feats = [
        {
            "type": "Feature",
            "properties": {"WARD": "1"},
            "geometry": {"rings": [[[-104.75, 40.40], [-104.70, 40.40], [-104.70, 40.44], [-104.75, 40.40]]]},
        },
        {
            "type": "Feature",
            "properties": {"WARD": "2"},
            "geometry": {"rings": [[[-104.70, 40.40], [-104.65, 40.40], [-104.65, 40.44], [-104.70, 40.40]]]},
        },
        {
            # Out-of-state polygon (Pennsylvania) must be rejected by Colorado bbox
            "type": "Feature",
            "properties": {"WARD": "99"},
            "geometry": {"rings": [[[-80.1, 42.1], [-80.0, 42.1], [-80.0, 42.2], [-80.1, 42.1]]]},
        },
    ]

    def fake_llm(prompt: str, cfg: RunnerConfig) -> str:
        return json.dumps({
            "selected_url": candidates[0]["url"],
            "district_field": "WARD",
            "label_prefix": "Ward",
            "source_url": candidates[0]["url"],
            "rationale": "Official Greeley Wards layer.",
        })

    res = run_spatial_agent(
        jurisdiction_id="ocd-division/country:us/state:co/place:greeley",
        jurisdiction_name="Greeley City Council",
        sqlite_districts=["Ward 1", "Ward 2"],
        public_dir=tmp_path,
        dry_run=False,
        config=RunnerConfig.from_env("laptop"),
        llm_fn=fake_llm,
        search_fn=lambda city: candidates,
        layer_fetch_fn=lambda url: esri_feats,
    )
    assert res.status == "ok"
    assert res.feature_count == 2
    assert res.district_labels == ["Ward 1", "Ward 2"]
    assert Path(res.output_path).exists()
    assert esri_rings_to_geojson_geom({"rings": []}) is None


def test_adapter_agent_deterministic_vendor_detection_and_proposal_file(tmp_path: Path):
    html = """
    <html><body>
      <a href="https://cityofaurora.primegov.com/public/portal">Council Agendas & Minutes</a>
    </body></html>
    """
    llm_called = False

    def should_not_call(prompt, cfg):
        nonlocal llm_called
        llm_called = True
        return "{}"

    res = run_adapter_agent(
        jurisdiction_id="ocd-division/country:us/state:co/place:aurora",
        jurisdiction_name="Aurora City Council",
        landing_url="https://www.auroragov.org/meetings",
        proposals_dir=tmp_path / "proposals",
        dry_run=False,
        llm_fn=should_not_call,
        html_fetch_fn=lambda u: html,
    )
    assert res.status == "ok"
    assert res.detected_adapter == "primegov"
    assert res.detection_method == "deterministic"
    assert llm_called is False
    saved = json.loads(Path(res.proposal_path).read_text(encoding="utf-8"))
    assert saved["requires_human_approval"] is True
    assert saved["proposed_portal_url"] == "https://cityofaurora.primegov.com/public/portal"


def test_adapter_agent_falls_back_to_local_llm_for_custom_portal(tmp_path: Path):
    html = '<html><body><a href="/council/meetings-archive">View Council Meetings</a></body></html>'

    def fake_llm(prompt: str, cfg: RunnerConfig) -> str:
        return json.dumps({
            "adapter_type": "gov_web",
            "portal_url": "https://example.gov/council/meetings-archive",
            "source_url": "https://example.gov/meetings",
            "evidence_quote": "View Council Meetings",
            "confidence": "medium",
        })

    res = run_adapter_agent(
        jurisdiction_id="ocd-division/country:us/state:co/place:custom_town",
        jurisdiction_name="Custom Town Council",
        landing_url="https://example.gov/meetings",
        proposals_dir=tmp_path / "proposals",
        dry_run=True,
        config=RunnerConfig.from_env("laptop"),
        llm_fn=fake_llm,
        html_fetch_fn=lambda u: html,
    )
    assert res.status == "dry_run"
    assert res.detected_adapter == "gov_web"
    assert res.detection_method == "local_llm"


def test_unified_cli_agent_dry_run_previews_gap_queue(tmp_path: Path, capsys):
    db_path = tmp_path / "cli_agent.db"
    enqueue_job(
        db_path,
        job_type="agent_spatial",
        jurisdiction_id="ocd-division/country:us/state:co/place:greeley",
        target_ref="gap:spatial_boundaries",
        priority_score=47.0,
    )
    enqueue_job(
        db_path,
        job_type="agent_adapter",
        jurisdiction_id="ocd-division/country:us/state:co/place:aurora",
        target_ref="gap:meeting_feed",
        priority_score=55.0,
    )

    rc = cli_main([
        "--db", str(db_path),
        "agent", "--component", "all", "--only-gaps", "--dry-run", "--limit", "10",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[AGENT][DRY-RUN] 2 queued job(s) matched" in out
    assert "agent_adapter" in out
    assert "agent_spatial" in out


def test_spatial_agent_falls_back_to_municipal_boundary_from_state_shard(tmp_path: Path):
    shard_dir = tmp_path / "geo" / "states"
    shard_dir.mkdir(parents=True, exist_ok=True)
    (shard_dir / "co.geojson").write_text(
        json.dumps({
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "ocd_division_id": "ocd-division/country:us/state:co/place:sterling",
                        "name": "Sterling",
                        "level": "municipal",
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[-103.24, 40.60], [-103.18, 40.60], [-103.18, 40.65], [-103.24, 40.60]]],
                    },
                }
            ],
        }),
        encoding="utf-8",
    )

    res = run_spatial_agent(
        jurisdiction_id="ocd-division/country:us/state:co/place:sterling",
        jurisdiction_name="Sterling City Council",
        sqlite_districts=["Ward 1", "Ward 2", "Ward 3"],
        public_dir=tmp_path,
        dry_run=False,
        search_fn=lambda city: [],
    )
    assert res.status == "ok"
    assert res.fallback_mode == "municipal_boundary"
    assert res.needs_ward_map is True
    assert res.feature_count == 1
    out_doc = json.loads(Path(res.output_path).read_text(encoding="utf-8"))
    assert out_doc["fallback"] == "municipal_boundary"
    assert out_doc["needs_ward_map"] is True
    assert out_doc["features"][0]["properties"]["needs_ward_map"] is True

from civicpulse.pipeline.worker import _parse_ollama_events_json


def test_salvages_complete_events_from_truncated_json():
    truncated = (
        '{"events": ['
        '{"title": "Ordinance 2026-10", "event_type": "ordinance", "outcome": "Passed", "yes_count": 7, "no_count": 0},'
        '{"title": "Resolution 2026-11", "event_type": "resolution", "outcome": "Passed", "yes_count": 6, "no_count": 1},'
        '{"title": "Truncated Item", "plain_summary": "cut off mid-string'
    )
    events = _parse_ollama_events_json(truncated)
    assert len(events) == 2
    assert events[0]["title"] == "Ordinance 2026-10"
    assert events[1]["title"] == "Resolution 2026-11"

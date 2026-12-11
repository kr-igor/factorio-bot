"""The belt_contaminated alert and walk_to's goal_uncharted reach the player-facing text, and
area_status passes the mod's `contaminated` list through the shaping."""
from autopilot import launcher, shaping


def test_system_prompt_documents_the_alert_and_the_refusal():
    text = launcher.system_prompt_template()
    assert text.count("belt_contaminated") >= 2          # the alerts list and the explanation
    assert "`contaminated`" in text and "goal_uncharted" in text


def test_area_status_keeps_the_contaminated_lines():
    line = {"item": "coal", "line_at": {"x": 2.5, "y": 10.5}, "enters_at": {"x": 2.5, "y": 11.5},
            "via": "transport-belt side-load from the south", "consumers_on_line": ["iron-plate"],
            "belts": 3}
    r = shaping.brief_area_status({"area": {}, "problems": [], "runs": [], "contaminated": [line]})
    assert r["contaminated"] == [line]

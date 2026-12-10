"""Shorter results: change-only observations (since / snapshot) and brief reports."""
from autopilot import shaping
from autopilot.shaping import SnapshotStore, brief_area_status, brief_build_report, diff, group_scan


def test_snapshot_flow_unchanged_changed_and_stale():
    st = SnapshotStore()
    args = {"x1": 0, "y1": 0, "x2": 9, "y2": 9}
    full = {"status": "ok", "tick": 1, "machines": {"drill": {"working": 3, "no_fuel": 1}},
            "problems": [{"unit_number": 5, "name": "drill", "status": "no_fuel"}],
            "belts": {f"run{i}": {"state": "moving", "belts": i} for i in range(30)}}
    r1 = st.apply("area_status", args, dict(full))
    assert r1["snapshot"] == "s1" and "full" not in r1 and r1["machines"] == full["machines"]
    r2 = st.apply("area_status", {**args, "since": "s1"}, {**full, "tick": 2})
    assert r2 == {"status": "ok", "snapshot": "s2", "since": "s1", "tick": 2, "unchanged": True}
    changed = {**full, "tick": 3, "machines": {"drill": {"working": 4}}, "problems": []}
    r3 = st.apply("area_status", {**args, "since": "s2"}, changed)
    assert r3["changes"]["changed"]["machines"]["changed"]["drill"] == {
        "changed": {"working": {"was": 3, "now": 4}}, "removed": ["no_fuel"]}
    assert r3["changes"]["changed"]["problems"]["removed"] == ["unit 5"]
    # a stale id and another call's id give the full result
    r4 = st.apply("area_status", {**args, "since": "s1"}, changed)
    assert r4["full"] is True and r4["machines"] == {"drill": {"working": 4}}
    r5 = st.apply("area_status", {**args, "x2": 10, "since": r4["snapshot"]}, changed)
    assert r5["full"] is True


def test_errors_are_not_snapshotted_and_store_is_bounded():
    st = SnapshotStore()
    err = {"status": "error", "reason": "bad_args"}
    assert st.apply("scan", {}, dict(err)) == err
    for i in range(shaping.MAX_SNAPSHOT_KEYS + 5):
        st.apply("scan", {"radius": i + 1}, {"status": "ok", "tick": i})
    assert len(st._last) == shaping.MAX_SNAPSHOT_KEYS


def test_diff_lists_by_identity_and_by_content():
    a = [{"unit_number": 1, "hp": 5}, {"unit_number": 2, "hp": 5}]
    b = [{"unit_number": 2, "hp": 4}, {"unit_number": 3, "hp": 5}]
    d = diff(a, b)
    assert d["added"] == [{"unit_number": 3, "hp": 5}] and d["removed"] == ["unit 1"]
    assert d["changed"][0]["id"] == "unit 2"
    assert diff(["a", "b"], ["b", "c"]) == {"added": ["c"], "removed": ["a"], "unchanged": 1}
    assert diff({"tick": 1, "a": 1}, {"tick": 2, "a": 1}) is None


def test_brief_area_status_groups_and_caps_problems():
    probs = [{"unit_number": i, "name": "furnace", "position": {"x": i, "y": 2},
              "status": "full_output", "recipe": "iron-plate", "full": {"iron-plate": 100 + i}}
             for i in range(25)]
    r = brief_area_status({"area": {}, "problems": probs, "problems_total": 25, "truncated": False})
    assert "area" not in r and "truncated" not in r
    assert len(r["problems"]) == 1 and r["problems_total"] == 25 and r["problems_listed"] == 12
    assert r["problems"][0]["at"][:2] == [[0, 0, 2], [1, 1, 2]] and len(r["problems"][0]["at"]) == 12


def test_brief_build_report_counts_and_failures():
    rep = {"built": [{"name": "transport-belt", "unit_number": 1}] * 50 +
                    [{"name": "burner-mining-drill", "unit_number": 2}],
           "remaining": [{"name": "inserter"}] * 3, "order": [1], "walks": [1],
           "lines": [{"segments": []}], "failed": [{"index": i} for i in range(14)]}
    rep = brief_build_report(rep)
    assert rep["built_count"] == 51 and rep["built_by_name"]["transport-belt"] == 50
    assert [b["unit_number"] for b in rep["built"]] == [2]
    assert rep["remaining_by_name"] == {"inserter": 3}
    assert len(rep["failed"]) == 10 and rep["failed_total"] == 14
    assert not {"order", "walks", "lines", "remaining"} & set(rep)


def test_group_scan_by_name():
    ents = [{"unit_number": i, "name": "inserter", "type": "inserter", "position": {"x": i, "y": 0},
             "distance": i} for i in range(9)]
    r = group_scan({"entities": ents})
    assert r["entities"]["inserter"]["count"] == 9
    assert len(r["entities"]["inserter"]["nearest"]) == 5
    assert group_scan({"entities": []})["entities"] == []


async def test_since_through_the_server(tools, fake_game):
    a = {"x1": 0, "y1": 0, "x2": 9, "y2": 9}
    r1 = await tools.call("area_status", a)
    assert r1["status"] == "ok" and r1["snapshot"]
    r2 = await tools.call("area_status", {**a, "since": r1["snapshot"]})
    assert r2["unchanged"] is True and len(str(r2)) < 150
    r3 = await tools.call("area_status", {**a, "since": "nope"})
    assert r3["full"] is True


def test_area_status_names_the_items_starved_machines_lack():
    from autopilot.shaping import brief_area_status
    r = brief_area_status({"problems": [
        {"name": "assembling-machine-2", "status": "item_ingredient_shortage",
         "recipe": "iron-gear-wheel", "lacks": {"iron-plate": 3}, "unit_number": 1},
        {"name": "assembling-machine-2", "status": "item_ingredient_shortage",
         "recipe": "automation-science-pack", "lacks": {"iron-gear-wheel": 2, "copper-plate": 1},
         "unit_number": 2},
        {"name": "assembling-machine-1", "status": "item_ingredient_shortage",
         "recipe": "iron-gear-wheel", "lacks": {"iron-plate": 3}, "unit_number": 3},
        {"name": "assembling-machine-1", "status": "full_output", "recipe": "copper-cable",
         "lacks": {"copper-plate": 2}, "unit_number": 4}]})
    assert r["short"] == {"machines_lacking": {"iron-plate": 2, "copper-plate": 1,
                                               "iron-gear-wheel": 1},
                          "from_outside": ["iron-plate", "copper-plate"]}
    assert "short" not in brief_area_status({"problems": [
        {"name": "lab", "status": "full_output", "recipe": None, "unit_number": 9}]})

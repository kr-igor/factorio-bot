"""ap_spm (scripts/spm.lua): full sets consumed by labs per minute, and the window's SPM text."""
import pytest

RED, GREEN = "automation-science-pack", "logistic-science-pack"


def two_pack_research(rt):
    for n in ("electronics", "steam-power", "automation-science-pack"):
        rt.world.technologies[n].researched = True
    assert rt.act("r1", "set_research", {"technology": "logistics"}).get("ok") is not False
    rt.lua.execute(f"""world.technologies['logistics'].research_unit_ingredients = {{
      {{type = 'item', name = '{RED}', amount = 1}}, {{type = 'item', name = '{GREEN}', amount = 1}} }}""")


def flows(rt, **per):
    for name, (made, used) in per.items():
        rt.lua.execute(f"world.flows['{name}'] = {{input = {made}, output = {used}}}")


def test_full_set_is_the_lowest_consumption_and_names_the_limiting_pack(rt):
    two_pack_research(rt)
    flows(rt, **{RED: (30, 24), GREEN: (12, 9)})
    r = rt.invoke("ap_spm", {"seconds": 60})
    assert r["ok"] and r["full_set"] == 9 and r["limited_by"] == GREEN and r["research"] == "logistics"
    assert r["packs"][RED] == {"made_per_min": 30, "consumed_per_min": 24}
    assert r["window_s"] == 60


def test_a_pack_made_but_not_consumed_does_not_count(rt):
    two_pack_research(rt)
    flows(rt, **{RED: (100, 40), GREEN: (80, 0)})  # green piles up in a chest, no lab uses it
    r = rt.invoke("ap_spm")
    assert r["full_set"] == 0 and r["limited_by"] == GREEN
    assert r["window_s"] == 600 and r["packs"][GREEN]["made_per_min"] == 8  # 10 min window


def test_a_pack_the_research_does_not_need_is_ignored(rt):
    two_pack_research(rt)
    flows(rt, **{RED: (5, 5), GREEN: (5, 5), "chemical-science-pack": (50, 50)})
    r = rt.invoke("ap_spm", {"seconds": 60})
    assert r["full_set"] == 5 and "chemical-science-pack" not in r["packs"]


def test_no_research_is_zero_with_a_reason(rt):
    r = rt.invoke("ap_spm")
    assert r["ok"] and r["full_set"] == 0 and "no research" in r["reason"]
    assert "limited_by" not in r


def test_labs_are_counted(rt):
    two_pack_research(rt)
    rt.add_entity(name="lab", type="lab", x=3.5, y=3.5, status=1)
    rt.add_entity(name="lab", type="lab", x=6.5, y=3.5, status=25)
    r = rt.invoke("ap_spm")
    assert r["labs"] == {"count": 2, "working": 1, "missing_packs": 1}


@pytest.mark.parametrize("sec", [59, 601, "x"])
def test_bad_seconds(rt, sec):
    assert rt.invoke("ap_spm", {"seconds": sec})["error"] == "bad_args"


def test_window_caption_on_the_model_line(rt):
    two_pack_research(rt)
    flows(rt, **{RED: (30, 24), GREEN: (12, 9)})
    rt.game.tick += 600  # past the 5 s cache of any earlier refresh
    rt.invoke("ap_model", {"model": "gpt-6.2-sol", "player": "codex"})
    cap = rt.m.player(1).gui.screen.autopilot_window.autopilot_body.autopilot_model.caption
    assert cap == "Model: gpt-6.2-sol (Codex) · SPM 9.0 (limited by green science)"
    assert "Claude" not in cap


def test_lab_productivity_gives_research_per_min(rt):
    two_pack_research(rt)
    flows(rt, **{RED: (10, 10), GREEN: (10, 10)})
    rt.add_entity(name="lab", type="lab", x=3.5, y=3.5, status=1, productivity_bonus=0.2)
    rt.add_entity(name="lab", type="lab", x=6.5, y=3.5, status=1, productivity_bonus=0.4)
    rt.add_entity(name="lab", type="lab", x=9.5, y=3.5, status=25, productivity_bonus=1.0)  # idle
    r = rt.invoke("ap_spm", {"seconds": 60})
    assert r["full_set"] == 10 and r["labs"]["productivity_pct"] == 30
    assert r["research_per_min"] == 13


def test_no_lab_productivity_adds_nothing(rt):
    two_pack_research(rt)
    flows(rt, **{RED: (10, 10), GREEN: (10, 10)})
    rt.add_entity(name="lab", type="lab", x=3.5, y=3.5, status=1)
    r = rt.invoke("ap_spm", {"seconds": 60})
    assert "research_per_min" not in r and "productivity_pct" not in r["labs"]

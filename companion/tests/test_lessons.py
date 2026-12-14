import subprocess

import pytest

from autopilot import launcher, lessons
from autopilot.config import Settings

EV = {"tool": "walk_to", "tick": 1200, "result_quote": "on_belt: true, moved 3 tiles"}


async def call(tools, text="Standing on a belt moves the character", ev=EV):
    return await tools.call("lesson", {"text": text, "evidence": ev})


async def test_append_and_timeline(tools, run, settings):
    r = await call(tools)
    assert r["status"] == "ok"
    es = lessons.entries(run.adjustments_path)
    assert len(es) == 1 and es[0]["source"] == "claude" and es[0]["kind"] == "lesson"
    assert es[0]["evidence"] == {"tool": "walk_to", "result_quote": EV["result_quote"], "tick": 1200}
    assert not settings.lessons_file.exists()  # the repo file is never written
    tl = [e for e in run.timeline_entries() if e["kind"] == "lesson"]
    assert tl[0]["text"] == es[0]["text"]


async def test_refusals(tools, run):
    assert (await call(tools))["status"] == "ok"
    dup = await call(tools, text="  standing ON a belt  moves the\ncharacter ")
    assert dup["status"] == "error" and dup["reason"] == "duplicate_lesson"
    assert (await call(tools, text="   "))["status"] == "error"
    assert (await call(tools, text="x" * 161))["status"] == "error"
    assert (await call(tools, text="b", ev={**EV, "result_quote": "q" * 301}))["status"] == "error"
    assert (await call(tools, text="c", ev={"tool": "x"}))["status"] == "error"
    assert len(lessons.entries(run.adjustments_path)) == 1


def test_limits(tmp_path):
    p = tmp_path / "L.md"
    for i in range(lessons.MAX_LESSONS):
        lessons.append(p, f"f{i}", {"tool": "t", "result_quote": "q"})
    with pytest.raises(lessons.LessonError) as e:
        lessons.append(p, "one more", EV)
    assert e.value.code == "lessons_full"
    q = tmp_path / "B.jsonl"
    q.write_text("x" * (lessons.MAX_BYTES - 10) + "\n")
    with pytest.raises(lessons.LessonError):
        lessons.append(q, "tiny", EV)


def test_repo_file_from_a_worktree(tmp_path):
    main = tmp_path / "main"
    main.mkdir()

    def git(*a, cwd=main):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)

    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
    wt = tmp_path / "wt"
    git("worktree", "add", "-q", "--detach", str(wt))
    expect = (main / "lessons" / "LESSONS.md").resolve()
    assert lessons.repo_file(wt).resolve() == expect
    assert lessons.repo_file(main).resolve() == expect


def test_env_setting(tmp_path):
    s = Settings.from_env({"FACTORIO_RCON_PASSWORD": "x",
                           "AUTOPILOT_LESSONS_FILE": str(tmp_path / "a.md")})
    assert s.lessons_file == tmp_path / "a.md"


def _argv_prompt(settings, adj=None, resume=False):
    extra = lessons.prompt_section(settings.lessons_file, adj)
    argv = launcher.claude_argv(settings, "m.json", "s.md", "make plates",
                                "sess" if resume else None, None, extra)
    return argv[argv.index("-p") + 1]


def test_prompts_carry_rules_and_adjustments_trimmed(tmp_path):
    s = Settings(runs_dir=tmp_path / "r", claude_config_dir=tmp_path / "c",
                 lessons_file=tmp_path / "L.md")
    adj = tmp_path / "adjustments.jsonl"
    assert "Rules and lessons" not in _argv_prompt(s, adj)
    s.lessons_file.write_text("# h\n\n" + "".join(
        f"- rule number {i:03d} " + "y" * 150 + "\n" for i in range(120)))
    lessons.append(adj, "belts carry the character", EV)
    for resume in (False, True):
        p = _argv_prompt(s, adj, resume)
        assert "Rules and lessons for every game" in p
        assert "rule number 119" in p and "rule number 000" not in p
        assert "\n\nLessons (" in p and "\n- belts carry" in p and "evidence" not in p
        assert len(p.split("Rules and lessons for every game")[1].split(
            "\n\nLessons (")[0].encode()) < lessons.PROMPT_MAX_BYTES + 200
    assert ("You were interrupted" in _argv_prompt(s, adj, True))


def test_shorten_keeps_the_first_sentence_or_whole_words():
    assert lessons.shorten("short.") == "short."
    long = "Inserters face their pickup side. " + "Check drop_position after placing it " * 6
    assert lessons.shorten(long) == "Inserters face their pickup side."
    cut = lessons.shorten("word " * 60)
    assert len(cut) <= lessons.TEXT_MAX and cut.endswith("word")


def test_topics_and_session_filter(tmp_path):
    p = tmp_path / "adjustments.jsonl"
    ev = {"tool": "t", "result_quote": "q"}
    lessons.append(p, "A splitter keeps both lanes.", ev)
    lessons.append(p, "Gun turrets need ammo from a belt.", ev)
    lessons.append(p, "Check the result before going on.", ev)
    assert lessons.topics_of("A splitter keeps both lanes.") == {"belts"}
    assert lessons.topics_of("Check the result before going on.") == frozenset()
    defence = lessons.prompt_section(None, p, "defence")
    assert "turrets" in defence and "Check the result" in defence and "splitter" not in defence
    assert "1 more lessons on other topics" in defence
    full = lessons.prompt_section(None, p)
    assert "splitter" in full and "turrets" in full and "more lessons" not in full
    lessons.append_player(p, "lesson", "the turret wall is north", 3)
    assert "turret wall" in lessons.prompt_section(None, p, "executor")  # the player's: always


def test_for_tool_names_the_tool_then_its_topic_once(tmp_path):
    p = tmp_path / "adjustments.jsonl"
    ev = {"tool": "t", "result_quote": "q"}
    lessons.append(p, "build_plan refuses lines over 200 belts.", ev)
    lessons.append(p, "A splitter keeps both lanes.", ev)
    lessons.append(p, "rebuild_plan_x is something else.", ev)
    shown: set = set()
    assert lessons.for_tool(p, "build_plan", shown) == ["build_plan refuses lines over 200 belts."]
    assert lessons.for_tool(p, "build_plan", shown) == []
    assert lessons.for_tool(p, "belt_line", shown) == ["A splitter keeps both lanes."]


def test_lessons_are_global_and_places_wait_for_their_planet(tmp_path):
    ev = {"tool": "t", "result_quote": "q"}
    one = tmp_path / "runs" / "lineages" / "a" / "adjustments.jsonl"
    two = tmp_path / "runs" / "lineages" / "b" / "adjustments.jsonl"
    lessons.append(one, "A splitter keeps both lanes.", ev)
    lessons.append(one, "Foundries on Vulcanus take molten iron.", ev)
    lessons.append_player(one, "lesson", "the lake is south", 2)
    shared = lessons.global_path(one)
    assert shared == tmp_path / "runs" / "lineages" / lessons.GLOBAL_FILE
    assert [e["text"] for e in lessons.entries(shared)] == [
        "A splitter keeps both lanes.", "Foundries on Vulcanus take molten iron."]
    p = lessons.prompt_section(None, two, places=frozenset())
    assert "splitter" in p and "Vulcanus" not in p and "lake" not in p
    assert "1 lessons for planets or platforms not in play" in p
    assert "Vulcanus" in lessons.prompt_section(None, two, places=frozenset({"vulcanus"}))
    lessons.append(two, "A splitter keeps both lanes.", ev)  # the game's copy: shown once
    assert lessons.prompt_section(None, two).count("splitter") == 1
    assert lessons.global_path(tmp_path / "adjustments.jsonl") is None
    assert lessons.places_of("send the space platform to Vulcanus") == {"space", "vulcanus"}


def test_map_lessons_stay_with_their_game_and_rewordings_are_duplicates(tmp_path):
    ev = {"tool": "t", "result_quote": "q"}
    one = tmp_path / "runs" / "lineages" / "a" / "adjustments.jsonl"
    lessons.append(one, "walk_to gets stuck at (65,54.8); go via (70,62).", ev)
    lessons.append(one, "Plates only enter the x=35.5 belt below y≈25.", ev)
    lessons.append(one, "A yellow belt carries 15 items/s, 7.5 per lane.", ev)
    shared = [e["text"] for e in lessons.entries(lessons.global_path(one))]
    assert shared == ["A yellow belt carries 15 items/s, 7.5 per lane."]
    with pytest.raises(lessons.LessonError) as x:
        lessons.append(one, "A yellow belt carries 15 items/s: 7.5 per lane.", ev)
    assert x.value.code == "duplicate_lesson"
    assert not lessons._same("A splitter keeps both lanes.", "A yellow belt carries 15 items/s.")


def test_similar_lessons_are_grouped_and_a_merge_replaces_them(tmp_path):
    ev = {"tool": "t", "result_quote": "q"}
    one = tmp_path / "runs" / "lineages" / "a" / "adjustments.jsonl"
    a = "A power_low alert with max generation 0 on a small network is an isolated pole island."
    b = "Run `power` first when generation is 0: such a network is usually a pole island."
    lessons.append(one, a, ev)
    lessons.append(one, b, ev)
    lessons.append(one, "A splitter keeps both lanes.", ev)
    lessons.append_player(one, "lesson", "an isolated pole island is north", 1)
    groups = lessons.similar_groups(one)
    assert [[x["text"] for x in g] for g in groups] == [[a, b]]
    ids = [x["id"] for x in groups[0]]
    joined = "An alert with max generation 0 is an isolated pole island: run power first."
    e = lessons.append(one, joined, ev, replaces=ids + ["zzzzzz"])
    assert e["replaced"] == ids and e["not_found"] == ["zzzzzz"]
    texts = [x["text"] for x in lessons.entries(one)]
    assert a not in texts and b not in texts and joined in texts
    assert "an isolated pole island is north" in texts         # the player's: never replaced
    shared = [x["text"] for x in lessons.entries(lessons.global_path(one))]
    assert a not in shared and joined in shared
    assert lessons.similar_groups(one) == []

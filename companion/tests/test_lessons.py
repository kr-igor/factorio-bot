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
        assert "This game's lessons" in p and "\n- belts carry" in p and "evidence" not in p
        assert len(p.split("Rules and lessons for every game")[1].split(
            "This game's lessons")[0].encode()) < lessons.PROMPT_MAX_BYTES + 200
    assert ("You were interrupted" in _argv_prompt(s, adj, True))


def test_shorten_keeps_the_first_sentence_or_whole_words():
    assert lessons.shorten("short.") == "short."
    long = "Inserters face their pickup side. " + "Check drop_position after placing it " * 6
    assert lessons.shorten(long) == "Inserters face their pickup side."
    cut = lessons.shorten("word " * 60)
    assert len(cut) <= lessons.TEXT_MAX and cut.endswith("word")

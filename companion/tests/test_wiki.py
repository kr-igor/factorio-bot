"""wiki_search and wiki: the official Factorio wiki through its MediaWiki API (wiki.py).

The HTTP layer is replaced everywhere: these tests never touch the network. The one live test runs
only with AUTOPILOT_WIKI_LIVE=1."""
import json
import os
import time
from pathlib import Path

import pytest

from autopilot import wiki
from autopilot.tools import build_server

PIPE = json.loads((Path(__file__).parent / "data" / "wiki_pipe.json").read_text())

ENEMIES = """{{Languages}}
Intro about enemies. See [[Pollution|the pollution page]] and [http://example.com a link].<ref>x</ref>
<!-- hidden -->
==Creatures==
===Biters===
Biters are '''the''' early enemy.

{| class="wikitable"
! Name !! Info !! Stats
|-
| Small biter
| Weakest of biters.
|
* Health: 15
* Speed: 43.2km/h
|-
| style="color:red" | Medium biter
| Stronger.
| {{icon|Iron plate|2}}
|}
===Spitters===
Spitters spit acid.
==Evolution==
{{history|2.0.0|* Changed it.}}
[[Category:Game mechanics]]
"""


class FakeHttp:
    def __init__(self, pages=None, search=None, fail=None):
        self.calls = []
        self.pages = pages or {}
        self.search = search
        self.fail = fail

    def __call__(self, params):
        self.calls.append(dict(params))
        if self.fail:
            raise wiki.WikiError("wiki_unreachable", self.fail)
        if params["action"] == "parse":
            text = self.pages.get(params["page"])
            if text is None:
                return json.dumps({"error": {"code": "missingtitle", "info": "x"}}).encode()
            return json.dumps({"parse": {"title": params["page"],
                                         "wikitext": {"*": text}}}).encode()
        if params["action"] == "opensearch":
            return json.dumps([params["search"], ["Pollution"], [""], [""]]).encode()
        return json.dumps(self.search or {"query": {"search": []}}).encode()


@pytest.fixture
def http(monkeypatch):
    h = FakeHttp({"Enemies": ENEMIES, "Pipe": PIPE["parse"]["wikitext"]["*"]})
    monkeypatch.setattr(wiki, "http_get", h)
    return h


@pytest.fixture
def caller(tools):
    """Builds the in-process tool caller (the conftest's ToolCaller) for a server."""
    return type(tools)


@pytest.fixture
def wtools(game, run, settings, live_run, tmp_path, caller):
    settings.wiki_cache_dir = tmp_path / "wcache"
    settings.poll_interval_s = 0.02
    return caller(build_server(game, run, settings))


def _wiki_entries(run):
    return [e for e in run.timeline_entries() if e["kind"] == "wiki"]


# ------------------------------------------------------------------ conversion

def test_clean_strips_markup_keeps_table_rows():
    lead, secs = wiki.split_sections(ENEMIES)
    assert wiki.clean(lead) == ("Intro about enemies. See the pollution page and a link.")
    assert [s[:2] for s in secs] == [(2, "Creatures"), (3, "Biters"), (3, "Spitters"),
                                     (2, "Evolution")]
    text = wiki.section_text(secs, 0)
    assert "Biters are the early enemy." in text
    assert "Name | Info | Stats" in text
    assert "Small biter | Weakest of biters. | Health: 15; Speed: 43.2km/h" in text
    assert "Medium biter | Stronger. | Iron plate x2" in text
    assert "## Spitters\nSpitters spit acid." in text
    for noise in ("{{", "[[", "'''", "<ref", "hidden", "Category", "wikitable", "Languages"):
        assert noise not in text
    assert wiki.clean(secs[3][2]) == "[2.0.0] Changed it."


def test_pipe_fixture_page():
    lead, secs = wiki.split_sections(PIPE["parse"]["wikitext"]["*"])
    assert wiki.clean(lead).startswith("The pipe is the most basic method of distribution")
    assert "Infobox" not in wiki.clean(lead) and "{{" not in wiki.clean(lead)
    assert [s[1] for s in secs] == ["Alternative recipes", "Gallery", "History", "See also"]
    assert "Process | Input | Output | Made in | Required technology" in wiki.section_text(secs, 0)
    assert "<gallery" not in wiki.section_text(secs, 1)


# ------------------------------------------------------------------ validation and host

@pytest.mark.parametrize("title", ["https://evil.example/x", "http:foo", "javascript:alert(1)",
                                   "a//b", "", "  ", None, 5, "x" * 300, "a|b", "[[x]]",
                                   "line\nbreak", "FILE://x"])
def test_bad_titles_rejected(title):
    with pytest.raises(wiki.WikiError) as e:
        wiki.check_title(title)
    assert e.value.code == "bad_args"


@pytest.mark.parametrize("title", ["Pollution", "Transport belts", "Infobox:Pipe", "Pipe/de"])
def test_good_titles(title):
    assert wiki.check_title(f" {title} ") == title


def test_request_goes_to_the_fixed_host(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return b"{}"

    class Opener:
        def open(self, req, timeout):
            seen.update(url=req.full_url, ua=req.get_header("User-agent"), timeout=timeout)
            return Resp()

    monkeypatch.setattr(wiki.urllib.request, "build_opener", lambda *h: Opener())
    wiki.http_get({"action": "parse", "page": "https://evil.example/"})
    assert seen["url"].startswith("https://wiki.factorio.com/api.php?")
    assert "evil.example" in seen["url"] and seen["url"].count("://") == 1  # encoded parameter
    assert seen["ua"] == "claude-autopilot-factorio/1.0" and seen["timeout"] == 10


def test_redirects_are_not_followed():
    assert wiki._NoRedirect().redirect_request(None, None, 302, "", {}, "http://x") is None


# ------------------------------------------------------------------ the tools

async def test_wiki_search_results_and_timeline(wtools, run, http):
    http.search = {"query": {"search": [
        {"title": "Pollution", "snippet": "The <span class=\"searchmatch\">pollution</span> of [[Pipe]]s &amp; co"},
        {"title": "Pollution/de", "snippet": "x"},
        {"title": "Enemies", "snippet": "{{:Infobox:X}}\nBiters"}]}}
    r = await wtools.call("wiki_search", {"query": "pollution"})
    assert r["status"] == "ok"
    assert [x["title"] for x in r["results"]] == ["Pollution", "Enemies"]
    assert r["results"][0]["snippet"] == "The pollution of Pipes & co"
    assert http.calls[0]["srsearch"] == "pollution"
    (e,) = _wiki_entries(run)
    assert e["tool"] == "wiki_search" and e["query"] == "pollution" and e["cached"] is False
    assert e["bytes"] > 0
    again = await wtools.call("wiki_search", {"query": "Pollution"})
    assert again["results"] == r["results"] and len(http.calls) == 1
    assert _wiki_entries(run)[-1]["cached"] is True


async def test_wiki_search_falls_back_to_title_prefixes(wtools, http):
    r = await wtools.call("wiki_search", {"query": "poll"})
    assert [x["title"] for x in r["results"]] == ["Pollution"]
    assert [c["action"] for c in http.calls] == ["query", "opensearch"]


async def test_wiki_lead_then_section_with_more(wtools, run, http):
    r = await wtools.call("wiki", {"page": "Enemies"})
    assert r["status"] == "ok" and r["page"] == "Enemies"
    assert r["text"].startswith("Intro about enemies")
    assert r["sections"] == ["1. Creatures", "  2. Biters", "  3. Spitters", "4. Evolution"]
    s = await wtools.call("wiki", {"page": "Enemies", "section": "biters"})
    assert s["section"] == "Biters" and "Small biter" in s["text"] and "Spitters" not in s["text"]
    n = await wtools.call("wiki", {"page": "Enemies", "section": "4"})
    assert n["section"] == "Evolution"
    assert len(http.calls) == 1  # one page fetch serves every section
    assert [(e["page"], e.get("section"), e["cached"]) for e in _wiki_entries(run)] == [
        ("Enemies", None, False), ("Enemies", "biters", True), ("Enemies", "4", True)]


async def test_long_section_is_cut_with_a_more_hint(wtools, http):
    http.pages["Big"] = "==A==\n" + "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    r = await wtools.call("wiki", {"page": "Big", "section": "A"})
    assert len(r["text"]) <= wiki.SECTION_CHARS and "from_char 4000" in r["more"]
    r2 = await wtools.call("wiki", {"page": "Big", "section": "A", "from_char": 4000})
    assert r2["text"] and r2["text"] != r["text"]


async def test_errors(wtools, run, http):
    r = await wtools.call("wiki", {"page": "Nope"})
    assert r["status"] == "error" and r["reason"] == "page_not_found"
    r = await wtools.call("wiki", {"page": "Enemies", "section": "zzz"})
    assert r["reason"] == "section_not_found" and "Creatures" in r["detail"]
    for bad in ({"page": "https://evil.example/"}, {"page": ""}, {"page": "x", "section": 5}):
        r = await wtools.call("wiki", bad)
        assert r["status"] == "error" and r["reason"] == "bad_args"
    r = await wtools.call("wiki_search", {"query": " "})
    assert r["reason"] == "bad_args"
    n = len(http.calls)
    assert n == 2  # only the two real fetches; validation failures cost nothing
    assert [e.get("error") for e in _wiki_entries(run)] == ["page_not_found", "section_not_found"]


async def test_unreachable_wiki(wtools, run, monkeypatch):
    monkeypatch.setattr(wiki, "http_get", FakeHttp(fail="URLError: timed out"))
    r = await wtools.call("wiki", {"page": "Pollution"})
    assert r["status"] == "error" and r["reason"] == "wiki_unreachable"
    assert "timed out" in r["detail"]
    assert _wiki_entries(run)[0]["error"] == "wiki_unreachable"


async def test_lookup_cap_counts_both_tools_and_cached_calls(game, run, settings, live_run,
                                                              tmp_path, http, caller):
    settings.wiki_lookups = 3
    settings.wiki_cache_dir = tmp_path / "wcache"
    t = caller(build_server(game, run, settings))
    assert (await t.call("wiki", {"page": "Enemies"}))["status"] == "ok"
    assert (await t.call("wiki", {"page": "Enemies"}))["status"] == "ok"  # cached, still counted
    assert (await t.call("wiki_search", {"query": "pipe"}))["status"] == "ok"
    r = await t.call("wiki", {"page": "Pipe"})
    assert r["status"] == "error" and r["reason"] == "wiki_cap_reached" and "3" in r["detail"]
    r = await t.call("wiki_search", {"query": "x"})
    assert r["reason"] == "wiki_cap_reached"
    assert len(_wiki_entries(run)) == 3
    # the count belongs to the run: a new server on the same run continues it
    t2 = caller(build_server(game, run, settings))
    assert (await t2.call("wiki", {"page": "Pipe"}))["reason"] == "wiki_cap_reached"


async def test_zero_lookups_turns_the_tools_off(game, run, settings, live_run, http, caller):
    settings.wiki_lookups = 0
    t = caller(build_server(game, run, settings))
    names = {x.name for x in await t.list_tools()}
    assert "wiki" not in names and "wiki_search" not in names and "data" in names
    assert (await t.raw("wiki", {"page": "Enemies"})).is_error and http.calls == []


async def test_tools_listed_with_facts(wtools):
    listed = {t.name: t for t in await wtools.list_tools()}
    for name in ("wiki", "wiki_search"):
        d = listed[name].description
        assert "wiki.factorio.com" in d and "2.1.25" in d and "No game time" in d
        assert "why" not in listed[name].input_schema["properties"]


# ------------------------------------------------------------------ cache

def test_cache_expires_after_seven_days(tmp_path):
    wiki.cache_put(tmp_path, "page", "Pipe", {"a": 1})
    assert wiki.cache_get(tmp_path, "page", "pipe") == {"a": 1}  # keyed case-insensitively
    assert wiki.cache_get(tmp_path, "search", "Pipe") is None
    assert wiki.cache_get(tmp_path, "page", "Pipe", now=time.time() + 6 * 86400) == {"a": 1}
    assert wiki.cache_get(tmp_path, "page", "Pipe", now=time.time() + 8 * 86400) is None


# ------------------------------------------------------------------ live (off by default)

@pytest.mark.skipif(os.environ.get("AUTOPILOT_WIKI_LIVE") != "1",
                    reason="set AUTOPILOT_WIKI_LIVE=1 to read wiki.factorio.com")
def test_live_wiki(tmp_path):
    found, _ = wiki.search("pollution", tmp_path)
    assert any(r["title"] == "Pollution" for r in found["results"])
    page, _ = wiki.read_page("Enemies", "Creatures", 0, tmp_path)
    assert page["text"] and "{{" not in page["text"] and "[[" not in page["text"]

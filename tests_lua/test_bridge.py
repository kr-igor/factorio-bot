"""bridge.lua and the commands control.lua registers with it (ap_poll, ap_start, ap_end, ap_setup)."""
import json

import pytest
from lupa.lua52 import LuaError

from conftest import LuaMod, new_runtime

COMMANDS = ("ap_poll", "ap_start", "ap_end", "ap_setup")


@pytest.fixture
def bridge(lua_mod):
    return lua_mod.lua.globals().require("scripts.bridge")


# --- chat guard ---

def test_chat_invocation_rejected(lua_mod):
    out = lua_mod.invoke("ap_poll", "{}", player_index=1)
    assert out["ok"] is False and out["error"] == "rcon_only"


@pytest.mark.parametrize("name", COMMANDS)
def test_every_command_rejects_chat_and_prints_only_to_the_player(lua_mod, name):
    out = lua_mod.invoke(name, '{"run_id":"x","reason":"y"}', player_index=1)
    assert out == {"ok": False, "error": "rcon_only"}
    assert len(lua_mod.fake.rcon_out) == 0
    assert [json.loads(line) for line in lua_mod.printed(1)] == [{"ok": False, "error": "rcon_only"}]


def test_chat_start_and_end_change_nothing(lua_mod):
    lua_mod.run.request(1, "x")
    rid = lua_mod.invoke("ap_poll", "{}")["run_id"]
    lua_mod.invoke("ap_start", f'{{"run_id":"{rid}"}}', player_index=1)
    assert lua_mod.run.state() == "requested"
    lua_mod.run.start(rid)
    lua_mod.invoke("ap_end", f'{{"run_id":"{rid}","reason":"r"}}', player_index=1)
    assert lua_mod.run.state() == "running"
    assert lua_mod.game.tick_paused is True


# --- argument decoding ---

def test_bad_json_rejected(lua_mod):
    assert lua_mod.invoke("ap_poll", "{not json")["error"] == "bad_args"


@pytest.mark.parametrize("param", ["5", '"text"', "true"])
def test_non_object_json_rejected(lua_mod, param):
    out = lua_mod.invoke("ap_poll", param)
    assert out["ok"] is False and out["error"] == "bad_args"


@pytest.mark.parametrize("param", [None, "", "   "])
def test_missing_args_mean_empty_object(lua_mod, param):
    assert lua_mod.invoke("ap_poll", param)["ok"] is True


def test_error_reply_has_detail(lua_mod):
    out = lua_mod.invoke("ap_poll", "{not json")
    assert set(out) == {"ok", "error", "detail"} and out["detail"]


def test_handler_lua_error_becomes_reply_and_is_logged(lua_mod, bridge):
    bridge.register("ap_test_boom", lua_mod.lua.eval("function(args) error('kaboom') end"))
    out = lua_mod.invoke("ap_test_boom", "{}")
    assert out["ok"] is False and out["error"] == "lua_error" and "kaboom" in out["detail"]
    assert any("ap_test_boom" in line and "kaboom" in line for line in lua_mod.logs())


def test_handler_fail_gives_code_and_detail(lua_mod, bridge):
    bridge.register("ap_test_fail", lua_mod.lua.eval(
        "function(args) require('scripts.bridge').fail('busy', 'c1 running') end"))
    assert lua_mod.invoke("ap_test_fail", "{}") == {"ok": False, "error": "busy",
                                                    "detail": "c1 running"}
    assert lua_mod.logs() == []


def test_handler_result_gets_ok_true(lua_mod, bridge):
    bridge.register("ap_test_echo", lua_mod.lua.eval("function(args) return {got = args.v} end"))
    assert lua_mod.invoke("ap_test_echo", '{"v": 7}') == {"ok": True, "got": 7}
    bridge.register("ap_test_nil", lua_mod.lua.eval("function(args) end"))
    assert lua_mod.invoke("ap_test_nil", "{}") == {"ok": True}


def test_string_arg_validation(lua_mod):
    for param in ("{}", '{"run_id": ""}', '{"run_id": 5}'):
        assert lua_mod.invoke("ap_start", param)["error"] == "bad_args", param


def test_register_twice_fails(lua_mod, bridge):
    with pytest.raises(LuaError):
        bridge.register("ap_poll", lua_mod.lua.eval("function(args) end"))


# --- ap_poll ---

def test_poll_idle(lua_mod):
    out = lua_mod.invoke("ap_poll", "{}")
    assert out == {"ok": True, "state": "idle", "paused": False, "tick": 1000}


def test_poll_requested_has_run_and_objective(lua_mod):
    lua_mod.game.tick = 4321
    lua_mod.run.request(1, "  chop a tree ")
    out = lua_mod.invoke("ap_poll", "{}")
    assert out["state"] == "requested" and out["run_id"] == "run-4321-1"
    assert out["objective"] == "chop a tree" and out["paused"] is True and out["tick"] == 4321
    assert out.get("command") is None


# --- ap_setup ---

def test_setup_reports_seed_mods_and_versions(lua_mod):
    out = lua_mod.invoke("ap_setup", "{}")
    assert out["ok"] is True
    assert out["seed"] == 1234567
    assert out["map_settings"]["seed"] == 1234567
    assert out["map_settings"]["autoplace_controls"]["iron-ore"]["size"] == 1
    assert out["game_version"] == "2.1.25"
    assert out["mod_version"] == "0.1.0"
    assert out["active_mods"]["claude-autopilot"] == "0.1.0"
    assert out["active_mods"]["base"] == "2.1.25"
    assert len(out["active_mods"]) == 6
    assert out["game_speed"] == 1 and out["tick"] == 1000


def test_setup_reports_the_game_speed(lua_mod):
    lua_mod.game.speed = 4
    assert lua_mod.invoke("ap_setup", "{}")["game_speed"] == 4


def test_setup_lists_extra_mods():
    m = LuaMod(new_runtime(), active_mods={"base": "2.1.25", "claude-autopilot": "0.1.0",
                                           "AutoSwitchTechs": "1.2.3"})
    assert m.invoke("ap_setup", "{}")["active_mods"]["AutoSwitchTechs"] == "1.2.3"


def test_setup_keeps_the_first_lineage_id_it_is_given(lua_mod):
    out = lua_mod.invoke("ap_setup", "{}")
    assert "lineage_id" not in out                       # a fresh map has none
    out = lua_mod.invoke("ap_setup", '{"lineage_id": "abcdef0123456789"}')
    assert out["lineage_id"] == "abcdef0123456789" and out["lineage_new"] is True
    out = lua_mod.invoke("ap_setup", '{"lineage_id": "ffffffff00000000"}')
    assert out["lineage_id"] == "abcdef0123456789" and "lineage_new" not in out
    assert lua_mod.invoke("ap_setup", "{}")["lineage_id"] == "abcdef0123456789"


@pytest.mark.parametrize("bad", ['"short"', '"has space in it"', '"../../etc/passwd"', "5",
                                 '"' + "x" * 65 + '"'])
def test_setup_ignores_a_bad_lineage_proposal(lua_mod, bad):
    out = lua_mod.invoke("ap_setup", '{"lineage_id": ' + bad + '}')
    assert out["ok"] is True and "lineage_id" not in out


def test_setup_works_in_any_state(lua_mod):
    lua_mod.run.request(1, "x")
    assert lua_mod.invoke("ap_setup", "{}")["ok"] is True

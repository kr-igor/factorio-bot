"""The window's "Add rule" / "Add lesson" against the real game (2.1.25): devtools' dev_player_note
stands in for the player's button press (the server has no player). The mod queues the note,
ap_poll returns it until the companion acks it, and an ack marks it seen."""
from test_ingame_actions import end_any_run, poll


def test_note_is_queued_returned_and_acked(harness):
    h = harness
    end_any_run(h)
    base = {n["id"] for n in poll(h).get("notes", [])}
    r = h.rcon("dev_player_note", {"kind": "rule", "text": "  never   build on the lake "})
    assert r["ok"] is True, r
    r2 = h.rcon("dev_player_note", {"kind": "lesson", "text": "the lake is south"})
    assert r2["ok"] is True, r2
    notes = [n for n in poll(h)["notes"] if n["id"] not in base]
    assert [(n["kind"], n["text"]) for n in notes] == [
        ("rule", "never build on the lake"), ("lesson", "the lake is south")]
    assert all(isinstance(n["tick"], int) and n["player"] for n in notes)
    # polling again repeats them until acked
    assert [n["id"] for n in poll(h)["notes"] if n["id"] not in base] == [n["id"] for n in notes]
    ids = [n["id"] for n in notes]
    ack = h.rcon("ap_poll", {"ack_notes": ids})
    assert ack["ok"] is True
    assert not [n for n in ack.get("notes", []) if n["id"] in ids]
    # refusals: blank, too long, bad kind
    for args in ({"kind": "rule", "text": "  "}, {"kind": "rule", "text": "x" * 301},
                 {"kind": "chat", "text": "hi"}):
        bad = h.rcon("dev_player_note", args)
        assert bad["ok"] is False, bad

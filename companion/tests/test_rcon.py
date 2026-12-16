"""RCON client against the fake game, which frames replies as Factorio 2.1.25 does: no answer to
an empty type-0 end-marker packet, the whole reply in one packet (finding 0 in
docs/archive/superpowers/specs/2026-12-08-assumption-check-results.md). A reply is its first packet, or
ends on a quiet period when quiet_s is set."""
import asyncio
import json
import time

import pytest

from autopilot.rcon import QUIET_S, RconAuthError, RconClient, RconUnavailable
from autopilot.protocol import GameError, call

from fake_game import PASSWORD, TEST_QUIET_S


async def test_command_roundtrip(fake_game, client):
    assert json.loads(await client.command('/ap_poll {}'))["state"] == "idle"


async def test_default_reply_is_its_first_packet(fake_game):
    """By default (quiet_s 0) a reply is the first packet with the command's id, as Factorio
    sends one packet per command: no quiet period is waited for, no end marker is sent."""
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD, timeout_s=5)
    assert c.quiet_s == QUIET_S == 0
    await c.connect()
    try:
        t0 = time.monotonic()
        for _ in range(10):
            assert json.loads(await c.command('/ap_poll {}'))["state"] == "idle"
        assert time.monotonic() - t0 < 0.5
        assert fake_game.type0_packets_received == 0
    finally:
        await c.close()


async def test_reply_ends_on_quiet_period_when_set(fake_game):
    """quiet_s > 0: the call returns after the quiet period, not the overall timeout."""
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD, timeout_s=5, quiet_s=0.15)
    await c.connect()
    try:
        t0 = time.monotonic()
        assert json.loads(await c.command('/ap_poll {}'))["state"] == "idle"
        assert 0.15 <= time.monotonic() - t0 < 0.5
    finally:
        await c.close()


async def test_split_reply_with_gaps_is_joined(fake_game):
    """Packets of one reply separated by gaps shorter than the quiet period are joined."""
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD, quiet_s=0.1)
    await c.connect()
    try:
        fake_game.max_packet_body = 64
        fake_game.packet_gap_s = 0.01
        reply = await call(c, "setup", {})
        assert reply["seed"] == fake_game.seed
        assert reply["active_mods"] == fake_game.active_mods
        assert (await call(c, "poll", {}))["state"] == "idle"   # still in step
    finally:
        await c.close()


async def test_late_stray_packet_does_not_corrupt_next_call(fake_game, client):
    """A packet for an earlier id that arrives after that reply's quiet period is skipped."""
    fake_game.late_packet_after_s = TEST_QUIET_S * 3
    assert (await call(client, "poll", {}))["state"] == "idle"
    await asyncio.sleep(TEST_QUIET_S * 4)          # the stray packet is now waiting in the buffer
    assert (await call(client, "setup", {}))["seed"] == fake_game.seed
    fake_game.late_packet_after_s = TEST_QUIET_S * 1.5
    assert (await call(client, "poll", {}))["state"] == "idle"
    # This time the stray packet lands while the next call is waiting for its own reply.
    fake_game.reply_delay_s = TEST_QUIET_S * 3
    assert (await call(client, "setup", {}))["seed"] == fake_game.seed


async def test_auth_failure_raises(fake_game):
    c = RconClient("127.0.0.1", fake_game.port, "wrong")
    with pytest.raises(RconAuthError):
        await c.connect()


async def test_reconnects_after_drop(fake_game, client):
    await fake_game.kill_connections()
    with pytest.raises(RconUnavailable):
        await client.command('/ap_poll {}')
    await asyncio.sleep(0.6)
    assert json.loads(await client.command('/ap_poll {}'))["ok"] is True


async def test_protocol_error_maps_to_game_error(fake_game, client):
    with pytest.raises(GameError) as e:
        await call(client, "status", {"command_id": "nope"})
    assert e.value.code == "unknown_command_id"


async def test_multi_packet_reply_is_reassembled(fake_game, client):
    fake_game.max_packet_body = 64  # force the scan reply over many packets
    fake_game.entities = [
        {"unit_number": i, "name": "wooden-chest", "type": "container", "position": {"x": i, "y": 0}}
        for i in range(1, 31)
    ]
    reply = await call(client, "scan", {"radius": 64})
    assert [e["unit_number"] for e in reply["entities"]] == list(range(1, 31))
    # The connection is still in step: the next command gets its own reply.
    assert (await call(client, "poll", {}))["state"] == "idle"


async def test_utf8_split_across_packets(fake_game, client):
    fake_game.max_packet_body = 5
    fake_game.objective = "Срубить дерево 🌲"
    fake_game.state = "requested"
    fake_game.run_id = "r1"
    assert (await call(client, "poll", {}))["objective"] == "Срубить дерево 🌲"


async def test_backoff_does_not_hammer(fake_game, client):
    await fake_game.kill_connections()
    accepted = fake_game.connections_accepted
    for _ in range(20):
        with pytest.raises(RconUnavailable):
            await client.command('/ap_poll {}')
    assert fake_game.connections_accepted == accepted


async def test_backoff_doubles_while_down_and_resets(fake_game, client):
    await fake_game.stop()
    await fake_game.kill_connections()
    with pytest.raises(RconUnavailable):
        await client.command('/ap_poll {}')      # the drop
    assert client.backoff_s == pytest.approx(0.5)
    await asyncio.sleep(0.55)
    with pytest.raises(RconUnavailable):
        await client.command('/ap_poll {}')      # failed reconnect
    assert client.backoff_s == pytest.approx(1.0)
    for _ in range(4):
        client._next_attempt_at = 0              # skip the wait, keep the doubling
        with pytest.raises(RconUnavailable):
            await client.command('/ap_poll {}')
    assert client.backoff_s == pytest.approx(8.0)  # capped
    await fake_game.start()
    client.port = fake_game.port
    client._next_attempt_at = 0
    assert json.loads(await client.command('/ap_poll {}'))["ok"] is True
    assert client.backoff_s == pytest.approx(0.5)


async def test_unavailable_names_the_cause(fake_game, client):
    await fake_game.kill_connections()
    with pytest.raises(RconUnavailable) as e:
        await client.command('/ap_poll {}')
    assert "closed" in str(e.value)


async def test_command_connects_lazily(fake_game):
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD)
    try:
        assert json.loads(await c.command('/ap_poll {}'))["ok"] is True
    finally:
        await c.close()


async def test_connection_refused_is_unavailable(fake_game):
    port = fake_game.port
    await fake_game.stop()
    c = RconClient("127.0.0.1", port, PASSWORD)
    with pytest.raises(RconUnavailable):
        await c.connect()


async def test_concurrent_commands_are_serialised(fake_game, client):
    fake_game.max_packet_body = 16
    replies = await asyncio.gather(*[call(client, "poll", {}) for _ in range(10)],
                                   call(client, "setup", {}))
    assert all(r["state"] == "idle" for r in replies[:10])
    assert replies[10]["seed"] == fake_game.seed


async def test_slow_reply_times_out_as_unavailable(fake_game):
    c = RconClient("127.0.0.1", fake_game.port, PASSWORD, timeout_s=0.2)
    await c.connect()
    fake_game.reply_delay_s = 1.0
    try:
        with pytest.raises(RconUnavailable) as e:
            await c.command('/ap_poll {}')
        assert "timed out" in str(e.value)
    finally:
        await c.close()


async def test_bad_reply_is_game_error(fake_game, client):
    fake_game.raw_reply_override = "not json"
    with pytest.raises(GameError) as e:
        await call(client, "poll", {})
    assert e.value.code == "bad_reply"


async def test_cancelled_call_leaves_client_usable(fake_game, client):
    fake_game.reply_delay_s = 0.3
    task = asyncio.create_task(client.command('/ap_poll {}'))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake_game.reply_delay_s = 0
    # No backoff: the caller gave up, the game did not go away.
    assert json.loads(await client.command('/ap_setup {}'))["seed"] == fake_game.seed

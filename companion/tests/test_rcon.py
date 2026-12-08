import asyncio
import json

import pytest

from autopilot.rcon import RconAuthError, RconClient, RconUnavailable
from autopilot.protocol import GameError, call

from fake_game import PASSWORD


async def test_command_roundtrip(fake_game, client):
    assert json.loads(await client.command('/ap_poll {}'))["state"] == "idle"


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
        {"unit_number": i, "name": "tree-01", "type": "tree", "position": {"x": i, "y": 0}}
        for i in range(1, 40)
    ]
    reply = await call(client, "scan", {"radius": 64})
    assert [e["unit_number"] for e in reply["entities"]] == list(range(1, 40))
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

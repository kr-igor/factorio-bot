"""Async Source RCON client with lazy reconnect and backoff.

Packet: int32 size, int32 id, int32 type, body, two NULs (little endian); auth type 3, exec type 2,
response type 0. Same framing as spike/probe.py.

One command at a time per connection (an asyncio.Lock serialises callers). After a drop the client
does not reconnect at once: the next call made at least `backoff_s` later tries once; each failed
attempt doubles the wait (0.5 s up to 8 s); calls inside the wait raise RconUnavailable at once,
without touching the network. A successful connect resets the wait to 0.5 s.
"""
from __future__ import annotations

import asyncio
import itertools
import struct
import time

TYPE_RESPONSE = 0
TYPE_EXEC = 2
TYPE_AUTH_RESPONSE = 2
TYPE_AUTH = 3

BACKOFF_START_S = 0.5
BACKOFF_MAX_S = 8.0


class RconError(Exception):
    pass


class RconUnavailable(RconError):
    """The game cannot be reached right now; the message names the cause."""


class RconAuthError(RconUnavailable):
    """The server rejected the password. A subclass of RconUnavailable so callers that report
    'game unreachable' also cover it; the message says it is the password."""


def encode(req_id: int, ptype: int, body: bytes) -> bytes:
    payload = struct.pack("<ii", req_id, ptype) + body + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    (size,) = struct.unpack("<i", await reader.readexactly(4))
    if size < 10:
        raise RconUnavailable(f"malformed RCON packet (size {size})")
    data = await reader.readexactly(size)
    req_id, ptype = struct.unpack("<ii", data[:8])
    return req_id, ptype, data[8:-2]


class RconClient:
    def __init__(self, host: str, port: int, password: str, *, timeout_s: float = 10.0,
                 clock=time.monotonic):
        self.host = host
        self.port = port
        self.password = password
        self.timeout_s = timeout_s
        self._clock = clock
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._ids = itertools.count(10)
        self.backoff_s = BACKOFF_START_S
        self._next_attempt_at = 0.0  # clock time before which no reconnect is tried
        self._down = False  # a drop or failed attempt happened since the last good connect
        self._last_cause = ""

    @property
    def connected(self) -> bool:
        return self._writer is not None

    async def connect(self) -> None:
        """Connect and authenticate now, ignoring the backoff window."""
        async with self._lock:
            await self._connect_locked()

    async def command(self, cmd: str) -> str:
        """Run one command line (e.g. '/ap_poll {}') and return the reply text."""
        async with self._lock:
            if self._writer is None:
                now = self._clock()
                if now < self._next_attempt_at:
                    raise RconUnavailable(
                        f"game unreachable ({self._last_cause}); next reconnect attempt in "
                        f"{self._next_attempt_at - now:.1f}s")
                await self._connect_locked()
            try:
                return await asyncio.wait_for(self._exchange(cmd), self.timeout_s)
            except asyncio.TimeoutError:
                self._drop(f"timed out after {self.timeout_s:g}s waiting for the reply")
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self._drop("connection closed by the game")
            except RconUnavailable as e:
                self._drop(str(e))
            except asyncio.CancelledError:
                # The caller gave up mid-reply; the stream may be mid-packet. Close it and let
                # the next call reconnect at once (this is not the game's fault).
                self._close_writer_nowait()
                raise
            raise RconUnavailable(f"game unreachable ({self._last_cause})")

    async def close(self) -> None:
        async with self._lock:
            await self._close_writer()

    # -- internals (call with the lock held) --

    async def _connect_locked(self) -> None:
        await self._close_writer()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout_s)
            await asyncio.wait_for(self._authenticate(), self.timeout_s)
        except RconAuthError as e:
            self._failed_attempt(str(e))
            raise
        except asyncio.TimeoutError:
            self._failed_attempt(f"timed out connecting to {self.host}:{self.port}")
        except ConnectionRefusedError:
            self._failed_attempt(f"connection refused at {self.host}:{self.port}; is Factorio "
                                 "hosting a game with local-rcon-socket set?")
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as e:
            self._failed_attempt(f"cannot connect to {self.host}:{self.port}: {e}")
        else:
            self.backoff_s = BACKOFF_START_S
            self._next_attempt_at = 0.0
            self._down = False
            self._last_cause = ""
            return
        raise RconUnavailable(f"game unreachable ({self._last_cause})")

    async def _authenticate(self) -> None:
        auth_id = next(self._ids)
        self._writer.write(encode(auth_id, TYPE_AUTH, self.password.encode("utf-8")))
        await self._writer.drain()
        # Some servers send an empty RESPONSE_VALUE before the AUTH_RESPONSE.
        while True:
            req_id, ptype, _ = await read_packet(self._reader)
            if ptype == TYPE_AUTH_RESPONSE:
                break
        if req_id == -1:
            raise RconAuthError("RCON authentication failed (wrong password?)")

    async def _exchange(self, cmd: str) -> str:
        cmd_id = next(self._ids)
        end_id = next(self._ids)
        self._writer.write(encode(cmd_id, TYPE_EXEC, cmd.encode("utf-8")))
        self._writer.write(encode(end_id, TYPE_RESPONSE, b""))
        await self._writer.drain()
        return await self._read_reply(cmd_id, end_id)

    async def _read_reply(self, cmd_id: int, end_id: int) -> str:
        """Collect the reply to `cmd_id`, which may span several packets.

        End of reply: the server's echo of the empty type-0 packet sent right after the command
        (the usual Source RCON trick). UNVERIFIED for Factorio: whether it answers that packet is
        checklist item 1 in docs/superpowers/specs/2026-12-08-assumption-check-results.md. If it
        does not, change only this method (e.g. end on a short quiet period after the first
        packet; every ap_* reply is a single JSON line). Packets with other ids (stale echoes of
        an earlier exchange, e.g. a second srcds-style end packet) are skipped.
        """
        parts: list[bytes] = []
        while True:
            req_id, _ptype, body = await read_packet(self._reader)
            if req_id == end_id:
                break
            if req_id == cmd_id:
                parts.append(body)
        # Decode once: a multi-byte character may be split across packets.
        return b"".join(parts).decode("utf-8", errors="replace")

    def _failed_attempt(self, cause: str) -> None:
        self._close_writer_nowait()
        # This attempt happened after waiting backoff_s; wait twice as long before the next.
        if self._down:
            self.backoff_s = min(self.backoff_s * 2, BACKOFF_MAX_S)
        self._down = True
        self._next_attempt_at = self._clock() + self.backoff_s
        self._last_cause = cause

    def _drop(self, cause: str) -> None:
        """A live connection broke: start the backoff at its first step."""
        self._close_writer_nowait()
        self.backoff_s = BACKOFF_START_S
        self._next_attempt_at = self._clock() + self.backoff_s
        self._down = True
        self._last_cause = cause

    def _close_writer_nowait(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._reader = self._writer = None

    async def _close_writer(self) -> None:
        writer = self._writer
        self._reader = self._writer = None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

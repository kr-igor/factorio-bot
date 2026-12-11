"""A scripted OpenAI-compatible server for the localplayer tests (a small asyncio HTTP server).

`FakeOpenAI(script)`: each POST to /v1/chat/completions takes the next entry (the last repeats):
    {"status": 500}                                     an HTTP error
    {"content": "text", "prompt_tokens": 1200}          a final reply
    {"calls": [("observe_self", {})], "prompt_tokens": 900}   tool calls; an argument that is a
        str is sent as is (malformed JSON on purpose), otherwise it is json-dumped
`requests` keeps every parsed request body.
"""
from __future__ import annotations

import asyncio
import json


class FakeOpenAI:
    def __init__(self, script: list[dict]):
        self.script, self.requests, self.n = script, [], 0
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> str:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/v1"

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, reader, writer) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            body = json.loads(await reader.readexactly(length))
            self.requests.append(body)
            entry = self.script[min(self.n, len(self.script) - 1)]
            self.n += 1
            status = entry.get("status", 200)
            if status != 200:
                payload = json.dumps({"error": "scripted failure"}).encode()
            else:
                message: dict = {"role": "assistant", "content": entry.get("content")}
                if entry.get("calls"):
                    message["tool_calls"] = [
                        {"id": f"c{self.n}-{i}", "type": "function", "function": {
                            "name": name, "arguments": a if isinstance(a, str) else json.dumps(a)}}
                        for i, (name, a) in enumerate(entry["calls"])]
                payload = json.dumps({
                    "choices": [{"message": message, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": entry.get("prompt_tokens", 100),
                              "completion_tokens": 7}}).encode()
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
                         + payload)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

#!/usr/bin/env python3
"""Minimal Source RCON probe for the assumption-check spike (stdlib only, Python 3.9+).

Usage:
    python3 spike/probe.py <command> [json]

Sends "/<command> <json>" (or "/<command>" when no json is given) and prints the reply.

Settings (env):
    FACTORIO_RCON_HOST      default 127.0.0.1
    FACTORIO_RCON_PORT      default 27015
    FACTORIO_RCON_PASSWORD  default: contents of ~/.local/share/claude-autopilot/rcon-password
    FACTORIO_RCON_TIMEOUT   seconds, default 10
"""
import json
import os
import socket
import struct
import sys

PASSWORD_FILE = os.path.expanduser("~/.local/share/claude-autopilot/rcon-password")

TYPE_RESPONSE = 0      # SERVERDATA_RESPONSE_VALUE
TYPE_EXEC = 2          # SERVERDATA_EXECCOMMAND (same value as AUTH_RESPONSE)
TYPE_AUTH_RESPONSE = 2
TYPE_AUTH = 3

AUTH_ID = 1
CMD_ID = 2
END_ID = 3


class ProbeError(Exception):
    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


def encode(req_id, ptype, body):
    payload = struct.pack("<ii", req_id, ptype) + body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ProbeError("connection closed by the server", 4)
        buf += chunk
    return buf


def recv_packet(sock):
    (size,) = struct.unpack("<i", recv_exact(sock, 4))
    if size < 10:
        raise ProbeError("malformed packet (size %d)" % size, 4)
    data = recv_exact(sock, size)
    req_id, ptype = struct.unpack("<ii", data[:8])
    body = data[8:-2].decode("utf-8", errors="replace")
    return req_id, ptype, body


def load_settings():
    host = os.environ.get("FACTORIO_RCON_HOST", "127.0.0.1")
    port = int(os.environ.get("FACTORIO_RCON_PORT", "27015"))
    timeout = float(os.environ.get("FACTORIO_RCON_TIMEOUT", "10"))
    password = os.environ.get("FACTORIO_RCON_PASSWORD")
    if password is None:
        try:
            with open(PASSWORD_FILE) as f:
                password = f.read().strip()
        except OSError as e:
            raise ProbeError(
                "FACTORIO_RCON_PASSWORD is not set and %s could not be read (%s)"
                % (PASSWORD_FILE, e.strerror), 2)
    return host, port, password, timeout


def run(command_line, host, port, password, timeout):
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except ConnectionRefusedError:
        raise ProbeError(
            "connection refused at %s:%d - is Factorio hosting a game, with "
            "local-rcon-socket set in config.ini?" % (host, port), 2)
    except OSError as e:
        raise ProbeError("cannot connect to %s:%d: %s" % (host, port, e), 2)

    with sock:
        sock.settimeout(timeout)
        try:
            sock.sendall(encode(AUTH_ID, TYPE_AUTH, password))
            # Some servers send an empty RESPONSE_VALUE before the AUTH_RESPONSE.
            while True:
                req_id, ptype, _ = recv_packet(sock)
                if ptype == TYPE_AUTH_RESPONSE:
                    break
            if req_id == -1:
                raise ProbeError("RCON authentication failed (wrong password?)", 3)

            sock.sendall(encode(CMD_ID, TYPE_EXEC, command_line))
            # Empty RESPONSE_VALUE packet: the server echoes it after the command's reply,
            # which marks the end of a reply split over several packets.
            sock.sendall(encode(END_ID, TYPE_RESPONSE, ""))
            parts = []
            while True:
                try:
                    req_id, ptype, body = recv_packet(sock)
                except socket.timeout:
                    if parts:
                        sys.stderr.write(
                            "probe: warning: no end-marker echo within %.0fs; "
                            "printing what arrived\n" % timeout)
                        break
                    raise ProbeError("timed out waiting for a reply after %.0fs" % timeout, 4)
                if req_id == END_ID:
                    break
                if req_id == CMD_ID:
                    parts.append(body)
            return "".join(parts)
        except socket.timeout:
            raise ProbeError("timed out talking to %s:%d" % (host, port), 4)


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__)
        return 1
    name = argv[1].lstrip("/")
    command_line = "/" + name
    if len(argv) > 2:
        raw = " ".join(argv[2:])
        try:
            json.loads(raw)
        except ValueError as e:
            sys.stderr.write("probe: argument is not valid JSON (%s): %s\n" % (e, raw))
            return 1
        command_line += " " + raw
    try:
        host, port, password, timeout = load_settings()
        reply = run(command_line, host, port, password, timeout)
    except ProbeError as e:
        sys.stderr.write("probe: %s\n" % e)
        return e.code
    print(reply if reply.endswith("\n") else reply + "\n", end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

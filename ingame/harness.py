"""In-game test harness: a dedicated Factorio test server plus a windowed test client that joins it.

Run with the companion's venv (it reuses autopilot.rcon.RconClient):

    cd companion && uv run python ../ingame/harness.py start [--keep-map] [--client]
    cd companion && uv run python ../ingame/harness.py start --save autopilot-<run>-<n>
    cd companion && uv run python ../ingame/harness.py status | stop
    cd companion && uv run python ../ingame/harness.py logs [server|client] [-n 60]
    cd companion && uv run python ../ingame/harness.py screenshot [name]
    cd companion && uv run python ../ingame/harness.py rcon dev_ping ['{"json":"args"}']

Python API: Harness().start(), .rcon(cmd, args) -> dict, .screenshot(name) -> Path, .server_log(),
.client_log(), .stop(), .status().

Everything lives under ~/.local/share/claude-autopilot/ingame/ (override: AUTOPILOT_INGAME_DIR):
own write-data dirs for the server and the client (via --config), own mods dir, own save. RCON
127.0.0.1:27016, game port 34198; the player's game keeps 27015/34197 and is never touched.
Processes are stopped only by the PIDs recorded in the pidfiles, after checking the PID's command
line still names this harness's config file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from autopilot.rcon import RconClient, RconError

REPO = Path(__file__).resolve().parent.parent
INGAME_SRC = REPO / "ingame"
# The Factorio binary the test server runs (default: the macOS Steam copy; AUTOPILOT_FACTORIO_BIN
# names another, e.g. ~/.steam/steam/steamapps/common/Factorio/bin/x64/factorio on Linux).
FACTORIO_BIN = Path(os.environ.get("AUTOPILOT_FACTORIO_BIN") or Path.home() / (
    "Library/Application Support/Steam/steamapps/common/Factorio/"
    "factorio.app/Contents/MacOS/factorio")).expanduser()
# The graphical test client needs a Factorio that does not hand itself over to Steam: the Steam copy
# prints "Steam requires game restart" and exits when started directly (see ingame/README.md). A
# standalone (factorio.com) build of the same version can be named here.
CLIENT_BIN = Path(os.environ.get("AUTOPILOT_FACTORIO_CLIENT_BIN", FACTORIO_BIN))
BASE_DIR = Path(os.environ.get("AUTOPILOT_INGAME_DIR",
                               Path.home() / ".local/share/claude-autopilot/ingame"))

RCON_HOST = "127.0.0.1"
# Overridable to run a second test server beside the default one (its own AUTOPILOT_INGAME_DIR too).
RCON_PORT = int(os.environ.get("AUTOPILOT_INGAME_RCON_PORT", 27016))
GAME_PORT = int(os.environ.get("AUTOPILOT_INGAME_GAME_PORT", 34198))
PLAYER_RCON_PORT, PLAYER_GAME_PORT = 27015, 34197  # never used by the harness
# The test server's map seed: chosen in ingame/seeds.md (ores, coal, stone, trees near spawn, no
# enemies within ~400 tiles, with ingame/map-gen-settings.json). Override with AUTOPILOT_MAP_SEED or `start --seed`.
DEFAULT_MAP_SEED = 424242
MAP_SEED = int(os.environ.get("AUTOPILOT_MAP_SEED", DEFAULT_MAP_SEED))
MAP_GEN_SETTINGS: Path | None = INGAME_SRC / "map-gen-settings.json"
TEST_PLAYER = "autopilot-test"

BUILTIN_MODS = ["base", "space-age", "quality", "elevated-rails", "recycler"]
# Repo mods linked into the harness mods dir and enabled in its mod-list.json.
DEV_MODS = ["claude-autopilot", "autopilot-devtools"]

SERVER_READY_TIMEOUT_S = 180
CLIENT_READY_TIMEOUT_S = 240
SCREENSHOT_TIMEOUT_S = 30


class HarnessError(Exception):
    pass


def _tail(path: Path, n: int = 40) -> str:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return f"(no {path})"
    return "\n".join(lines[-n:])


def _pid_command(pid: int) -> str | None:
    r = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    out = r.stdout.strip()
    return out or None


class Harness:
    def __init__(self, base: Path = BASE_DIR, factorio: Path = FACTORIO_BIN,
                 client_bin: Path = CLIENT_BIN, seed: int = MAP_SEED,
                 map_gen_settings: Path | None = MAP_GEN_SETTINGS, *, devtools: bool = True,
                 rcon_port: int = RCON_PORT, game_port: int = GAME_PORT):
        # devtools=False: claude-autopilot alone (no autopilot-devtools, no test character), as in a
        # player's game; give it its own base dir and ports so it can run beside the normal harness.
        self.base = Path(base)
        self.devtools = devtools
        self.dev_mods = DEV_MODS if devtools else [m for m in DEV_MODS if m != "autopilot-devtools"]
        self.rcon_port = int(rcon_port)
        self.game_port = int(game_port)
        if self.rcon_port == PLAYER_RCON_PORT or self.game_port == PLAYER_GAME_PORT:
            raise HarnessError("those are the player's own game's ports")
        self.seed = int(seed)
        self.map_gen_settings = map_gen_settings
        self.factorio = Path(factorio)
        self.client_bin = Path(client_bin)
        self.mods = self.base / "mods"
        self.save = self.base / "saves" / "test.zip"
        self.server_dir = self.base / "server"
        self.client_dir = self.base / "client"
        self.password_file = self.base / "rcon-password"

    # -- paths --

    def _config(self, role: str) -> Path:
        return self.base / f"{role}-config.ini"

    def _pidfile(self, role: str) -> Path:
        return self.base / f"{role}.pid"

    def _stdout(self, role: str) -> Path:
        return self.base / f"{role}-stdout.log"

    def server_log_path(self) -> Path:
        return self.server_dir / "factorio-current.log"

    def client_log_path(self) -> Path:
        return self.client_dir / "factorio-current.log"

    def script_output(self, role: str = "client") -> Path:
        return (self.client_dir if role == "client" else self.server_dir) / "script-output"

    def server_log(self, n: int = 60) -> str:
        return _tail(self.server_log_path(), n)

    def client_log(self, n: int = 60) -> str:
        return _tail(self.client_log_path(), n)

    # -- setup --

    def _password(self) -> str:
        if not self.password_file.exists():
            self.password_file.write_text(secrets.token_hex(16))
            self.password_file.chmod(0o600)
        return self.password_file.read_text().strip()

    def prepare(self) -> None:
        # server_dir / "saves": game.server_save (ap_save) fails when write-data has no saves dir
        for d in (self.base, self.mods, self.save.parent, self.server_dir, self.client_dir,
                  self.server_dir / "saves"):
            d.mkdir(parents=True, exist_ok=True)
        for role, wd in (("server", self.server_dir), ("client", self.client_dir)):
            self._config(role).write_text(
                "; written by ingame/harness.py\n"
                "[path]\n"
                "read-data=__PATH__system-read-data__\n"
                f"write-data={wd}\n"
                "\n[other]\n"
                "check-updates=false\n"
                "enable-new-mods=false\n")
        for name in self.dev_mods:
            link = self.mods / name
            target = REPO / "mod" / name
            if link.is_symlink() and link.resolve() != target.resolve():
                link.unlink()
            if not link.exists():
                link.symlink_to(target)
        mod_list = {"mods": [{"name": m, "enabled": True} for m in BUILTIN_MODS + self.dev_mods]}
        (self.mods / "mod-list.json").write_text(json.dumps(mod_list, indent=2) + "\n")
        # The client's name on the server; no factorio.com login is needed (verification off).
        pdata = self.client_dir / "player-data.json"
        data = json.loads(pdata.read_text()) if pdata.exists() else {}
        data["service-username"] = TEST_PLAYER
        pdata.write_text(json.dumps(data, indent=2) + "\n")

    def create_map(self) -> None:
        if self.save.exists():
            self.save.unlink()
        cmd = [str(self.factorio), "--config", str(self._config("server")),
               "--mod-directory", str(self.mods), "--create", str(self.save),
               "--map-gen-seed", str(self.seed), "--disable-audio"]
        if self.map_gen_settings is not None:
            cmd += ["--map-gen-settings", str(self.map_gen_settings)]
        with open(self._stdout("create"), "w") as out:
            r = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, timeout=300)
        if r.returncode != 0 or not self.save.exists():
            raise HarnessError(f"map creation failed (exit {r.returncode}):\n"
                               f"{_tail(self._stdout('create'))}")

    # -- processes --

    def _alive_pid(self, role: str) -> int | None:
        """The recorded PID if it is still our process (its command names our config file)."""
        pf = self._pidfile(role)
        if not pf.exists():
            return None
        try:
            pid = int(pf.read_text().strip())
        except ValueError:
            return None
        cmd = _pid_command(pid)
        if cmd is None or str(self._config(role)) not in cmd:
            return None
        return pid

    def _spawn(self, role: str, args: list[str]) -> int:
        binary = self.client_bin if role == "client" else self.factorio
        cmd = [str(binary), "--config", str(self._config(role)),
               "--mod-directory", str(self.mods), *args]
        out = open(self._stdout(role), "w")
        proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        out.close()
        self._pidfile(role).write_text(f"{proc.pid}\n")
        return proc.pid

    def saved_game(self, name: str) -> Path:
        """A save the server wrote (ap_save checkpoints: <server write-data>/saves/<name>.zip)."""
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise HarnessError(f"bad save name {name!r}")
        path = self.server_dir / "saves" / (name if name.endswith(".zip") else f"{name}.zip")
        if not path.is_file():
            raise HarnessError(f"no save {path}")
        return path

    def start(self, *, fresh_map: bool = True, client: bool = False,
              save: str | None = None) -> dict:
        """Start the server, wait until RCON answers and spawn the test character (dev_character).
        With client=True also start the graphical test client and wait for the test player to be
        connected with a character (needs a non-Steam client binary, see CLIENT_BIN). With
        save=<name> the server starts from that save in its own saves dir (a checkpoint the
        companion wrote with ap_save) instead of the test map; the map is left as it is."""
        if self._alive_pid("server") or self._alive_pid("client"):
            raise HarnessError("harness already running; stop it first")
        if client and "steamapps" in str(self.client_bin):
            # Started directly, the Steam copy asks Steam to relaunch it (steam://run/427520 with
            # our args) and exits; Steam would start an untracked copy whenever the player's game
            # is not running. So never start the Steam binary as the client.
            raise HarnessError("the test client needs a non-Steam Factorio binary; set "
                               "AUTOPILOT_FACTORIO_CLIENT_BIN (see ingame/README.md)")
        t0 = time.monotonic()
        try:
            return self._start(t0, fresh_map, client, save)
        except BaseException:
            self.stop()  # leave nothing running; logs stay for inspection
            raise

    def _start(self, t0: float, fresh_map: bool, client: bool, save: str | None = None) -> dict:
        self.prepare()
        start_file = self.save
        if save is not None:
            # a copy: the server writes its save on exit, and the checkpoint stays as it was
            start_file = self.save.parent / "from-save.zip"
            shutil.copyfile(self.saved_game(save), start_file)
        elif fresh_map or not self.save.exists():
            self.create_map()
        self._spawn("server", [
            "--start-server", str(start_file),
            "--server-settings", str(INGAME_SRC / "server-settings.json"),
            "--bind", f"127.0.0.1:{self.game_port}",
            "--rcon-bind", f"{RCON_HOST}:{self.rcon_port}",
            "--rcon-password", self._password(),
            "--disable-audio",
        ])
        self.wait_server()
        t_server = time.monotonic() - t0
        result = {"server_ready_s": round(t_server, 1)}
        if not self.devtools:
            return result
        ch = self.rcon("dev_character")
        if not ch.get("ok"):
            raise HarnessError(f"dev_character failed: {ch}")
        result["test_character"] = ch["character"]
        if client:
            self._spawn("client", [
                "--mp-connect", f"127.0.0.1:{self.game_port}",
                "--disable-audio", "--window-size", "1280x720",
                "--graphics-quality", "medium", "--video-memory-usage", "low",
                "--nogamepad",
            ])
            self.wait_client()
            result["client_ready_s"] = round(time.monotonic() - t0, 1)
        return result

    def stop(self) -> dict:
        stopped = {}
        for role, sig, grace in (("client", signal.SIGTERM, 15), ("server", signal.SIGINT, 30)):
            pid = self._alive_pid(role)
            if pid is None:
                self._pidfile(role).unlink(missing_ok=True)
                continue
            os.kill(pid, sig)
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and _pid_command(pid) is not None:
                time.sleep(0.25)
            if _pid_command(pid) is not None:
                os.kill(pid, signal.SIGKILL)
                time.sleep(0.5)
                stopped[role] = f"{pid} (killed)"
            else:
                stopped[role] = str(pid)
            self._pidfile(role).unlink(missing_ok=True)
        return stopped

    def status(self) -> dict:
        st = {"server_pid": self._alive_pid("server"), "client_pid": self._alive_pid("client")}
        if st["server_pid"]:
            try:
                st["ping"] = self.rcon("dev_ping" if self.devtools else "ap_poll")
            except (HarnessError, RconError) as e:
                st["ping_error"] = str(e)
        return st

    # -- RCON --

    def rcon_raw(self, line: str, timeout_s: float = 10.0) -> str:
        async def go() -> str:
            c = RconClient(RCON_HOST, self.rcon_port, self._password(), timeout_s=timeout_s)
            try:
                return await c.command(line)
            finally:
                await c.close()
        return asyncio.run(go())

    def rcon(self, cmd: str, args: dict | None = None, timeout_s: float = 10.0) -> dict:
        line = f"/{cmd}" + (f" {json.dumps(args)}" if args is not None else "")
        text = self.rcon_raw(line, timeout_s).strip()
        try:
            return json.loads(text.splitlines()[-1]) if text else {}
        except json.JSONDecodeError as e:
            raise HarnessError(f"non-JSON reply to {line!r}: {text!r}") from e

    # -- readiness --

    def _check_alive(self, role: str) -> None:
        if self._alive_pid(role) is None:
            log = self.server_log_path() if role == "server" else self.client_log_path()
            hint = ""
            if "Steam requires game restart" in _tail(self._stdout(role)):
                hint = (" The Steam copy of Factorio hands a directly started client over to Steam, "
                        "which does not start a second copy; set AUTOPILOT_FACTORIO_CLIENT_BIN to a "
                        "standalone build or run server-only.")
            raise HarnessError(f"{role} process exited.{hint}\n--- {self._stdout(role)} ---\n"
                               f"{_tail(self._stdout(role))}\n--- {log} ---\n{_tail(log)}")

    def wait_server(self, timeout_s: float = SERVER_READY_TIMEOUT_S) -> dict:
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            self._check_alive("server")
            try:
                r = self.rcon("dev_ping" if self.devtools else "ap_poll", timeout_s=5)
                if r.get("ok"):
                    return r
                last = str(r)
            except (RconError, HarnessError, OSError) as e:
                last = str(e)
            time.sleep(1)
        raise HarnessError(f"server not answering dev_ping after {timeout_s}s ({last}).\n"
                           f"--- server log ---\n{self.server_log()}")

    def test_player(self, ping: dict | None = None) -> dict | None:
        ping = ping or self.rcon("dev_ping")
        players = ping.get("players") or []
        if isinstance(players, dict):  # empty Lua table serialises as {}
            players = list(players.values())
        for p in players:
            if p.get("name") == TEST_PLAYER and p.get("connected"):
                return p
        return None

    def wait_client(self, timeout_s: float = CLIENT_READY_TIMEOUT_S) -> dict:
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            self._check_alive("client")
            try:
                p = self.test_player()
                if p and p.get("character"):
                    return p
                last = f"test player: {p}"
            except (RconError, HarnessError, OSError) as e:
                last = str(e)
            time.sleep(1)
        raise HarnessError(f"test player {TEST_PLAYER!r} not connected with a character after "
                           f"{timeout_s}s ({last}).\n--- client log ---\n{self.client_log()}\n"
                           f"--- server log ---\n{self.server_log(20)}")

    # -- screenshots --

    def screenshot(self, name: str = "shot", *, zoom: float | None = None,
                   position: dict | None = None, resolution: dict | None = None,
                   timeout_s: float = SCREENSHOT_TIMEOUT_S) -> Path:
        """Ask the test client to render a screenshot; return its path once fully written.
        Needs the test client: a headless server renders nothing (take_screenshot is a no-op)."""
        if self._alive_pid("client") is None:
            raise HarnessError("no test client running; screenshots need it (start with client)")
        rel = f"screenshots/{name}-{int(time.time() * 1000)}.png"
        path = self.script_output("client") / rel
        args: dict = {"path": rel, "player": TEST_PLAYER}
        if zoom is not None:
            args["zoom"] = zoom
        if position is not None:
            args["position"] = position
        if resolution is not None:
            args["resolution"] = resolution
        r = self.rcon("dev_screenshot", args)
        if not r.get("ok"):
            raise HarnessError(f"dev_screenshot failed: {r}")
        deadline = time.monotonic() + timeout_s
        last_size = -1
        while time.monotonic() < deadline:
            if path.exists():
                size = path.stat().st_size
                if size > 0 and size == last_size:
                    return path
                last_size = size
            time.sleep(0.25)
        raise HarnessError(f"screenshot {path} not written after {timeout_s}s.\n"
                           f"--- client log ---\n{self.client_log(20)}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="harness.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--keep-map", action="store_true", help="reuse the existing save")
    s.add_argument("--seed", type=int, default=MAP_SEED,
                   help=f"map seed for a fresh map (default {MAP_SEED})")
    s.add_argument("--client", action="store_true",
                   help="also start the graphical test client (needs a non-Steam binary)")
    s.add_argument("--save", help="start from this save in the server's saves dir (a checkpoint, "
                   "autopilot-<run>-<n>) instead of the test map")
    sub.add_parser("stop")
    sub.add_parser("status")
    lg = sub.add_parser("logs")
    lg.add_argument("which", nargs="?", choices=["server", "client"], default="server")
    lg.add_argument("-n", type=int, default=60)
    sc = sub.add_parser("screenshot")
    sc.add_argument("name", nargs="?", default="shot")
    rc = sub.add_parser("rcon")
    rc.add_argument("command")
    rc.add_argument("json", nargs="?")
    a = ap.parse_args(argv)
    h = Harness(seed=getattr(a, "seed", MAP_SEED))
    try:
        if a.cmd == "start":
            r = h.start(fresh_map=not a.keep_map, client=a.client, save=a.save)
            print(json.dumps(r))
        elif a.cmd == "stop":
            print(json.dumps(h.stop()))
        elif a.cmd == "status":
            print(json.dumps(h.status(), indent=2))
        elif a.cmd == "logs":
            print(h.server_log(a.n) if a.which == "server" else h.client_log(a.n))
        elif a.cmd == "screenshot":
            print(h.screenshot(a.name))
        elif a.cmd == "rcon":
            print(h.rcon_raw(f"/{a.command}" + (f" {a.json}" if a.json else "")).strip())
    except HarnessError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

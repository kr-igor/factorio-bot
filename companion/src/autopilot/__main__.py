"""`python -m autopilot`: run the companion daemon.
`python -m autopilot resume <run> [--max-tool-calls N] [--max-wall-s S] [--max-game-ticks T]
[--max-game-min M]`: resume a suspended or capped run (a run directory name or the mod's run id),
raising (or setting; 0: removing) its caps first, then carry on as the daemon. A run stopped at
a cap must be given a higher one.
`python -m autopilot usage <run_dir>`: print a run's tokens and approximate API price per session
and in total (from its usage.json and timeline)."""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from autopilot.config import Settings
from autopilot.daemon import Daemon, ResumeError


async def _main(resume: str | None, raise_caps: dict | None = None) -> None:
    daemon = Daemon(Settings.from_env(), resume=resume, raise_caps=raise_caps)
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, lambda: task.cancel())  # Ctrl-C is asyncio.run's own
    await daemon.run_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m autopilot",
                                     description="Factorio Autopilot companion")
    sub = parser.add_subparsers(dest="command")
    p_resume = sub.add_parser("resume", help="resume a suspended run, then keep running")
    p_resume.add_argument("run", help="run directory name or the mod's run id")
    p_resume.add_argument("--max-tool-calls", type=int, help="the run's tool-call cap (0: none)")
    p_resume.add_argument("--max-wall-s", type=float, help="the run's wall-time cap in seconds, "
                          "all its sessions together (0: none)")
    p_resume.add_argument("--max-game-ticks", type=int,
                          help="the run's game-time cap in ticks from its start (0: none)")
    p_resume.add_argument("--max-game-min", type=float,
                          help="the same in game minutes (3600 ticks each)")
    p_usage = sub.add_parser("usage", help="print a run's token usage and approximate price")
    p_usage.add_argument("run_dir", help="the run directory (or its name under the runs dir)")
    p_spm = sub.add_parser("spm", help="print a run's SPM timeline and when 60/300/600 SPM was reached")
    p_spm.add_argument("run_dir", help="the run directory (or its name under the runs dir)")
    args = parser.parse_args(argv)
    if args.command == "spm":
        from pathlib import Path

        from autopilot import spm as spm_mod
        path = Path(args.run_dir)
        if not path.is_dir():
            path = Settings.from_env().runs_dir / args.run_dir
        try:
            print(spm_mod.report(path))
        except FileNotFoundError as e:
            print(e, file=sys.stderr)
            return 1
        return 0
    if args.command == "usage":
        from pathlib import Path

        from autopilot import usage
        path = Path(args.run_dir)
        if not path.is_dir():
            path = Settings.from_env().runs_dir / args.run_dir
        try:
            print(usage.report(path))
        except FileNotFoundError as e:
            print(e, file=sys.stderr)
            return 1
        return 0
    caps: dict = {}
    if args.command == "resume":
        for key in ("max_tool_calls", "max_wall_s", "max_game_ticks"):
            if getattr(args, key) is not None:
                caps[key] = getattr(args, key)
        if args.max_game_min is not None:
            caps["max_game_ticks"] = int(args.max_game_min * 3600)
        if any(v < 0 for v in caps.values()):
            parser.error("caps must be >= 0")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(_main(args.run if args.command == "resume" else None, caps))
    except (KeyboardInterrupt, asyncio.CancelledError):  # Ctrl-C / SIGTERM: daemon shut down
        pass
    except (ResumeError, FileNotFoundError) as e:
        logging.getLogger("autopilot").error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""`python -m autopilot`: run the companion daemon.
`python -m autopilot resume <run>`: resume a suspended run (a run directory name or the mod's
run id), then carry on as the daemon."""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from autopilot.config import Settings
from autopilot.daemon import Daemon, ResumeError


async def _main(resume: str | None) -> None:
    daemon = Daemon(Settings.from_env(), resume=resume)
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, lambda: task.cancel())  # Ctrl-C is asyncio.run's own
    await daemon.run_forever()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m autopilot",
                                     description="claude-autopilot companion")
    sub = parser.add_subparsers(dest="command")
    p_resume = sub.add_parser("resume", help="resume a suspended run, then keep running")
    p_resume.add_argument("run", help="run directory name or the mod's run id")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(_main(args.run if args.command == "resume" else None))
    except (KeyboardInterrupt, asyncio.CancelledError):  # Ctrl-C / SIGTERM: daemon shut down
        pass
    except (ResumeError, FileNotFoundError) as e:
        logging.getLogger("autopilot").error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Sandbox entrypoint for predicted-crypto-race-01 (Python 3.13, stdlib only).

The make.fun sandbox is network-isolated with env_secrets disabled. This
program only copies PREDICTED.json from the repository root (/bot) to
/output/PREDICTED.json, byte for byte. The live trading bot that races on
predicted.gg lives in python/bot.py and runs on the entrant's own machine.
Rebuilt fresh in this session from the prior HANDOFF so the build
transcript covers every counted file in the repository.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

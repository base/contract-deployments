#!/usr/bin/env python3
from pathlib import Path
import sys

_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from scripts.ops.active_tasks import *  # noqa: F401, F403
from scripts.ops.active_tasks import main

if __name__ == "__main__":
    sys.exit(main())

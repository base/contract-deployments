#!/usr/bin/env python3
from pathlib import Path
import sys

_REPO = str(Path(__file__).resolve().parents[1])
if sys.path[:1] != [_REPO]:
    sys.path.insert(0, _REPO)

from scripts.ops.active_tasks import main

if __name__ == "__main__":
    sys.exit(main())

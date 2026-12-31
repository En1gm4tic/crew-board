"""Isolated entry point for the owner's optional bundled sync package only."""

import sys
from pathlib import Path

if __name__ == "__main__":
    if not (sys.flags.isolated and sys.flags.no_site):
        raise SystemExit(2)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sync.refresh import main

    raise SystemExit(main())

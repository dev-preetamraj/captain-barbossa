"""Run Captain Barbossa with python -m captain_barbossa."""

import sys

# Native hooks fire per event; the CLI import dominates their cost.
if sys.argv[1:2] == ["hook"]:
    if len(sys.argv) > 2 and sys.argv[2].rpartition("/")[2] == "captain.jsonl":
        from .lifecycle.captain_hook import run

        run(sys.argv[2:])
    else:
        from .coordination import events

        events.append_event(sys.argv[2:])
    raise SystemExit(0)

from .cli import main

raise SystemExit(main())

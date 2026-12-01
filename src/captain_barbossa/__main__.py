"""Run Captain Barbossa with python -m captain_barbossa."""

import sys

# Native hooks fire per event; the CLI import dominates their cost.
if sys.argv[1:2] == ["hook"]:
    from .coordination import events

    events.append_event(sys.argv[2:])
    raise SystemExit(0)

from .cli import main

raise SystemExit(main())

"""Read-only native-history recovery audit; never invoke cleanup or native deletion.

Usage: uv run --locked python tests/native_history_audit.py STATE_ROOT
"""

import collections
import json
import sys
from pathlib import Path

from captain_barbossa import lifetime
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.native import codex_history, native_history
from captain_barbossa.native.history_manifest import read_manifest


def audit(root):
    totals, verdicts, active, policies, identities = (collections.Counter() for _ in range(5))
    inventories = {}
    for path in sorted(root.glob("*/sessions/*/native-history/*.json")):
        record = read_manifest(path)
        provider, reason = record["provider"], record["reason"]
        totals[(provider, record["state"], reason)] += 1
        if record["state"] == "complete" and reason != "native-no-history":
            continue
        try:
            native_history._validate(record)
            directory = path.parent.parent
            meta = json.loads((directory / "session.json").read_text())
            session = Session(directory, meta)
            launch = lifetime.read(session, record["incarnation_id"])
            if reason == "native-no-history":
                argv = launch["argv"]
                verified = record["background"] and (
                    provider == "codex"
                    and argv[1:2] == ["exec"]
                    and "--ephemeral" in argv[2:-1]
                    or provider == "pi"
                    and "--no-session" in argv[1:-1]
                )
                policies[(provider, "verified" if verified else "unverified")] += 1
                continue
            current = meta.get("crew", {}).get(record["crew_id"], {})
            current_active = (
                current.get("incarnation_id") == record["incarnation_id"]
                and current.get("status") != "dismissed"
            )
            verdict = lifetime.check(
                session,
                record["incarnation_id"],
                crew_id=record["crew_id"],
                incarnation_id=record["incarnation_id"],
                root=record["execution_root"],
                worktree=record["worktree_id"] or None,
                closure=False,
                scope="native",
                require_revoked=False,
            )
            if current_active and (launch["state"] == "prepared" or not verdict.ok):
                active[(provider, reason, verdict.reason)] += 1
                continue
            verdicts[(provider, reason, verdict.ok, verdict.reason)] += 1
            if provider == "codex" and verdict.ok:
                events = codex_history.crew_events(record)
                started = codex_history.protocol_start(session, record)
                for event in [*events, *([started] if started else [])]:
                    native_history._observe(record, event)
                if record["native_root"] not in inventories:
                    inventories[record["native_root"]] = codex_history.inventory(record)
                rollouts, skipped = inventories[record["native_root"]]
                codex_history.recover(
                    record, launch if record["observed"] or not skipped else {}, events, rollouts
                )
                identities[(reason, "owned" if record["observed"] else "unobserved", skipped)] += 1
        except Exception as error:
            verdicts[(provider, reason, False, str(error))] += 1
    for label, counter in (
        ("manifests", totals),
        ("eligible writer verdicts", verdicts),
        ("live, unproven or prepared roster entries skipped", active),
        ("no-history launch policies", policies),
        ("codex identity recovery", identities),
    ):
        print(label)
        for key, count in sorted(counter.items()):
            print(f"  {count}: {key}")


if __name__ == "__main__":
    audit(Path(sys.argv[1]))

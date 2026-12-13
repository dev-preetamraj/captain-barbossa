"""Workspace pane discovery, and the slot a crew takes in a declared tab shape."""

import contextlib
import sys
from dataclasses import dataclass

from ..coordination.crew import Crew
from ..foundation import config, crew_server, hosts, runtime
from ..foundation.runtime import HERDR_ERRORS, CaptainError
from ..foundation.store import read_json
from ..native.models import PROVIDERS, chosen_model
from .dashboard import renest_dashboard
from .layout import (
    HERDR_DIRECTIONS,
    RESIZE_RATIO_BOUNDS,
    SHRINK_DIRECTIONS,
    even_shares,
    next_slot,
    re_even,
    shape,
    split_for,
)
from .prompts import PLACEMENTS, choose


@dataclass(frozen=True)
class Spot:
    """Where a crew opens. A None pane with a reason means a new tab."""

    direction: str | None = None
    pane: str | None = None
    tab: str | None = None
    reason: str | None = None
    column: int | None = None
    row: int | None = None
    chain: tuple = ()


@dataclass(frozen=True)
class Recruitment:
    """Every recruitment input, resolved once; sources says where each one came from."""

    agent: str
    placement: str
    spot: Spot
    model: str
    sources: dict
    workspace: str
    endpoint: dict | None = None


def crew_agent(flag, directory):
    """(agent, source): --agent, then [crew] agent, then the captain's own CLI.

    Only a session with no captain.json and no setting is left to ask.
    """
    if flag:
        return flag, "--agent"
    wanted = config.text("crew", "agent")
    if wanted:
        where = config.source("crew", "agent") or "defaults.toml"
        if wanted not in PROVIDERS:
            raise CaptainError(
                f"[crew] agent is '{wanted}', not one of {', '.join(PROVIDERS)}. Fix it in {where}."
            )
        return wanted, f"[crew] agent from {where}"
    path = directory / "captain.json"
    provider = read_json(path).get("provider") if path.exists() else None
    if provider in PROVIDERS:
        return provider, "captain.json (the captain's CLI)"
    chosen = choose(None, PROVIDERS, "Choose your crew agent", "--agent", setting="[crew] agent")
    return chosen, "asked"


def launch_choices(args, directory):
    """(agent, model, sources) for any crew, resolved apart from where it opens."""
    agent, agent_source = crew_agent(args.crew_agent, directory)
    model, model_source = chosen_model(agent, args.model, "crew", "model")
    return agent, model, {"agent": agent_source, "model": model_source}


def crew_placement(args):
    """(pane|tab|auto, source): --placement, then split flags imply a pane, then the setting.

    auto is a pane in the next declared slot, or a new tab once every slot is taken.
    """
    if args.placement:
        return args.placement, "--placement"
    if args.direction or args.split_pane:
        return "pane", "--direction/--split-pane"
    wanted = config.text("crew", "placement")
    if not wanted:
        return "auto", "built-in default"
    where = config.source("crew", "placement") or "defaults.toml"
    if wanted not in (*PLACEMENTS, "auto"):
        raise CaptainError(
            f"[crew] placement is '{wanted}', not pane, tab or auto. Fix it in {where}."
        )
    return wanted, f"[crew] placement from {where}"


class Placement:
    """The captain's origin and this session's roster, which is all a slot needs."""

    def __init__(self, pane, current, dashboard=None):
        self.pane = pane
        self.dashboard = dashboard
        self.directory = current.directory
        self._panel = None
        self.active = [
            crew.record
            for crew in Crew.members(current)
            if not crew.is_dismissed and not crew.record.get("herdr")
        ]
        self.crew_tabs = []
        self.verified = set()
        for crew in self.active:
            if crew.get("tab") and crew["tab"] not in self.crew_tabs:
                self.crew_tabs.append(crew["tab"])

    def unmapped(self, tab):
        """Whether tab holds a crew recruited before slots were recorded at all.

        Such a record predates this version, so its column is not None but missing, and
        the grid would read the tab as empty and split the captain's pane over live crew.
        A crew placed by hand is a None column, which is a slot the grid knows to skip.
        """
        return any(
            "column" not in crew
            for crew in self.active
            if crew.get("tab") == tab and crew.get("pane")
        )

    def occupancy(self, tab):
        """({column: crew in it}, {column: panes oldest first}) for one tab, from the roster.

        A crew placed by hand holds no column, so it is counted nowhere and split never:
        one hand placement would otherwise shift every slot after it.
        """
        rows = {}
        for crew in self.active:
            if crew.get("tab") != tab or not crew.get("pane"):
                continue
            if isinstance(crew.get("column"), int) and isinstance(crew.get("row"), int):
                rows.setdefault(crew["column"], []).append((crew["row"], crew["pane"]))
        # Ordered by the row each crew was given, not by roster position: arrival runs
        # down a column, so the lowest row is its top pane whatever order the file lists.
        panes = {column: [pane for _, pane in sorted(members)] for column, members in rows.items()}
        return {column: len(members) for column, members in panes.items()}, panes

    def workspace_panes(self):
        """List workspace panes grouped by tab: {tab_id: (tab name, {pane_id: label})}."""
        workspace = self.pane["workspace_id"]
        tabs = runtime.herdr("tab", "list", "--workspace", workspace).get("tabs")
        listed = runtime.herdr("pane", "list", "--workspace", workspace).get("panes")
        if not isinstance(tabs, list) or not isinstance(listed, list):
            raise CaptainError("Herdr returned no tab or pane list for this workspace.")
        names = {}
        for tab in tabs:
            if isinstance(tab, dict) and isinstance(tab.get("tab_id"), str):
                number = tab.get("number")
                names[tab["tab_id"]] = tab.get("label") or (
                    f"Tab {number}" if number is not None else tab["tab_id"]
                )
        groups = {}
        for entry in listed:
            if not isinstance(entry, dict):
                continue
            pane_id, tab_id = entry.get("pane_id"), entry.get("tab_id")
            if not (isinstance(pane_id, str) and pane_id and isinstance(tab_id, str) and tab_id):
                continue
            if pane_id == self.dashboard:
                continue
            title = entry.get("label") or entry.get("terminal_title_stripped") or pane_id
            if pane_id == self.pane["pane_id"]:
                title += " (captain)"
            groups.setdefault(tab_id, (names.get(tab_id, tab_id), {}))[1][pane_id] = title
        if not groups:
            raise CaptainError("Herdr listed no panes in this workspace.")
        return groups

    @property
    def panel(self):
        """Whether this launch runs the side panel; read once, on first use."""
        if self._panel is None:
            self._panel = crew_server.panel_launch(self.directory)
        return self._panel

    def tab_order(self):
        """The captain's tab, then this session's crew tabs in recruitment order."""
        captain_tab = self.pane["tab_id"]
        crew_tabs = [tab for tab in self.crew_tabs if tab != captain_tab]
        if self.panel:
            return crew_tabs
        return [captain_tab, *crew_tabs]

    def column_stack(self, panes, column, captain):
        """One column's panes top to bottom. The captain is its own column's top pane,
        and on its own tab column 1 holds nothing else (docs/placement.md, "Column 1 of the captain's tab").
        """
        stack = list(panes.get(column) or ())
        return [self.pane["pane_id"], *stack] if column == 1 and captain else stack

    def column_tops(self, panes, captain):
        """The top pane of every open column, left to right: the row a column joins."""
        return [
            self.column_stack(panes, column, captain)[0]
            for column in sorted({*panes, *((1,) if captain else ())})
        ]

    def resize(self, source, towards, amount):
        """Move one split. Herdr reports a refusal in the result, not by failing, so a
        ratio it would not reach has to be raised here; what it costs is the caller's.
        """
        result = runtime.herdr(
            "pane",
            "resize",
            "--pane",
            source,
            "--direction",
            towards,
            "--amount",
            f"{amount:.4f}",
        )
        if not result.get("resize", {}).get("changed"):
            raise CaptainError(f"Herdr would not resize pane {source} to even out this tab.")

    def even_chain(self, chain, direction):
        """Bring a chain of panes to whole-column shares within one of each other.

        Herdr rounds every nested split to whole cells, so shares are measured from the
        live layout and each split is moved by the cells it is short, left to right.
        """
        if not RESIZE_RATIO_BOUNDS[0] <= 1 / len(chain) <= RESIZE_RATIO_BOUNDS[1]:
            raise CaptainError(
                f"Herdr cannot size {len(chain)} panes evenly in one tab: the smallest share "
                f"is outside its resizable range {RESIZE_RATIO_BOUNDS[0]:.2f}-"
                f"{RESIZE_RATIO_BOUNDS[1]:.2f}."
            )
        axis = "width" if direction == "vertical" else "height"
        shares = None
        for index, pane in enumerate(chain[:-1]):
            try:
                panes = runtime.herdr("pane", "layout", "--pane", chain[0])["layout"]["panes"]
                sizes = {entry["pane_id"]: entry["rect"][axis] for entry in panes}
                if shares is None:
                    shares = even_shares(sum(sizes[member] for member in chain), len(chain))
                span = sum(sizes[member] for member in chain[index:])
                gap = shares[index] - sizes[pane]
            except (KeyError, TypeError) as exc:
                raise CaptainError(
                    "Herdr returned a pane layout this tab cannot be evened from."
                ) from exc
            if gap:
                # Aim a quarter cell past the share so floor and round both land on it.
                cells = gap + 0.25
                towards = (HERDR_DIRECTIONS if cells > 0 else SHRINK_DIRECTIONS)[direction]
                self.resize(pane, towards, abs(cells) / span)

    def even_new_pane(self, spot, new_pane):
        """Even the chain a recruit just joined; the pane exists, so nothing is undone."""
        if not spot.chain:
            return
        chain = list(spot.chain)
        chain.insert(chain.index(spot.pane) + 1, new_pane)
        self.even_chain(chain, spot.direction)

    def even_after_close(self, record):
        """(pane, Herdr direction, grow amount) that brings the chain a dismissed crew's
        pane leaves back to even shares. Read before the pane closes, applied after.

        The chain is the crew's column when the column outlives it, and the row of column
        tops when its pane was the column's last, since Herdr then hands the whole column
        to a sibling. A crew placed by hand holds no slot, so nothing in the grid moved.
        """
        tab, column = record.get("tab"), record.get("column")
        if not record.get("pane") or not tab or not isinstance(column, int):
            return []
        captain = tab == self.pane["tab_id"]
        _, panes = self.occupancy(tab)
        stack = self.column_stack(panes, column, captain)
        if len(stack) > 1:
            chain, direction = stack, "horizontal"
        else:
            chain, direction = self.column_tops(panes, captain), "vertical"
        if record["pane"] not in chain:
            return []
        survivors = [pane for pane in chain if pane != record["pane"]]
        position = chain.index(record["pane"]) + 1
        # A dismissal is a recruit run backwards: Herdr hands the gap to the panes after
        # the closed one, so only the ones before it are left short.
        return [
            (pane, HERDR_DIRECTIONS[direction], amount)
            for pane, amount in re_even(survivors)[: position - 1]
        ]

    def grid_spot(self, direction=None):
        """The first free slot in the declared shapes, or a new tab when all are full.

        Ignore vanished roster panes; the Spot carries the live chain to even once
        even_new_pane has created the pane.
        """
        groups = self.workspace_panes()
        self.active = [
            crew
            for crew in self.active
            if crew.get("pane") in groups.get(crew.get("tab"), (None, {}))[1]
        ]
        captain_tab = self.pane["tab_id"]
        for tab in self.tab_order():
            if tab not in groups or self.unmapped(tab):
                continue
            captain = tab == captain_tab
            columns = shape("captain_tab" if captain else "crew_tab")
            counts, panes = self.occupancy(tab)
            slot = next_slot(columns, counts, captain)
            if slot is None:
                continue
            pane, implied = split_for(slot, panes, self.pane["pane_id"])
            chosen = direction or implied
            column, row = slot
            chain = ()
            if chosen == implied:
                chain = tuple(
                    self.column_tops(panes, captain)
                    if chosen == "vertical"
                    else self.column_stack(panes, column, captain)
                )
                if pane not in chain:
                    chain = ()
            return Spot(
                chosen,
                pane,
                tab,
                f"split {pane} {chosen} ({HERDR_DIRECTIONS[chosen]}); "
                f"column {column} row {row} of {list(columns)}",
                column,
                row,
                chain,
            )
        return Spot(
            reason="new tab; every slot in this session's tabs is taken or unmapped",
            column=1,
            row=1,
        )

    def terminal_matches(self, record):
        """Whether the record's pane still hosts the terminal the crew was recruited into."""
        key = (record["pane"], record.get("terminal_id"))
        if key not in self.verified and key[1]:
            try:
                actual = runtime.herdr("pane", "get", key[0]).get("pane", {})
            except HERDR_ERRORS:
                return False
            if actual.get("terminal_id") == key[1]:
                self.verified.add(key)
        return key in self.verified

    def mapped_tabs(self):
        """Keep unknown tabs untouched and relabel splits Herdr has collapsed."""
        groups = self.workspace_panes()
        self.active = [
            crew
            for crew in self.active
            if crew.get("pane") in groups.get(crew.get("tab"), (None, {}))[1]
        ]
        tabs = []
        for tab in self.tab_order():
            if tab not in groups:
                continue
            live = groups[tab][1]
            records = [
                crew for crew in self.active if crew.get("tab") == tab and crew.get("pane") in live
            ]
            if any(
                crew.get("execution") == "background"
                or type(crew.get("column")) is not int
                or type(crew.get("row")) is not int
                for crew in records
            ):
                continue
            known = {crew["pane"] for crew in records}
            if tab == self.pane["tab_id"]:
                known.add(self.pane["pane_id"])
            if set(live) - known:
                continue
            if not all(self.terminal_matches(crew) for crew in records):
                continue
            tabs.append(tab)
            columns = sorted({crew["column"] for crew in records})
            start = 2 if tab == self.pane["tab_id"] else 1
            for column, old in enumerate(columns, start):
                members = sorted(
                    (crew for crew in records if crew["column"] == old),
                    key=lambda crew: crew["row"],
                )
                for row, crew in enumerate(members, 1):
                    crew.update(column=column, row=row)
        return tabs

    def relayout_plan(self, skipped=()):
        """Collapse vanished splits, then fill the first deficit from the last surplus."""
        if not self.active:
            return []
        tabs = self.mapped_tabs()
        records = [crew for crew in self.active if crew.get("tab") in tabs and crew.get("pane")]
        remaining = len(records)
        desired = {}
        for tab in tabs:
            captain = tab == self.pane["tab_id"]
            columns = shape("captain_tab" if captain else "crew_tab")
            counts = {}
            if not captain and remaining:
                counts[1] = 1
                remaining -= 1
            while remaining:
                slot = next_slot(columns, counts, captain)
                if slot is None:
                    break
                counts[slot[0]] = counts.get(slot[0], 0) + 1
                remaining -= 1
            desired[tab] = counts
        for tab in tabs:
            counts, panes = self.occupancy(tab)
            gaps = [
                (column, counts.get(column, 0) + 1)
                for column, count in desired[tab].items()
                if counts.get(column, 0) < count
            ]
            if not gaps:
                continue
            slot = min(gaps, key=lambda slot: (slot[1], slot[0]))
            candidates = [
                crew
                for crew in records
                if crew["pane"] not in skipped
                and crew["row"] > desired[crew["tab"]].get(crew["column"], 0)
            ]
            if not candidates:
                continue
            crew = max(
                candidates, key=lambda crew: (tabs.index(crew["tab"]), crew["column"], crew["row"])
            )
            captain = tab == self.pane["tab_id"]
            target, direction = split_for(slot, panes, self.pane["pane_id"])
            chain = tuple(
                self.column_tops(panes, captain)
                if direction == "vertical"
                else self.column_stack(panes, slot[0], captain)
            )
            chain = tuple(pane for pane in chain if pane != crew["pane"])
            if target not in chain:
                chain = ()
            return [(crew, Spot(direction, target, tab, column=slot[0], row=slot[1], chain=chain))]
        if remaining:
            candidates = [
                crew
                for crew in records
                if crew["pane"] not in skipped
                and crew["row"] > desired[crew["tab"]].get(crew["column"], 0)
            ]
            if candidates:
                crew = max(
                    candidates,
                    key=lambda crew: (tabs.index(crew["tab"]), crew["column"], crew["row"]),
                )
                return [(crew, Spot(column=1, row=1))]
        return []

    def move(self, current, record, spot):
        adjustments = self.even_after_close(record)
        source_tab = record["tab"]
        actual = runtime.herdr("pane", "get", record["pane"]).get("pane", {})
        if not record.get("terminal_id") or actual.get("terminal_id") != record["terminal_id"]:
            raise CaptainError("Crew terminal identity changed before move.")
        if spot.tab is None:
            runtime.herdr("pane", "move", record["pane"], "--new-tab", "--no-focus")
            self.land_in_new_tab(record)
            self.even_after_move(current, record, source_tab, adjustments, spot)
            return
        if source_tab == spot.tab:
            runtime.herdr("pane", "move", record["pane"], "--new-tab", "--no-focus")
            moved = self.land_in_new_tab(record)
            if moved.get("terminal_id") != record["terminal_id"]:
                raise CaptainError("Crew terminal identity not confirmed in temporary tab.")
        runtime.herdr(
            "pane",
            "move",
            record["pane"],
            "--tab",
            spot.tab,
            "--target-pane",
            spot.pane,
            "--split",
            HERDR_DIRECTIONS[spot.direction],
            "--ratio",
            "0.5",
            "--no-focus",
        )
        record.update(
            tab=spot.tab,
            column=spot.column,
            row=spot.row,
            direction=spot.direction,
            split_pane=spot.pane,
        )
        self.even_after_move(current, record, source_tab, adjustments, spot)

    def land_in_new_tab(self, record):
        """Record the tab a moved pane opened, from pane get or else the workspace listing.

        The record is updated before any identity check so a later relayout still finds it.
        """
        moved = {}
        with contextlib.suppress(*HERDR_ERRORS):
            moved = runtime.herdr("pane", "get", record["pane"]).get("pane", {})
        tab = moved.get("tab_id") or next(
            (tab for tab, (_, live) in self.workspace_panes().items() if record["pane"] in live),
            None,
        )
        if not tab:
            raise CaptainError("Herdr did not identify the new crew tab.")
        record.update(tab=tab, column=1, row=1, direction=None, split_pane=None)
        if tab not in self.crew_tabs:
            self.crew_tabs.append(tab)
        return moved

    def even_after_move(self, current, record, source_tab, adjustments, spot):
        label = Crew.tab_label(current, source_tab) if source_tab != self.pane["tab_id"] else None
        if label:
            try:
                runtime.herdr("tab", "rename", source_tab, label)
            except HERDR_ERRORS as exc:
                print(f"Could not relabel source tab: {exc}", file=sys.stderr)
        for source, direction, amount in adjustments:
            try:
                self.resize(source, direction, amount)
            except HERDR_ERRORS as exc:
                print(f"Could not even source tab: {exc}", file=sys.stderr)
        try:
            if self.dashboard and spot.tab == self.pane["tab_id"]:
                renest_dashboard(self.dashboard, self.pane)
            self.even_new_pane(spot, record["pane"])
        except HERDR_ERRORS as exc:
            print(f"Could not even destination tab: {exc}", file=sys.stderr)

    def relayout(self, current):
        """Attempt each crew at most once, replanning against each completed move."""
        skipped = set()
        for _ in range(len(self.active)):
            plan = self.relayout_plan(skipped)
            if not plan:
                return
            record, spot = plan[0]
            skipped.add(record["pane"])
            try:
                self.move(current, record, spot)
            except HERDR_ERRORS as exc:
                print(f"Could not move pane {record['pane']}: {exc}", file=sys.stderr)
        if self.active:
            self.mapped_tabs()

    def auto_split(self, direction=None, target=None, tab_id=None):
        """Where the next crew opens, from the roster alone; no pane is ever measured."""
        if target:
            # A pane named by hand is outside the shape, so it takes no slot and the
            # grid never splits it again. Beside it unless the flag says otherwise.
            chosen = direction or "vertical"
            spot = Spot(
                chosen,
                target,
                tab_id or self.pane["tab_id"],
                f"split {target} {chosen} ({HERDR_DIRECTIONS[chosen]}); pane named by hand",
            )
        else:
            spot = self.grid_spot(direction)
        print(f"Auto placement: {spot.reason}.", file=sys.stderr)
        return spot

    def resolve(self, args, directory):
        """Resolve under crew.lock so placement and routing share the same roster."""
        host, _ = hosts.restore(self.pane)
        if not host.capabilities.splits and (
            args.direction not in (None, "auto") or args.split_pane not in (None, "auto")
        ):
            raise CaptainError("Herdr app crew use tabs; splits are not supported yet.")
        agent, model, sources = launch_choices(args, directory)
        if not host.capabilities.splits:
            path = directory / "captain.json"
            launch = read_json(path) if path.exists() else {}
            panel = launch.get("app_panel", {})
            paneless = bool(
                isinstance(panel, dict)
                and panel.get("generation")
                and panel.get("space") == self.pane["workspace_id"]
                and launch.get("host") == self.pane.get("host")
            )
            return Recruitment(
                agent,
                "paneless" if paneless else "tab",
                Spot(),
                model,
                {**sources, "placement": "Herdr app panel" if paneless else "Herdr app tabs"},
                workspace=self.pane["workspace_id"],
            )
        placement, placement_source = crew_placement(args)
        if self.panel:
            server = crew_server.recruitable(directory)
            if not server:
                raise CaptainError("The side panel has no owned crew server; relaunch the captain.")
            if args.direction or args.split_pane:
                raise CaptainError("Panel crew use a detached server; omit split flags.")
            return Recruitment(
                agent,
                "tab",
                Spot(reason="detached panel crew"),
                model,
                {**sources, "placement": "side panel detached server"},
                workspace=server["workspace"],
                endpoint=server["endpoint"],
            )
        if placement == "tab":
            if args.direction or args.split_pane:
                raise CaptainError("--direction and --split-pane apply only to --placement pane.")
            spot = Spot()
        else:
            spot = self.fixed_split(args.direction, args.split_pane)
            placement = "tab" if spot.pane is None else "pane"
        return Recruitment(
            agent,
            placement,
            spot,
            model,
            {**sources, "placement": placement_source},
            workspace=self.pane["workspace_id"],
        )

    def fixed_split(self, direction, split_pane):
        """A pane Spot with nothing asked: an omitted pane or direction means auto."""
        free = None if direction == "auto" else direction
        if split_pane in (None, "auto"):
            return self.auto_split(free)
        if split_pane == self.pane["pane_id"]:
            tab_id = self.pane["tab_id"]
        else:
            groups = self.workspace_panes()
            tab_id = next((tab for tab, (_, panes) in groups.items() if split_pane in panes), None)
            if tab_id is None:
                listed = ", ".join(pane for _, panes in groups.values() for pane in panes)
                raise CaptainError(
                    f"Pane {split_pane} is not in this workspace (closed or mistyped). "
                    f"Panes: {listed}. Omit --split-pane for the next free slot."
                )
        if free is None:
            return self.auto_split(None, split_pane, tab_id)
        return Spot(free, split_pane, tab_id)

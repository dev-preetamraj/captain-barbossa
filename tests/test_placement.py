"""Crew placement into declared tab shapes, decided from the roster, evened by Herdr."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import questionary

from captain_barbossa import cli, memory
from captain_barbossa.commands import agents
from captain_barbossa.foundation import config, runtime, sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.foundation.sessions import Session
from captain_barbossa.native import pane as panes
from captain_barbossa.native.pane import Pane
from captain_barbossa.workspace import layout
from captain_barbossa.workspace.placement import Placement
from tests.home_isolation import HERDR, SessionCase, pane_transport


def pinned(**keys):
    """Pin config to the shipped defaults plus these [placement] keys."""
    merged = config.merge(config.defaults(), {"placement": keys})
    return patch.object(config, "settings", lambda: merged)


class GridHarness(unittest.TestCase):
    """A roster and matching live workspace the test owns."""

    def setUp(self):
        pane_transport(self)
        self.pane = {"workspace_id": "w1", "tab_id": "captain", "pane_id": "captain"}
        self.meta = {"crew": {}}
        self.tabs = 0
        self.moves = []
        self.failed_moves = set()
        self.failed_gets = set()
        self.live_tabs = {}
        self.closed_tabs = []
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.api = self.enterContext(patch.object(runtime, "herdr", side_effect=self._herdr))

    def _herdr(self, *args, **_):
        panes = [self.pane] + [
            {"pane_id": crew["pane"], "tab_id": self.live_tabs.get(crew["pane"], crew["tab"])}
            for crew in self.meta["crew"].values()
            if crew.get("pane") and crew.get("tab")
        ]
        if args == ("pane", "list", "--workspace", "w1"):
            return {"panes": panes}
        if args == ("tab", "list", "--workspace", "w1"):
            return {"tabs": [{"tab_id": pane["tab_id"]} for pane in panes]}
        if args[:2] == ("pane", "get"):
            if args[2] in self.failed_gets and args[2] in self.live_tabs:
                raise CaptainError("get refused")
            tab = next(pane["tab_id"] for pane in panes if pane["pane_id"] == args[2])
            return {"pane": {"terminal_id": f"terminal-{args[2]}", "tab_id": tab}}
        if args[:2] == ("tab", "rename"):
            return {}
        if args[:2] == ("pane", "move"):
            if args[2] in self.failed_moves:
                raise CaptainError("move refused")
            self.moves.append(args)
            source = next(pane["tab_id"] for pane in panes if pane["pane_id"] == args[2])
            target = (
                f"scratch{len(self.moves)}"
                if "--new-tab" in args
                else args[args.index("--tab") + 1]
            )
            self.live_tabs[args[2]] = target
            if not any(pane["tab_id"] == source and pane["pane_id"] != args[2] for pane in panes):
                self.closed_tabs.append(source)
            return {}
        raise AssertionError(f"placement asked Herdr: {args}")

    def choose(self, direction=None, target="auto"):
        return Placement(self.pane, Session(None, self.meta)).fixed_split(direction, target)

    def recruit(self, direction=None, name=None):
        """Place one crew and record it the way create_crew does."""
        spot = self.choose(direction)
        name = name or f"crew{len(self.meta['crew']) + 1}"
        if spot.pane is None:
            self.tabs += 1
            tab = f"newtab{self.tabs}"
        else:
            tab = spot.tab
        self.meta["crew"][name] = {
            "pane": name,
            "tab": tab,
            "status": "started",
            "column": spot.column,
            "row": spot.row,
        }
        return spot, name, tab

    def place(self, name, tab, column, row, pane=None):
        """Write a crew straight into a slot, to set a roster up without walking to it."""
        self.meta["crew"][name] = {
            "pane": pane or name,
            "terminal_id": f"terminal-{pane or name}",
            "tab": tab,
            "status": "started",
            "column": column,
            "row": row,
        }

    def walk(self, count, **keys):
        """Recruit count crew under these shapes; returns (slot, split pane, direction)."""
        placed = []
        with pinned(**keys):
            for _ in range(count):
                spot, _, tab = self.recruit()
                placed.append(((spot.column, spot.row), spot.pane, spot.direction, tab))
        return placed


class RelayoutTests(GridHarness):
    def setUp(self):
        super().setUp()
        self.even = self.enterContext(patch.object(Placement, "even_new_pane"))
        self.resize = self.enterContext(patch.object(Placement, "resize"))

    def relayout(self, board=None):
        current = Session(None, self.meta)
        placement = Placement(self.pane, current, board)
        placement.relayout(current)
        return placement

    def test_relayout_bounds_attempts_when_moves_make_no_progress(self):
        self.place("crew", "other", 1, 1)
        current = Session(None, self.meta)
        placement = Placement(self.pane, current)
        with pinned(captain_tab=[1, 1]):
            plan = placement.relayout_plan()
            with (
                patch.object(placement, "relayout_plan", return_value=plan),
                patch.object(placement, "move") as move,
            ):
                placement.relayout(current)
        self.assertEqual(move.call_count, 1)

    def test_relayout_smaller_shape_opens_only_needed_tabs(self):
        self.place("a", "other", 1, 1)
        self.place("b", "other", 2, 1)
        with pinned(captain_tab=[1], crew_tab=[1]):
            self.relayout()
        self.assertEqual(len(self.moves), 1)
        self.assertIn("--new-tab", self.moves[0])
        self.assertNotEqual(self.meta["crew"]["a"]["tab"], self.meta["crew"]["b"]["tab"])

    def test_relayout_collapsed_uneven_columns_moves_only_surplus(self):
        for row, name in enumerate(("a", "b", "c"), 1):
            self.place(name, "other", 2, row)
        self.place("d", "other", 3, 1)
        with pinned(captain_tab=[1], crew_tab=[1, 3, 1]):
            placement = self.relayout()
        self.assertEqual([move[2] for move in self.moves], ["c", "c", "b", "b"])
        self.assertEqual(placement.occupancy("other")[0], {1: 1, 2: 2, 3: 1})
        self.assertEqual(self.meta["crew"]["d"]["column"], 2)

    def test_relayout_non_crew_pane_prevents_draining_tab(self):
        self.place("crew", "other", 1, 1)
        groups = {
            "captain": ("Captain", {"captain": "Captain"}),
            "other": ("Other", {"crew": "Crew", "user": "User"}),
        }
        with (
            pinned(captain_tab=[1, 1]),
            patch.object(Placement, "workspace_panes", return_value=groups),
        ):
            self.relayout()
        self.assertEqual(self.moves, [])

    def test_relayout_middle_tab_gap_drains_last_tab(self):
        for name, tab, column in (
            ("a", "first", 1),
            ("b", "first", 2),
            ("c", "middle", 1),
            ("d", "last", 1),
        ):
            self.place(name, tab, column, 1)
        with pinned(captain_tab=[1], crew_tab=[1, 1]):
            self.relayout()
        self.assertEqual([move[2] for move in self.moves], ["d"])
        self.assertEqual(self.meta["crew"]["d"]["tab"], "middle")
        self.assertIn("last", self.closed_tabs)

    def test_relayout_same_tab_gap_uses_temporary_tab(self):
        self.place("a", "other", 1, 1)
        self.place("b", "other", 2, 1)
        self.place("c", "other", 2, 2)
        with pinned(captain_tab=[1], crew_tab=[2, 1]):
            self.relayout()
        self.assertEqual(len(self.moves), 2)
        self.assertIn("--new-tab", self.moves[0])
        self.assertEqual(self.moves[1][2], "c")
        self.assertEqual((self.meta["crew"]["c"]["column"], self.meta["crew"]["c"]["row"]), (1, 2))
        self.assertIn("scratch1", self.closed_tabs)

    def test_relayout_emptied_column_relabels_without_moving(self):
        self.place("a", "other", 2, 2)
        self.place("b", "other", 3, 1)
        with pinned(captain_tab=[1], crew_tab=[1, 1]):
            self.relayout()
        self.assertEqual(self.moves, [])
        self.assertEqual((self.meta["crew"]["a"]["column"], self.meta["crew"]["a"]["row"]), (1, 1))
        self.assertEqual(self.meta["crew"]["b"]["column"], 2)

    def test_relayout_unmapped_destination_and_source_are_untouched(self):
        self.place("manual", "captain", None, None)
        self.place("auto", "captain", 2, 1)
        self.place("other", "elsewhere", 1, 1)
        with pinned(captain_tab=[1, 2], crew_tab=[1]):
            self.relayout()
        self.assertEqual(self.moves, [])
        self.assertEqual(self.meta["crew"]["auto"]["column"], 2)

    def test_relayout_fills_slots_and_reverses_source_order(self):
        self.place("old", "older", 1, 1)
        self.place("top", "newer", 2, 1)
        self.place("bottom", "newer", 2, 2)
        self.place("left", "newer", 1, 1)
        with pinned(captain_tab=[1, 2, 2]):
            self.relayout()
        self.assertEqual([move[2] for move in self.moves], ["bottom", "top", "left", "old"])
        self.assertEqual(
            [
                (self.meta["crew"][name]["column"], self.meta["crew"][name]["row"])
                for name in ("bottom", "top", "left", "old")
            ],
            [(2, 1), (3, 1), (2, 2), (3, 2)],
        )
        self.assertEqual([move[6] for move in self.moves], ["captain", "bottom", "bottom", "top"])
        self.assertEqual(self.even.call_count, 4)

    def test_relayout_re_evens_source_column(self):
        for row in range(1, 4):
            self.place(f"crew{row}", "other", 1, row)
        with pinned(captain_tab=[1, 1]):
            self.relayout()
        self.resize.assert_called_once_with("crew1", "down", 1 / 2 - 1 / 3)

    def test_relayout_skips_background_handplaced_dashboard_and_missing_panes(self):
        for name in ("background", "manual", "board", "missing", "valid"):
            self.place(name, "other", 1, 1)
        self.meta["crew"]["background"]["execution"] = "background"
        self.meta["crew"]["manual"]["column"] = None
        self.meta["crew"]["missing"]["pane"] = None
        with (
            pinned(captain_tab=[1, 2]),
            patch("captain_barbossa.workspace.placement.renest_dashboard"),
        ):
            self.relayout("board")
        self.assertEqual(self.moves, [])

    def test_relayout_captain_only_shape_moves_nothing(self):
        self.place("other", "other", 1, 1)
        with pinned(captain_tab=[1]):
            self.relayout()
        self.assertEqual(self.moves, [])

    def test_relayout_failed_move_reuses_slot_without_failed_target(self):
        self.place("good", "older", 1, 1)
        self.place("bad", "newer", 1, 1)
        self.failed_moves.add("bad")
        with pinned(captain_tab=[1, 2, 2]):
            self.relayout()
        self.assertEqual([move[2] for move in self.moves], ["good"])
        self.assertEqual(self.moves[0][6], "captain")
        self.assertEqual(self.meta["crew"]["bad"]["tab"], "newer")

    def test_relayout_skips_tabs_missing_from_recorded_order(self):
        self.place("crew", "other", 1, 1)
        current = Session(None, self.meta)
        placement = Placement(self.pane, current)
        placement.crew_tabs = []
        with pinned(captain_tab=[1, 2]):
            self.assertEqual(placement.relayout_plan(), [])

    def test_relayout_rejects_reused_terminal(self):
        self.place("crew", "other", 1, 1)
        self.meta["crew"]["crew"]["terminal_id"] = "old-terminal"
        with pinned(captain_tab=[1, 2]):
            self.relayout()
        self.assertEqual(self.moves, [])

    def test_relayout_shrunk_captain_tab_surplus_fills_later_tab_gap(self):
        for index, column in enumerate((2, 3, 2, 3)):
            self.place(f"c{index}", "captain", column, 1 if index < 2 else 2)
        self.place("far", "other", 1, 1)
        with pinned(captain_tab=[1, 1], crew_tab=[2, 2]):
            placement = self.relayout()
        self.assertEqual(len(self.moves), 3)
        self.assertEqual(placement.occupancy("captain")[0], {2: 1})
        self.assertEqual(sum(placement.occupancy("other")[0].values()), 4)
        self.assertNotIn("far", [move[2] for move in self.moves])

    def test_relayout_failed_pane_get_after_move_recovers_on_next_relayout(self):
        self.place("a", "other", 1, 1)
        self.place("b", "other", 2, 1)
        self.place("c", "other", 2, 2)
        self.failed_gets.add("c")
        with pinned(captain_tab=[1], crew_tab=[2, 1]):
            self.relayout()
        self.assertEqual(self.meta["crew"]["c"]["tab"], "scratch1")
        self.failed_gets.clear()
        with pinned(captain_tab=[1], crew_tab=[2, 1]):
            self.relayout()
        crew = self.meta["crew"]["c"]
        self.assertEqual((crew["tab"], crew["column"], crew["row"]), ("other", 1, 2))

    def test_relayout_tab_with_foreign_terminal_is_neither_source_nor_destination(self):
        self.place("x", "other", 1, 1)
        self.place("y", "other", 1, 2)
        self.meta["crew"]["x"]["terminal_id"] = "foreign-terminal"
        with pinned(captain_tab=[1, 1]):
            self.relayout()
        self.assertEqual(self.moves, [])

    def test_relayout_omits_chain_when_split_target_is_not_in_it(self):
        self.place("crew", "other", 1, 1)
        with pinned(captain_tab=[1, 2]), patch.object(Placement, "column_tops", return_value=[]):
            plan = Placement(self.pane, Session(None, self.meta)).relayout_plan()
        self.assertEqual(plan[0][1].chain, ())

    def test_relayout_relabels_source_tab(self):
        self.place("stays", "other", 1, 1)
        self.place("moves", "other", 1, 2)
        with pinned(captain_tab=[1, 1]):
            self.relayout()
        self.assertIn(
            ("tab", "rename", "other", "stays"), [call.args for call in self.api.call_args_list]
        )

    def test_relayout_renests_dashboard(self):
        self.place("crew", "other", 1, 1)
        self.meta["crew"]["crew"]["lifetime_id"] = "ref"
        with (
            pinned(captain_tab=[1, 2]),
            patch("captain_barbossa.workspace.placement.renest_dashboard") as renest,
        ):
            self.relayout("board")
        renest.assert_called_once_with("board", self.pane)


class FillOrderTests(GridHarness):
    """Breadth first: a new column opens before anything stacks."""

    def test_vanished_roster_panes_do_not_hold_slots_or_become_split_targets(self):
        self.place("gone", "captain", 2, 1)
        self.place("gone-tab", "vanished", 1, 1)
        groups = {"captain": ("Captain", {"captain": "Captain"})}
        with patch.object(Placement, "workspace_panes", return_value=groups):
            with pinned(captain_tab=[1, 2]):
                spot = self.choose()
                self.assertEqual((spot.pane, spot.column, spot.row), ("captain", 2, 1))
            with pinned(captain_tab=[1], crew_tab=[2]):
                self.assertIsNone(self.choose().pane)

    def test_the_captain_tab_fills_its_declared_shape(self):
        placed = self.walk(5, captain_tab=[1, 2, 2])
        self.assertEqual(
            placed[:4],
            [
                ((2, 1), "captain", "vertical", "captain"),
                ((3, 1), "crew1", "vertical", "captain"),
                ((2, 2), "crew1", "horizontal", "captain"),
                ((3, 2), "crew2", "horizontal", "captain"),
            ],
        )
        # The fifth has nowhere left in [1, 2, 2], so it opens a tab.
        self.assertEqual(placed[4][:3], ((1, 1), None, None))

    def test_a_crew_tab_fills_its_own_shape(self):
        placed = self.walk(8, captain_tab=[1], crew_tab=[2, 2, 3])
        # captain_tab = [1] holds no crew, so the first opens a tab and takes its root.
        self.assertEqual(placed[0][:3], ((1, 1), None, None))
        tab = placed[0][3]
        self.assertEqual(
            [(slot, pane, direction) for slot, pane, direction, _ in placed[1:7]],
            [
                ((2, 1), "crew1", "vertical"),
                ((3, 1), "crew2", "vertical"),
                ((1, 2), "crew1", "horizontal"),
                ((2, 2), "crew2", "horizontal"),
                ((3, 2), "crew3", "horizontal"),
                ((3, 3), "crew6", "horizontal"),
            ],
        )
        self.assertEqual({row[3] for row in placed[1:7]}, {tab})
        # Seven crew fill [2, 2, 3]; the eighth starts another tab.
        self.assertEqual(placed[7][1], None)

    def test_choosing_a_slot_moves_nothing_and_names_the_chain_to_even(self):
        with pinned(captain_tab=[1, 2, 2]):
            first = self.recruit()[0]
            second = self.recruit()[0]
        self.assertEqual(first.chain, ("captain",))
        self.assertEqual(second.chain, ("captain", "crew1"))
        self.assertTrue(all(call.args[1] == "list" for call in self.api.call_args_list))


class DeterminismTests(GridHarness):
    """Same roster and shape in, same slot and split out."""

    def roster(self):
        self.place("a", "captain", 2, 1)
        self.place("b", "captain", 3, 1)
        self.place("c", "captain", 2, 2)

    def test_the_same_roster_always_gives_the_same_slot(self):
        self.roster()
        with pinned(captain_tab=[1, 2, 2]):
            answers = {
                (spot.column, spot.row, spot.pane, spot.direction)
                for spot in (self.choose() for _ in range(20))
            }
        self.assertEqual(answers, {(3, 2, "b", "horizontal")})

    def test_the_roster_order_in_the_file_does_not_change_the_answer(self):
        """A re-serialised session file lists crew in some order; the slot cannot move."""
        self.roster()
        records = dict(self.meta["crew"])
        answers = set()
        with pinned(captain_tab=[1, 2, 2]):
            for order in ("abc", "cba", "bac", "cab"):
                self.meta["crew"] = {name: records[name] for name in order}
                spot = self.choose()
                answers.add((spot.column, spot.row, spot.pane, spot.direction))
        self.assertEqual(answers, {(3, 2, "b", "horizontal")})

    def test_the_answer_moves_with_the_roster_so_the_tests_above_are_not_vacuous(self):
        with pinned(captain_tab=[1, 2, 2]):
            first = self.choose()
            self.roster()
            later = self.choose()
        self.assertNotEqual(
            (first.column, first.row, first.pane), (later.column, later.row, later.pane)
        )

    def test_placement_only_lists_live_panes_without_measuring_or_mutating(self):
        self.roster()
        with pinned(captain_tab=[1, 2, 2]):
            self.choose()
            self.walk(3, captain_tab=[1, 2, 2])
        self.assertTrue(all(call.args[1] == "list" for call in self.api.call_args_list))


class DismissalTests(GridHarness):
    """A dismissal frees one place in its column; the survivors keep their panes."""

    def setUp(self):
        super().setUp()
        for name, column, row in (("a", 2, 1), ("b", 3, 1), ("c", 2, 2), ("d", 3, 2)):
            self.place(name, "captain", column, row)

    def dismiss(self, *names):
        for name in names:
            self.meta["crew"][name]["status"] = "dismissed"

    def test_dismissing_the_middle_of_a_column_rebuilds_the_same_slot(self):
        self.dismiss("c")
        with pinned(captain_tab=[1, 2, 2]):
            spot = self.choose()
        self.assertEqual((spot.column, spot.row), (2, 2))
        self.assertEqual((spot.pane, spot.direction), ("a", "horizontal"))

    def test_dismissing_the_top_of_a_column_splits_the_survivor(self):
        self.dismiss("a")
        with pinned(captain_tab=[1, 2, 2]):
            spot = self.choose()
        # Column 2 holds only c now, whose pane grew into the space it left.
        self.assertEqual((spot.column, spot.row), (2, 2))
        self.assertEqual((spot.pane, spot.direction), ("c", "horizontal"))

    def test_an_emptied_column_is_opened_again_from_its_left_neighbour(self):
        self.dismiss("a", "c")
        with pinned(captain_tab=[1, 2, 2]):
            spot = self.choose()
        self.assertEqual((spot.column, spot.row), (2, 1))
        self.assertEqual((spot.pane, spot.direction), ("captain", "vertical"))

    def test_an_emptied_leftmost_crew_column_is_skipped_not_rebuilt(self):
        """Herdr splits right and down only, so nothing can open to the left of column 2."""
        self.meta["crew"] = {}
        self.place("a", "t2", 1, 1)
        self.place("b", "t2", 2, 1)
        self.meta["crew"]["a"]["status"] = "dismissed"
        with pinned(captain_tab=[1], crew_tab=[2, 2]):
            spot = self.choose()
        # Column 1 is free on paper but unreachable, so the crew stacks in column 2.
        self.assertEqual((spot.column, spot.row), (2, 2))
        self.assertEqual((spot.pane, spot.direction), ("b", "horizontal"))


class OverflowTests(GridHarness):
    """The captain tab, then crew tabs in recruitment order, then a new tab."""

    def test_the_chain_runs_in_order(self):
        with pinned(captain_tab=[1, 1], crew_tab=[1, 1]):
            first = self.recruit()[0]
            self.assertEqual(first.tab, "captain")

            # The captain tab is full, so the next opens a crew tab.
            second, _, older = self.recruit()
            self.assertIsNone(second.pane)

            # That tab has one place left, and it is used before any new tab.
            third = self.recruit()[0]
            self.assertEqual((third.tab, third.column), (older, 2))

            # Both tabs full: a third tab opens.
            fourth, _, newer = self.recruit()
            self.assertIsNone(fourth.pane)
            self.assertNotEqual(newer, older)

    def test_the_oldest_crew_tab_with_room_wins(self):
        self.place("a", "captain", 2, 1)
        self.place("older", "t2", 1, 1)
        self.place("newer", "t3", 1, 1)
        with pinned(captain_tab=[1, 1], crew_tab=[2]):
            spot = self.choose()
        self.assertEqual((spot.tab, spot.pane, spot.row), ("t2", "older", 2))


class HandPlacementTests(GridHarness):
    """Explicit flags win, and what they place holds no slot."""

    def test_an_explicit_tab_takes_no_slot_and_asks_nothing(self):
        args = SimpleNamespace(
            crew_agent="codex", placement="tab", direction=None, split_pane=None, model=None
        )
        placement = Placement(self.pane, Session(None, self.meta))
        spot = placement.resolve(args, None).spot
        self.assertEqual((spot.pane, spot.tab, spot.column), (None, None, None))
        self.api.assert_not_called()

    def test_an_explicit_pane_and_direction_bypass_the_shape(self):
        with pinned(captain_tab=[1, 2]):
            spot = self.choose("horizontal", "captain")
        self.assertEqual((spot.pane, spot.direction), ("captain", "horizontal"))
        self.assertIsNone(spot.column)
        self.assertEqual(spot.chain, ())

    def test_an_explicit_pane_with_auto_direction_splits_beside_it(self):
        with pinned(captain_tab=[1, 2]):
            spot = self.choose("auto", "captain")
        self.assertEqual((spot.pane, spot.direction), ("captain", "vertical"))
        self.assertIsNone(spot.column)

    def test_a_hand_placed_crew_does_not_move_the_next_slot(self):
        # create_crew records a hand placement as a present but empty slot.
        self.meta["crew"]["byhand"] = {
            "pane": "byhand",
            "tab": "captain",
            "status": "started",
            "column": None,
            "row": None,
        }
        with pinned(captain_tab=[1, 2]):
            spot = self.choose()
        self.assertEqual((spot.column, spot.row, spot.pane), (2, 1, "captain"))


class UpgradedSessionTests(GridHarness):
    """Crew recruited before slots were recorded: their tab's geometry is unknown."""

    def legacy(self, name, tab):
        """A roster entry as versions before the grid wrote it: no column key at all."""
        self.meta["crew"][name] = {"pane": name, "tab": tab, "status": "started"}

    def test_a_tab_holding_pre_upgrade_crew_is_never_split_over(self):
        self.legacy("will", "captain")
        with pinned(captain_tab=[1, 2]):
            spot = self.choose()
        # Splitting the captain's pane again would land the new crew on top of Will.
        self.assertIsNone(spot.pane)
        self.assertIn("unmapped", spot.reason)
        # A new tab's id comes back from Herdr, so the spot must not carry a stale one.
        self.assertIsNone(spot.tab)

    def test_a_tab_with_no_pre_upgrade_crew_still_fills_its_shape(self):
        self.legacy("will", "othertab")
        with pinned(captain_tab=[1, 2]):
            spot = self.choose()
        self.assertEqual((spot.column, spot.row, spot.pane), (2, 1, "captain"))

    def test_a_dismissed_pre_upgrade_crew_frees_its_tab_again(self):
        self.legacy("will", "captain")
        self.meta["crew"]["will"]["status"] = "dismissed"
        with pinned(captain_tab=[1, 2]):
            spot = self.choose()
        self.assertEqual((spot.column, spot.row, spot.pane), (2, 1, "captain"))

    def test_a_forced_direction_drops_the_evening(self):
        with pinned(captain_tab=[1, 2]):
            self.assertEqual(self.choose("horizontal").chain, ())
            self.assertTrue(self.choose().chain)


class ShapeValidationTests(unittest.TestCase):
    """A malformed shape fails the command, naming the file and the value."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / ".captain").mkdir()
        self.settings = self.root / ".captain" / "settings.toml"
        self.enterContext(patch.dict(__import__("os").environ, {"HOME": str(self.root / "nohome")}))
        self.enterContext(patch.object(config, "project_root", return_value=self.root))
        config.settings.cache_clear()
        self.addCleanup(config.settings.cache_clear)

    def write(self, body):
        self.settings.write_text(f"[placement]\n{body}\n", encoding="utf-8")
        config.settings.cache_clear()

    def test_the_shipped_shapes_are_valid(self):
        self.assertEqual(layout.shape("captain_tab"), (1, 2))
        self.assertEqual(layout.shape("crew_tab"), (2, 2))

    def test_a_malformed_shape_names_the_file_the_value_and_the_fault(self):
        for body, fault in (
            ("captain_tab = [1, 0, 2]", "column 2 is 0"),
            ("captain_tab = [1, -3]", "column 2 is -3"),
            ('captain_tab = [1, "2"]', "column 2 is '2'"),
            ("captain_tab = [1, 2.5]", "column 2 is 2.5"),
            ("captain_tab = [1, true]", "column 2 is True"),
            ("captain_tab = []", "the list is empty"),
            ('captain_tab = "wide"', "it is not a list"),
        ):
            with self.subTest(body=body):
                self.write(body)
                with self.assertRaises(CaptainError) as raised:
                    layout.shape("captain_tab")
                message = str(raised.exception)
                self.assertIn("[placement] captain_tab must be a list", message)
                self.assertIn(str(self.settings), message)
                self.assertIn(fault, message)

    def test_a_captain_column_holding_more_than_the_captain_is_refused(self):
        """The captain's pane is never split in two, so depth above 1 in column 1 is a
        config error, not a layout to approximate.
        """
        self.write("captain_tab = [2, 2]")
        with self.assertRaises(CaptainError) as raised:
            layout.shape("captain_tab")
        message = str(raised.exception)
        self.assertIn("captain_tab column 1 must be 1", message)
        self.assertIn("[2, 2]", message)
        self.assertIn("like [1, 2]", message)
        self.assertIn(str(self.settings), message)
        # Only the captain's own tab holds the captain.
        self.write("crew_tab = [2, 2]")
        self.assertEqual(layout.shape("crew_tab"), (2, 2))

    def test_a_malformed_shape_is_never_quietly_replaced_by_the_default(self):
        self.write("crew_tab = [0]")
        with self.assertRaises(CaptainError):
            layout.shape("crew_tab")


class RecruitLockTests(GridHarness):
    def test_recruit_selects_from_fresh_metadata_under_the_crew_lock(self):
        self.place("a", "captain", 2, 1)
        resolve = Placement.resolve
        args = cli.parser().parse_args(
            [
                "crew",
                "--agent",
                "codex",
                "--task",
                "test",
                "--placement",
                "pane",
                "--split-pane",
                "auto",
            ]
        )

        def check_selection(*call):
            guard.return_value.__enter__.assert_called_once()
            # The fresh roster already holds column 2, so the next slot is its second row.
            self.assertEqual(resolve(*call).spot.row, 2)
            raise CaptainError("selection checked")

        with (
            tempfile.TemporaryDirectory() as root,
            pinned(captain_tab=[1, 2]),
            patch.object(agents, "session", return_value=Session(Path(root), {"crew": {}})),
            patch.object(agents, "crew_meta") as guard,
            patch.object(Placement, "resolve", autospec=True, side_effect=check_selection),
            self.assertRaisesRegex(CaptainError, "selection checked"),
        ):
            guard.return_value.__enter__.return_value = self.meta
            agents.create_crew(args, self.pane, Path(root))


# create_crew's shell_ready_for_input polls a raw `pane read`, which needs text; a
# fixture built to return a dict for every herdr call would otherwise blow up on it.
SETTLED_SHELL_TEXT = "~/project $ "


def pane_stub(base):
    """Wrap a herdr stub so a `pane read` returns settled shell text instead of
    whatever `base` answers everything else with (a dict, `base` being callable or not)."""

    def api(*call, **kwargs):
        if call[:2] == ("pane", "read"):
            return SETTLED_SHELL_TEXT
        result = base(*call, **kwargs) if callable(base) else base
        if call[:2] in (("pane", "split"), ("tab", "create")):
            result = dict(result)
            key = "pane" if call[0] == "pane" else "root_pane"
            if key in result:
                result[key] = {
                    "terminal_id": "crew-terminal",
                    "tab_id": "w1:t1",
                    **result[key],
                }
        return result

    return api


class PaneSplitTests(SessionCase):
    def setUp(self):
        super().setUp()
        pane_transport(self)
        self.enterContext(patch.dict(os.environ, HERDR))
        self.enterContext(patch.object(panes, "READY_POLLS", 1))
        # nudge_block/nudge read a realistic agent status these ad hoc herdr fakes don't model;
        # a mail doorbell is not what these tests exercise, so give delivery a clean ring by
        # default. test_submit.py covers nudge_block/nudge themselves against real fakes.
        self.enterContext(patch.object(Pane, "nudge_block", return_value=None))
        self.enterContext(patch.object(Pane, "nudge"))
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def args(self, *args):
        return cli.parser().parse_args(["--session", self.meta["id"], *args])

    def pane_list(self):
        return {
            "panes": [
                {"pane_id": "w1:p1", "tab_id": "w1:t1", "terminal_title_stripped": "zsh"},
                {"pane_id": "w1:p5", "tab_id": "w1:t1", "label": "Will", "agent": "claude"},
                {"pane_id": "w1:p9", "tab_id": "w1:t2", "terminal_title_stripped": "vim"},
                {"pane_id": "w1:p8", "tab_id": "w1:t3"},
                {"pane_id": None, "tab_id": "w1:t1"},
                {"pane_id": "w1:p7", "tab_id": None},
                "junk",
            ]
        }

    def tab_list(self):
        return {
            "tabs": [
                {"tab_id": "w1:t1", "label": "Captain Barbossa", "number": 1},
                {"tab_id": "w1:t2", "number": 2},
                {"tab_id": None, "label": "ghost"},
            ]
        }

    def listing(self, *call, **_):
        if call[:2] == ("tab", "list"):
            return self.tab_list()
        if call[:2] == ("pane", "list"):
            return self.pane_list()
        if call[:2] == ("agent", "read"):
            return self.EMPTY_COMPOSER
        return None

    EMPTY_COMPOSER = "› Ask Codex to do anything"

    LISTING_CALLS = (("tab", "list", "--workspace", "w1"), ("pane", "list", "--workspace", "w1"))

    def dismiss_with_overflow(self, *, crew_tab=False, dead=False, failure=None, captain=True):
        self.meta["crew"] = {
            "jack": {
                "agent": "codex",
                "pane": "w1:p5",
                "tab": "w1:t2" if crew_tab else "w1:t1",
                "column": 2,
                "row": 1,
                "status": "started",
            },
            "will": {
                "agent": "codex",
                "pane": "w1:p9",
                "terminal_id": "will-terminal",
                "tab": "w1:t2",
                "column": 1,
                "row": 1,
                "status": "started",
            },
        }
        store.write_json(self.directory / "session.json", self.meta)
        store.write_json(
            self.directory / "captain.json",
            {"pane": self.pane["pane_id"] if captain else "different"},
        )

        def api(*call, **kwargs):
            if call[:2] == ("workspace", "list"):
                return {"workspaces": []}
            if call[:2] == ("pane", "list"):
                origin = self.pane["pane_id"] if captain else "different"
                return {
                    "panes": [
                        {"pane_id": origin, "tab_id": "w1:t1"},
                        {"pane_id": "w1:p9", "tab_id": "w1:t2"},
                    ]
                }
            if call[:2] == ("pane", "get"):
                if call[2] != "w1:p9":
                    return {"pane": {**self.pane, "pane_id": call[2]}}
                return {"pane": {"terminal_id": "will-terminal"}}
            if call[:2] == ("pane", "move"):
                saved = store.read_json(self.directory / "session.json")
                self.assertEqual(saved["crew"]["jack"]["status"], "dismissed")
                if failure:
                    raise failure
            return self.listing(*call, **kwargs) or {}

        with (
            pinned(captain_tab=[1, 1]),
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(sessions, "herdr", side_effect=api),
            patch.object(Placement, "even_new_pane"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            pane = {**self.pane, "workspace_id": "other"} if dead else self.pane
            agents.dismiss_crew(self.args("dismiss", "Jack"), pane, self.project)
        records = store.read_json(self.directory / "session.json")["crew"]
        self.assertEqual(records["jack"]["status"], "dismissed")
        return records, [
            call.args for call in calls.call_args_list if call.args[:2] == ("pane", "move")
        ]

    def test_deleted_server_record_does_not_disable_relayout(self):
        store.write_json(
            self.directory / "crew-server.json", {"endpoint": {"name": "cb-old"}, "deleted": True}
        )
        records, moves = self.dismiss_with_overflow()
        self.assertEqual([move[2] for move in moves], ["w1:p9"])
        self.assertEqual(records["will"]["tab"], "w1:t1")

    def relayout_mixed_roster(self, panel):
        endpoint = {"name": "cb-test"}
        store.write_json(
            self.directory / "crew-server.json",
            {"endpoint": endpoint, "workspace": "hidden", "generation": "g1"},
        )
        launched = {"panel": "w1:p5", "panel_terminal_id": "t5"} if panel else {}
        store.write_json(
            self.directory / "captain.json",
            {"pane": self.pane["pane_id"], "generation": "g1", **launched},
        )
        self.meta["crew"] = {
            "will": {
                "pane": "w1:p9",
                "tab": "w1:t2",
                "terminal_id": "will-terminal",
                "column": 1,
                "row": 1,
                "status": "started",
            },
            "jack": {
                "pane": "w1:p9",
                "tab": "w1:t2",
                "terminal_id": "jack-terminal",
                "column": 1,
                "row": 1,
                "status": "started",
                "herdr": endpoint,
            },
        }
        store.write_json(self.directory / "session.json", self.meta)
        original = dict(self.meta["crew"]["jack"])

        def api(*call, **kwargs):
            self.assertNotIn("endpoint", kwargs)
            if call[:2] == ("pane", "get"):
                return {
                    "pane": self.pane
                    if call[2] == self.pane["pane_id"]
                    else {"terminal_id": "will-terminal"}
                }
            if call[:2] == ("pane", "list"):
                return {
                    "panes": [
                        {"pane_id": self.pane["pane_id"], "tab_id": "w1:t1"},
                        {"pane_id": "w1:p9", "tab_id": "w1:t2"},
                    ]
                }
            if call[:2] == ("tab", "list"):
                return self.tab_list()
            return {}

        with (
            pinned(captain_tab=[1, 1]),
            # Routing follows the launch record; the setting says the opposite here.
            patch.object(
                config, "flag", side_effect=lambda section, key: not panel and section == "panel"
            ),
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(Placement, "even_new_pane"),
        ):
            agents.relayout_session(Session(self.directory, self.meta))
        moves = [call.args for call in calls.call_args_list if call.args[:2] == ("pane", "move")]
        saved = store.read_json(self.directory / "session.json")["crew"]
        self.assertEqual(saved["jack"], original)
        return moves, saved

    def test_mixed_roster_relayouts_only_default_server_crew(self):
        moves, saved = self.relayout_mixed_roster(panel=False)
        self.assertEqual(len(moves), 1)
        self.assertEqual(saved["will"]["tab"], "w1:t1")

    def test_side_panel_keeps_leftover_default_crew_out_of_the_captain_tab(self):
        moves, saved = self.relayout_mixed_roster(panel=True)
        self.assertEqual(moves, [])
        self.assertEqual(saved["will"]["tab"], "w1:t2")

    def test_manual_relayout_packed_session_moves_nothing(self):
        store.write_json(self.directory / "captain.json", {"pane": self.pane["pane_id"]})

        def api(*call, **kwargs):
            if call[:2] == ("pane", "get"):
                return {"pane": self.pane}
            return {}

        with patch.object(runtime, "herdr", side_effect=api) as calls:
            agents.relayout_crew(self.args("relayout"), self.pane, self.project)
        self.assertFalse(any(call.args[:2] == ("pane", "move") for call in calls.call_args_list))

    def test_dismiss_captain_tab_crew_moves_overflow_and_saves_slot(self):
        records, moves = self.dismiss_with_overflow()
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0][2], "w1:p9")
        self.assertEqual(
            (records["will"]["tab"], records["will"]["column"], records["will"]["row"]),
            ("w1:t1", 2, 1),
        )

    def test_dismiss_from_non_captain_pane_uses_session_captain(self):
        records, moves = self.dismiss_with_overflow(captain=False)
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0][6], "different")
        self.assertEqual(records["will"]["tab"], "w1:t1")

    def test_dismiss_relayout_failure_keeps_persisted_dismissal(self):
        def fail(current):
            self.assertEqual(
                store.read_json(current.meta_path)["crew"]["jack"]["status"], "dismissed"
            )
            raise OSError("listing failed")

        with patch.object(Placement, "relayout", side_effect=fail):
            self.dismiss_with_overflow()

    def test_dismiss_crew_tab_repacks_captain_tab(self):
        records, moves = self.dismiss_with_overflow(crew_tab=True)
        self.assertEqual(len(moves), 1)
        self.assertEqual(records["will"]["tab"], "w1:t1")

    def test_dismiss_dead_workspace_moves_nothing(self):
        records, moves = self.dismiss_with_overflow(dead=True)
        self.assertEqual(moves, [])
        self.assertEqual(records["will"]["tab"], "w1:t2")

    def test_dismiss_failed_move_still_saves_dismissal(self):
        records, moves = self.dismiss_with_overflow(failure=OSError("move failed"))
        self.assertEqual(len(moves), 1)
        self.assertEqual(records["will"]["tab"], "w1:t2")

    def test_a_named_pane_outside_the_workspace_lists_the_real_ones(self):
        for direction in ("vertical", "horizontal"):
            with (
                self.subTest(direction=direction),
                patch.object(runtime, "herdr", side_effect=self.listing) as api,
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "not in this workspace") as error:
                    Placement(self.pane, Session(self.directory, self.meta)).fixed_split(
                        direction, "w1:p7"
                    )
                self.assertEqual(
                    [call.args for call in api.call_args_list], list(self.LISTING_CALLS)
                )
                message = str(error.exception)
                self.assertIn("Panes: w1:p1, w1:p5, w1:p9, w1:p8.", message)
                self.assertIn("Omit --split-pane", message)
                self.assertEqual(store.read_json(self.directory / "session.json")["crew"], {})
        for response in ({}, {"tabs": [], "panes": []}, {"tabs": [], "panes": ["x"]}):
            with (
                self.subTest(response=response),
                patch.object(runtime, "herdr", return_value=response),
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "no (tab or pane list|panes)"):
                    Placement(self.pane, Session(self.directory, self.meta)).fixed_split(
                        "vertical", "w1:p9"
                    )

    def test_split_flags_are_rejected_with_tab_placement_before_any_herdr_call(self):
        for flags in (("--split-pane", "w1:p1"), ("--direction", "vertical")):
            args = self.args(
                "crew", "--agent", "codex", "--task", "build", "--placement", "tab", *flags
            )
            with self.subTest(flags=flags), patch.object(runtime, "herdr") as api:
                with self.assertRaisesRegex(runtime.CaptainError, "apply only to --placement pane"):
                    agents.create_crew(args, self.pane, self.project)
                api.assert_not_called()

    def test_pane_split_failure_releases_assignment_reservation(self):
        def api(*call, **_):
            if call[:2] == ("pane", "split"):
                raise runtime.CaptainError("pane_not_found")
            return self.listing(*call)

        args = self.args(
            "crew",
            "--agent",
            "codex",
            "--task",
            "build",
            "--placement",
            "pane",
            "--direction",
            "vertical",
            "--split-pane",
            "w1:p9",
            "--owns",
            "src",
            "--allow",
            "edit",
        )
        with (
            patch.object(runtime, "herdr", side_effect=api) as calls,
            patch.object(agents, "executable", return_value="/bin/codex"),
        ):
            with self.assertRaisesRegex(
                runtime.CaptainError, "Could not split pane w1:p9"
            ) as error:
                agents.create_crew(args, self.pane, self.project)
        self.assertIn("pane_not_found", str(error.exception))
        self.assertIn("Ask the user which pane to split again", str(error.exception))
        self.assertEqual(calls.call_args_list[-1].args[:2], ("pane", "split"))
        record = store.read_json(self.directory / "session.json")["crew"]["jack"]
        self.assertEqual(record["status"], "dismissed")
        self.assertNotIn("pane", record)
        state = store.read_json(self.directory / "protocol.json")
        self.assertIn(record["assignment_id"], state["assignments"])
        failed = state["assignments"][record["assignment_id"]]
        self.assertEqual(failed["state"], "done")
        self.assertIn("pane_not_found", failed["report"])
        current = Session(self.directory, store.read_json(self.directory / "session.json"))
        self.assertFalse(agents.Crew.name_reserved(current, "jack"))
        retry = agents.Crew("jack", {"name": "Jack", "incarnation_id": "retry"}, current)
        replacement = agents.protocol.begin(retry, self.project, "retry build", ["src"], ["edit"])
        self.assertEqual(replacement["paths"], failed["paths"])

    def test_tab_creation_failure_releases_assignment(self):
        def api(*call, **_):
            if call[:2] == ("tab", "create"):
                raise runtime.CaptainError("tab creation failed")
            return self.listing(*call)

        args = self.args("crew", "--agent", "codex", "--task", "build", "--placement", "tab")
        with (
            patch.object(runtime, "herdr", side_effect=api),
            patch.object(agents, "executable", return_value="/bin/codex"),
            self.assertRaisesRegex(runtime.CaptainError, "tab creation failed"),
        ):
            agents.create_crew(args, self.pane, self.project)
        record = store.read_json(self.directory / "session.json")["crew"]["jack"]
        state = store.read_json(self.directory / "protocol.json")
        self.assertEqual(record["status"], "dismissed")
        self.assertEqual(state["assignments"][record["assignment_id"]]["state"], "done")

    def test_pane_split_rejects_panes_missing_from_the_workspace(self):
        for bad in ("w1:p7", "w2:p1", "w1:p1 "):
            args = self.args(
                "crew",
                "--agent",
                "codex",
                "--task",
                "build",
                "--placement",
                "pane",
                "--direction",
                "horizontal",
                "--split-pane",
                bad,
            )
            with (
                self.subTest(pane=bad),
                patch.object(runtime, "herdr", side_effect=self.listing) as api,
            ):
                with self.assertRaisesRegex(runtime.CaptainError, "not in this workspace") as error:
                    agents.create_crew(args, self.pane, self.project)
                self.assertEqual(
                    [call.args for call in api.call_args_list], list(self.LISTING_CALLS)
                )
                self.assertIn("w1:p1, w1:p5, w1:p9, w1:p8", str(error.exception))
                self.assertIn("Omit --split-pane", str(error.exception))

    def test_pane_split_uses_the_chosen_pane_and_direction_in_any_tab(self):
        def api(*call, **_):
            listed = self.listing(*call)
            if listed is not None:
                return listed
            created = {
                "pane": {"pane_id": "w1:p6", "agent": "codex", "agent_status": "idle"},
                "agent": {"name": f"c-{self.meta['id'][:8]}-jack", "agent_status": "working"},
            }
            if call[:2] == ("pane", "split"):
                target = call[call.index("--pane") + 1]
                target_tab = next(
                    pane["tab_id"]
                    for pane in self.pane_list()["panes"]
                    if pane.get("pane_id") == target
                )
                created["pane"]["tab_id"] = target_tab
            return created

        for direction, herdr_direction, flags, answers, target, tab in (
            (
                "horizontal",
                "down",
                ("--split-pane", "w1:p5"),
                ["codex", "pane", "horizontal"],
                "w1:p5",
                "w1:t1",
            ),
            ("horizontal", "down", (), ["codex", "pane", "horizontal", "w1:p9"], "w1:p9", "w1:t2"),
            (
                "vertical",
                "right",
                ("--split-pane", "w1:p8"),
                ["codex", "pane", "vertical"],
                "w1:p8",
                "w1:t3",
            ),
            ("vertical", "right", (), ["codex", "pane", "vertical", "w1:p5"], "w1:p5", "w1:t1"),
        ):
            args = self.args(
                "crew", "--task", "build", "--direction", direction, "--split-pane", target
            )
            with (
                self.subTest(direction=direction, flags=flags),
                patch.object(runtime, "herdr", side_effect=pane_stub(api)) as calls,
                patch.object(agents, "executable", return_value="/bin/codex"),
                patch.object(sys.stdin, "isatty", return_value=True),
                patch(
                    "captain_barbossa.workspace.prompts.questionary.select",
                    **{"return_value.unsafe_ask.side_effect": answers},
                ) as ask,
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                agents.create_crew(args, self.pane, self.project)
            self.assertEqual(
                [call.args for call in calls.call_args_list[:2]], list(self.LISTING_CALLS)
            )
            split = calls.call_args_list[2].args
            self.assertEqual(split[:2], ("pane", "split"))
            self.assertEqual(split[split.index("--pane") + 1], target)
            self.assertEqual(split[split.index("--direction") + 1], herdr_direction)
            self.assertEqual(ask.call_count, 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result["direction"], direction)
            self.assertEqual(result["split_pane"], target)
            self.assertEqual(result["tab"], tab)
            self.assertEqual(result["pane"], "w1:p6")
            store.write_json(self.directory / "session.json", {**self.meta, "crew": {}})
            store.write_json(self.directory / "protocol.json", {"active": {}, "assignments": {}})

    def test_default_recruiting_flags_create_a_crew_without_any_selector(self):
        created = {
            "pane": {
                "pane_id": "w1:p6",
                "tab_id": "w1:t1",
                "agent": "claude",
                "agent_status": "idle",
            },
            "agent": {"name": f"c-{self.meta['id'][:8]}-jack", "agent_status": "working"},
        }

        def api(*call, **_):
            return self.listing(*call) or created

        store.write_json(self.directory / "captain.json", {"provider": "claude"})
        args = self.args("crew", "--task", "build")
        with (
            patch.object(runtime, "herdr", side_effect=pane_stub(api)),
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(sys.stdin, "isatty", return_value=False),
            patch.object(questionary, "select", side_effect=AssertionError("asked a question")),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            agents.create_crew(args, self.pane, self.project)
        result = json.loads(output.getvalue())
        self.assertEqual(result["placement"], "pane")
        self.assertEqual(result["split_pane"], "w1:p1")
        self.assertEqual(result["direction"], "vertical")
        self.assertEqual(result["model"], "claude-haiku-5-5")
        self.assertIn("captain.json", errors.getvalue())
        self.assertIn("[crew] placement from defaults.toml", errors.getvalue())

    def test_a_refused_recruit_leaves_the_tab_untouched(self):
        will = {"pane": "w1:p5", "tab": "w1:t1", "status": "started", "column": 2, "row": 1}
        store.write_json(self.directory / "session.json", {**self.meta, "crew": {"will": will}})
        store.write_json(self.directory / "protocol.json", {"active": {}, "assignments": {}})
        base = ("crew", "--agent", "codex", "--task", "build", "--placement", "pane")
        base += ("--split-pane", "auto")
        with (
            patch.object(runtime, "herdr", side_effect=pane_stub(self.listing)) as calls,
            patch.object(agents, "executable", return_value="/bin/codex"),
            patch.object(agents.protocol, "begin", side_effect=CaptainError("refused")),
            pinned(captain_tab=[1, 2, 2]),
            self.assertRaisesRegex(CaptainError, "refused"),
        ):
            agents.create_crew(self.args(*base), self.pane, self.project)
        mutating = {("pane", "resize"), ("pane", "split"), ("pane", "layout")}
        self.assertFalse([c.args for c in calls.call_args_list if c.args[:2] in mutating])

    def test_auto_placement_takes_a_slot_in_the_shape_and_records_it(self):
        """The shape decides where the split goes; nothing is measured before it."""
        created = {
            "pane": {
                "pane_id": "w1:p6",
                "tab_id": "w1:t1",
                "agent": "codex",
                "agent_status": "idle",
            },
            "root_pane": {"pane_id": "w1:p6", "tab_id": "w1:t9"},
            "tab_id": "w1:t9",
            "agent": {"name": f"c-{self.meta['id'][:8]}-jack", "agent_status": "working"},
        }
        base = ("crew", "--agent", "codex", "--task", "build", "--placement", "pane")
        for flags, roster, expected, chosen in (
            # An empty captain tab: the first crew opens column 2 beside the captain.
            (("--split-pane", "auto"), {}, ("split", "w1:p1", "right"), "vertical"),
            # Column 2 taken, so [1, 2] stacks the next crew under it.
            (
                ("--split-pane", "auto", "--direction", "auto"),
                {
                    "will": {
                        "pane": "w1:p5",
                        "tab": "w1:t1",
                        "status": "started",
                        "column": 2,
                        "row": 1,
                    }
                },
                ("split", "w1:p5", "down"),
                "horizontal",
            ),
            # A forced direction keeps the slot but still splits it.
            (
                ("--split-pane", "auto", "--direction", "horizontal"),
                {},
                ("split", "w1:p1", "down"),
                "horizontal",
            ),
            # Both slots of [1, 2] taken: the shape is full and a tab opens.
            (
                ("--split-pane", "auto"),
                {
                    "will": {
                        "pane": "w1:p5",
                        "tab": "w1:t1",
                        "status": "started",
                        "column": 2,
                        "row": 1,
                    },
                    "gibbs": {
                        "pane": "w1:p7",
                        "tab": "w1:t1",
                        "status": "started",
                        "column": 2,
                        "row": 2,
                    },
                },
                ("tab",),
                None,
            ),
        ):
            store.write_json(self.directory / "session.json", {**self.meta, "crew": roster})
            store.write_json(self.directory / "protocol.json", {"active": {}, "assignments": {}})

            def api(*call, **_):
                if call[:2] == ("pane", "list"):
                    return {
                        "panes": [self.pane]
                        + [
                            {"pane_id": crew["pane"], "tab_id": crew["tab"]}
                            for crew in roster.values()
                        ]
                    }
                return self.listing(*call) or created

            with (
                self.subTest(flags=flags),
                patch.object(runtime, "herdr", side_effect=pane_stub(api)) as calls,
                patch.object(agents, "executable", return_value="/bin/codex"),
                patch.object(sys.stdin, "isatty", return_value=False),
                contextlib.redirect_stdout(io.StringIO()) as output,
                contextlib.redirect_stderr(io.StringIO()) as notice,
            ):
                agents.create_crew(self.args(*base, *flags), self.pane, self.project)
            made = [call.args for call in calls.call_args_list]
            creation = next(
                call for call in made if call[:2] in (("pane", "split"), ("tab", "create"))
            )
            result = json.loads(output.getvalue())
            if expected[0] == "split":
                self.assertEqual(creation[:2], ("pane", "split"))
                self.assertEqual(creation[creation.index("--pane") + 1], expected[1])
                self.assertEqual(creation[creation.index("--direction") + 1], expected[2])
                self.assertNotIn("--ratio", creation)
                self.assertEqual(result["placement"], "pane")
                self.assertEqual(result["split_pane"], expected[1])
                self.assertEqual(result["direction"], chosen)
                self.assertEqual((result["column"], result["row"]), (2, 1 + len(roster)))
                self.assertIn(f"Auto placement: split {expected[1]} {chosen}", notice.getvalue())
            else:
                self.assertEqual(creation[:2], ("tab", "create"))
                self.assertEqual(result["placement"], "tab")
                self.assertIsNone(result["split_pane"])
                self.assertEqual((result["column"], result["row"]), (1, 1))
                self.assertTrue(result["auto"].startswith("new tab; every slot"))
            labels = {
                label
                for row in memory.rows(self.directory / "graph.json")
                for label in (row["source"], row["target"])
            }
            self.assertIn(f"auto: {result['auto']}", labels)
            store.write_json(self.directory / "graph.json", {"nodes": [], "links": []})
        store.write_json(self.directory / "session.json", {**self.meta, "crew": {}})

    def test_auto_placement_fills_a_crew_tab_before_opening_another(self):
        """The captain tab is full, so the next crew reuses the oldest crew tab with room."""
        created = {
            "pane": {
                "pane_id": "w1:p10",
                "tab_id": "w1:t2",
                "agent": "claude",
                "agent_status": "idle",
            },
            "agent": {"name": f"c-{self.meta['id'][:8]}-elizabeth", "agent_status": "working"},
        }
        meta = store.read_json(self.directory / "session.json")
        meta["crew"] = {
            "will": {"pane": "w1:p5", "tab": "w1:t1", "status": "started", "column": 2, "row": 1},
            "gibbs": {"pane": "w1:p7", "tab": "w1:t1", "status": "started", "column": 2, "row": 2},
            "jack": {"pane": "w1:p9", "tab": "w1:t2", "status": "started", "column": 1, "row": 1},
        }
        store.write_json(self.directory / "session.json", meta)

        def api(*call, **_):
            if call[:2] == ("pane", "list"):
                return {
                    "panes": [self.pane]
                    + [
                        {"pane_id": crew["pane"], "tab_id": crew["tab"]}
                        for crew in meta["crew"].values()
                    ]
                }
            return self.listing(*call) or created

        base = ("crew", "--agent", "claude", "--task", "review code", "--placement", "pane")
        with (
            patch.object(runtime, "herdr", side_effect=pane_stub(api)),
            patch.object(agents, "executable", return_value="/bin/claude"),
            patch.object(sys.stdin, "isatty", return_value=False),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as notice,
        ):
            agents.create_crew(self.args(*base, "--split-pane", "auto"), self.pane, self.project)

        result = json.loads(output.getvalue())
        self.assertEqual(result["placement"], "pane")
        self.assertEqual(result["split_pane"], "w1:p9")
        self.assertEqual(result["tab"], "w1:t2")
        self.assertEqual((result["column"], result["row"]), (2, 1))
        self.assertIn("Auto placement: split w1:p9", notice.getvalue())
        self.assertNotIn("new tab", notice.getvalue())


if __name__ == "__main__":
    unittest.main()

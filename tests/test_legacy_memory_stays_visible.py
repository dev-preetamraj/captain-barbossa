import contextlib
import io
import json
import unittest

from captain_barbossa import cli, memory
from captain_barbossa.foundation import sessions, store
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase


class LegacyMemoryVisibilityTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.directory, self.meta = sessions.session(self.project, self.pane, create=True)

    def args(self, *extra):
        return cli.parser().parse_args(["--session", self.meta["id"], "memory", *extra])

    def run_memory(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            memory.memory(self.args(*extra), self.pane, self.project)
        return output.getvalue()

    def test_legacy_fields_nodes_and_orphan_stay_visible_without_rewrite(self):
        graph = memory.empty_graph()
        graph["nodes"] = [
            {"id": "path:subject", "label": "subject", "extra": "kept"},
            {"id": "path:target", "label": "target"},
            {"id": "isolated", "label": "isolated"},
        ]
        graph["links"] = [
            {
                "source": "path:subject",
                "target": "path:target",
                "key": "different-key",
                "relation": "relates",
                "confidence": 0.5,
                "extra": "kept",
            },
            {"source": "missing", "target": "path:target", "relation": "orphan"},
        ]
        store.write_json(self.directory / "graph.json", graph)
        before = (self.directory / "graph.json").read_bytes()

        row = '[session] ["subject", "relates", "target"]'
        self.assertIn(row, self.run_memory("show"))
        self.assertIn(row, self.run_memory("show", "--all"))
        self.assertIn(row, self.run_memory("query", "RELATES"))
        self.assertEqual(json.loads(self.run_memory("show", "--json", "--scope", "session")), graph)
        self.assertEqual((self.directory / "graph.json").read_bytes(), before)

    def test_malformed_legacy_entries_are_skipped_without_losing_valid_facts(self):
        graph = memory.empty_graph()
        graph["nodes"] = [{"id": "s", "label": "subject"}, {"id": "t", "label": "target"}]
        graph["links"] = [{"source": "s", "target": "t", "relation": "relates"}]
        malformed_nodes = [None, [], {}, {"id": [], "label": "bad"}, {"id": "bad", "label": 1}]
        malformed_links = [
            None,
            [],
            {},
            {"source": [], "target": "t", "relation": "bad"},
            {"source": "s", "target": {}, "relation": "bad"},
            {"source": "s", "target": "t", "relation": []},
            {"source": "s", "target": "t", "relation": "bad", "key": []},
            {"source": "s", "target": "t", "relation": "bad", "confidence": True},
        ]
        path = self.directory / "graph.json"
        store.write_json(
            path,
            {
                **graph,
                "nodes": malformed_nodes + graph["nodes"] + malformed_nodes,
                "links": malformed_links + graph["links"] + malformed_links,
            },
        )
        before = path.read_bytes()

        for args in (("show",), ("show", "--all"), ("query", "relates")):
            with self.subTest(args=args):
                self.assertIn('[session] ["subject", "relates", "target"]', self.run_memory(*args))
        self.assertEqual(json.loads(self.run_memory("show", "--json", "--scope", "session")), graph)
        self.assertEqual(path.read_bytes(), before)

    def test_readding_legacy_fact_keeps_legacy_link_fields_in_json(self):
        graph = memory.empty_graph()
        graph["nodes"] = [
            {"id": "legacy-subject", "label": "subject"},
            {"id": "legacy-target", "label": "target"},
        ]
        legacy = {
            "source": "legacy-subject",
            "target": "legacy-target",
            "key": "legacy-key",
            "relation": "relates",
            "confidence": 0.25,
            "extra": "kept",
        }
        graph["links"] = [legacy]
        path = self.directory / "graph.json"
        store.write_json(path, graph)
        memory.add_memory(path, "subject", "relates", "target")

        combined = json.loads(self.run_memory("show", "--json", "--scope", "session"))

        self.assertEqual(combined["links"][0], legacy)
        self.assertEqual(len(combined["links"]), 2)
        self.assertEqual(
            [(row["source"], row["relation"], row["target"]) for row in memory.rows(path)],
            [("subject", "relates", "target")],
        )

    def test_show_all_prints_log_rows_before_rejected_legacy_graph(self):
        path = self.directory / "graph.json"
        memory.add_memory(path, "task", "has", "log fact")
        path.write_text("broken json", encoding="utf-8")

        with (
            contextlib.redirect_stdout(io.StringIO()) as output,
            self.assertRaisesRegex(CaptainError, "Cannot read memory"),
        ):
            memory.memory(self.args("show", "--all", "--scope", "session"), self.pane, self.project)

        self.assertIn('[session] ["task", "has", "log fact"]', output.getvalue().splitlines())


if __name__ == "__main__":
    unittest.main()

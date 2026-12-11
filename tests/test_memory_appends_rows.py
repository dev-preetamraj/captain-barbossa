import json
import os
import tempfile
import unittest
from itertools import islice
from pathlib import Path
from unittest.mock import patch

from captain_barbossa import memory
from captain_barbossa.foundation import store
from captain_barbossa.foundation.runtime import CaptainError


class MemoryLogTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.graph = self.root / "graph.json"
        self.log = self.root / "memory.jsonl"

    def fact_line(self, subject, relation, target):
        directory = self.root / f"fact-{len(list(self.root.glob('fact-*')))}"
        directory.mkdir()
        path = directory / "graph.json"
        memory.add_memory(path, subject, relation, target)
        return path.with_name("memory.jsonl").read_bytes().rstrip(b"\n")

    def test_add_leaves_legacy_graph_unchanged_and_appends_one_complete_fact(self):
        graph = memory.empty_graph()
        store.write_json(self.graph, graph)
        before = self.graph.read_bytes()

        memory.add_memory(self.graph, "task", "uses", "Python")

        self.assertEqual(self.graph.read_bytes(), before)
        records = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(records, [{"subject": "task", "relation": "uses", "object": "Python"}])

    def test_compact_fact_reads_as_the_original_graph_shape(self):
        self.log.write_text(
            json.dumps({"subject": "task", "relation": "uses", "object": "Python"}) + "\n"
        )
        graph = memory.empty_graph()
        graph["nodes"] = [
            {"id": memory.node_id(label), "label": label, "file_type": "memory"}
            for label in ("task", "Python")
        ]
        graph["links"] = [
            {
                "source": memory.node_id("task"),
                "target": memory.node_id("Python"),
                "key": "uses",
                "relation": "uses",
                "confidence": 1.0,
            }
        ]

        self.assertEqual(memory.read_scoped_graphs(self.root, scope="session")["session"], graph)
        self.assertEqual(
            list(memory.rows(self.graph)),
            [{**graph["links"][0], "source": "task", "target": "Python"}],
        )

    def test_repeated_triple_yields_once_at_its_newest_position(self):
        memory.add_memory(self.graph, "task", "has", "first")
        memory.add_memory(self.graph, "task", "has", "second")
        memory.add_memory(self.graph, "task", "has", "first")

        self.assertEqual(
            [(row["source"], row["relation"], row["target"]) for row in memory.rows(self.graph)],
            [("task", "has", "first"), ("task", "has", "second")],
        )

    def test_rows_skip_torn_malformed_and_over_limit_lines(self):
        old = self.fact_line("task", "has", "old")
        new = self.fact_line("task", "has", "new")
        oversized = b"{" + b'"x":"' + b"a" * memory.LINE_LIMIT + b'"}'
        self.log.write_bytes(old + b"\nnot json\n" + oversized + b"\n" + new + b'\n{"torn"')

        self.assertEqual([row["target"] for row in memory.rows(self.graph)], ["new", "old"])
        graph = memory.read_scoped_graphs(self.root, scope="session")["session"]
        self.assertEqual(len(graph["links"]), 2)

    def test_public_readers_skip_deeply_nested_json_and_keep_valid_neighbours(self):
        old = self.fact_line("task", "has", "old")
        new = self.fact_line("task", "has", "new")
        nested = b'{"deep":' + b"[" * 2000 + b"0" + b"]" * 2000 + b"}"
        self.log.write_bytes(old + b"\n" + nested + b"\n" + new + b"\n")

        self.assertEqual([row["target"] for row in memory.rows(self.graph)], ["new", "old"])
        graph = memory.read_scoped_graphs(self.root, scope="session")["session"]
        self.assertEqual(len(graph["links"]), 2)

    def test_add_repairs_only_the_torn_final_line(self):
        old = self.fact_line("task", "has", "old")
        self.log.write_bytes(old + b'\n{"torn"')

        memory.add_memory(self.graph, "task", "has", "new")

        self.assertEqual([row["target"] for row in memory.rows(self.graph)], ["new", "old"])

    def test_add_preserves_and_skips_complete_oversized_existing_line(self):
        oversized = b"{" + b'"x":"' + b"a" * memory.LINE_LIMIT + b'"}\n'
        self.log.write_bytes(oversized)

        memory.add_memory(self.graph, "task", "has", "new")

        self.assertTrue(self.log.read_bytes().startswith(oversized))
        self.assertEqual([row["target"] for row in memory.rows(self.graph)], ["new"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO support required")
    def test_fifo_append_fails_without_blocking_or_truncating(self):
        os.mkfifo(self.log)

        with self.assertRaisesRegex(CaptainError, rf"{self.log}.*not a regular file"):
            memory.add_memory(self.graph, "task", "has", "new")

        self.assertTrue(self.log.exists())

    def test_invalid_fact_shapes_are_skipped_by_rows_and_json(self):
        valid = self.fact_line("task", "has", "valid")
        invalid_node = {
            "subject": {"id": "subject-only"},
            "object": {"id": "target", "label": "target", "file_type": "memory"},
            "link": {
                "source": "subject-only",
                "target": "target",
                "key": "has",
                "relation": "has",
                "confidence": 1.0,
            },
        }
        partial_link = {
            "subject": {"id": "subject", "label": "subject", "file_type": "memory"},
            "object": {"id": "target", "label": "target", "file_type": "memory"},
            "link": {"source": "subject", "relation": "has"},
        }
        string_endpoints = {
            "subject": "subject",
            "object": "target",
            "link": {
                "source": "subject",
                "target": "target",
                "key": "has",
                "relation": "has",
                "confidence": 1.0,
            },
        }
        standalone_node = {
            "node": {"id": "standalone", "label": "standalone", "file_type": "memory"}
        }
        self.log.write_bytes(
            valid
            + b"\n"
            + json.dumps(invalid_node).encode()
            + b"\n"
            + json.dumps(partial_link).encode()
            + b"\n"
            + json.dumps(string_endpoints).encode()
            + b"\n"
            + json.dumps(standalone_node).encode()
            + b'\n{"subject":"task","relation":[],"object":"invalid"}\n'
            + b'{"subject":null,"relation":"has","object":"invalid"}\n'
            + b'{"subject":"task","relation":"has","object":42}\n'
        )

        self.assertEqual([row["target"] for row in memory.rows(self.graph)], ["valid"])
        graph = memory.read_scoped_graphs(self.root, scope="session")["session"]
        self.assertEqual(len(graph["nodes"]), 2)
        self.assertEqual(len(graph["links"]), 1)

    def test_bounded_rows_do_not_open_legacy_graph_when_log_fills_limit(self):
        memory.add_memory(self.graph, "task", "has", "one")
        memory.add_memory(self.graph, "task", "has", "two")

        with patch.object(memory, "read_graph", side_effect=AssertionError("legacy opened")):
            selected = list(islice(memory.rows(self.graph), 2))

        self.assertEqual([row["target"] for row in selected], ["two", "one"])

    def test_old_session_graph_stays_readable_without_being_written(self):
        graph = memory.empty_graph()
        graph["nodes"] = [{"id": "s", "label": "task"}, {"id": "t", "label": "done"}]
        graph["links"] = [{"source": "s", "target": "t", "relation": "is"}]
        store.write_json(self.graph, graph)
        before = self.graph.read_bytes(), self.graph.stat().st_mtime_ns

        self.assertEqual(next(memory.rows(self.graph))["target"], "done")

        self.assertEqual((self.graph.read_bytes(), self.graph.stat().st_mtime_ns), before)


if __name__ == "__main__":
    unittest.main()

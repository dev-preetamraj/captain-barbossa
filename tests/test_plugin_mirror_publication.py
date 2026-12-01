"""Plugin mirror: wholesale generations, kept on failure, pinned by sessions, collected."""

import json
import stat
import threading
from pathlib import Path

from captain_barbossa.commands import plugins
from captain_barbossa.foundation import store
from captain_barbossa.foundation.runtime import CaptainError
from tests.home_isolation import SessionCase
from tests.plugin_fixture import FakePlugin, clear_settings, register, snapshot, unregister


class MirrorPublicationTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(unregister)
        self.plugin = FakePlugin(self.root)
        register(self.plugin)
        self.mirror = plugins.directory("example")

    def generations(self):
        return sorted(path.name for path in (self.mirror / "generations").iterdir())

    def files(self, generation):
        root = self.mirror / "generations" / generation
        return {
            str(path.relative_to(root)): path.read_text()
            for path in root.rglob("*")
            if path.is_file() and path.name != "manifest.json"
        }

    def test_publication_replaces_the_whole_snapshot(self):
        first = plugins.sync("example")
        self.assertEqual(
            self.files(first),
            {"context/captain.md": "captain context\n", "context/crew.md": "crew context\n"},
        )
        self.plugin.script(sync=snapshot(captain="new\n", crew=None))
        second = plugins.sync("example")
        self.assertNotEqual(first, second)
        self.assertEqual(self.files(second), {"context/captain.md": "new\n"})
        pointer = plugins.pointer("example")
        self.assertEqual(pointer["generation"], second)
        self.assertEqual(pointer["server_id"], "host")
        self.assertEqual(self.generations(), [second])

    def test_failure_keeps_the_current_generation_and_records_why(self):
        current = plugins.sync("example")
        for reply, code in (
            ({"ok": False, "error": {"code": "login_required", "message": "x"}}, "login_required"),
            ({"_exit": 3}, "plugin_exit"),
            ({"_raw": "not json"}, "bad_response"),
            ({"ok": True}, "invalid_manifest"),
            (
                {**snapshot(), "files": [{"path": "../x", "roles": ["crew"], "text": ""}]},
                "invalid_manifest",
            ),
            ({**snapshot(), "expires_at": "tomorrow"}, "invalid_manifest"),
            ({**snapshot(), "server_id": ""}, "invalid_manifest"),
            (snapshot(crew="bell\x07"), "invalid_context"),
            (snapshot(crew="x" * (16 * 1024)), "context_too_large"),
        ):
            with self.subTest(code=code, reply=str(reply)[:60]):
                self.plugin.script(sync=reply)
                with self.assertRaises(plugins.PluginError) as caught:
                    plugins.sync("example")
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(plugins.pointer("example")["generation"], current)
                self.assertEqual(self.generations(), [current])
                self.assertEqual(store.read_json(self.mirror / "status.json")["error"], code)
                self.assertEqual([p.name for p in self.mirror.glob(".tmp-*")], [])

    def test_context_budget_accepts_exact_maximum_and_keeps_it_on_overflow(self) -> None:
        settings = Path.home() / ".captain" / "settings.toml"
        registration = settings.read_text(encoding="utf-8")
        maximum = 30 * 1024
        settings.write_text(f"{registration}context_max_bytes = {maximum}\n", encoding="utf-8")
        clear_settings()
        overhead = 1 + len(
            plugins.render("example", snapshot(crew="")["files"], "crew", 0, True).encode()
        )
        body = "x" * (maximum - overhead)
        self.plugin.script(sync=snapshot(crew=body))
        generation = plugins.sync("example")
        self.assertIn(body, plugins.section("example", generation, "crew"))

        self.plugin.script(sync=snapshot(crew=body + "x"))
        with self.assertRaises(plugins.PluginError) as caught:
            plugins.sync("example")
        self.assertEqual(caught.exception.code, "context_too_large")
        self.assertEqual(self.generations(), [generation])
        self.assertEqual(plugins.pointer("example")["generation"], generation)

    def test_context_budget_refuses_out_of_range_home_overrides(self) -> None:
        generation = plugins.sync("example")
        settings = Path.home() / ".captain" / "settings.toml"
        registration = settings.read_text(encoding="utf-8")
        for budget in (0, 30 * 1024 + 1):
            with self.subTest(budget=budget):
                settings.write_text(
                    f"{registration}context_max_bytes = {budget}\n", encoding="utf-8"
                )
                clear_settings()
                with self.assertRaises(plugins.PluginError) as caught:
                    plugins.sync("example")
                self.assertEqual(caught.exception.code, "invalid_context_budget")
                self.assertEqual(plugins.pointer("example")["generation"], generation)

    def test_removing_an_inline_table_registration_is_refused_before_any_change(self):
        plugins.sync("example")
        settings = Path.home() / ".captain" / "settings.toml"
        settings.write_text(
            f'plugins = {{ example = {{ command = "{self.plugin.path}", required = false }} }}\n',
            encoding="utf-8",
        )
        clear_settings()
        before = settings.read_bytes()
        artifacts = sorted(path.name for path in self.mirror.rglob("*"))
        with self.assertRaisesRegex(CaptainError, "by hand"):
            plugins.remove("example")
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.mirror.rglob("*")), artifacts)

    def test_a_missed_deadline_is_a_timeout_failure(self):
        current = plugins.sync("example")
        self.plugin.script(sync={**snapshot(), "_sleep": 5})
        self.enterContext(
            __import__("unittest.mock").mock.patch.dict(plugins.DEADLINES, {"sync": 0.5})
        )
        with self.assertRaises(plugins.PluginError) as caught:
            plugins.sync("example")
        self.assertEqual(caught.exception.code, "timeout")
        self.assertEqual(plugins.pointer("example")["generation"], current)

    def test_a_held_lock_skips_the_sync(self):
        with store.lock(self.mirror / "lock"):
            with self.assertRaisesRegex(store.CaptainError, "lock"):
                plugins.sync("example")
        self.assertEqual(self.plugin.requests(), [])

    def test_crash_leftovers_are_collected_and_never_served(self):
        current = plugins.sync("example")
        (self.mirror / ".tmp-dead").mkdir()
        (self.mirror / "generations" / "0-orphan").mkdir()
        latest = plugins.sync("example")
        self.assertNotEqual(current, latest)
        self.assertEqual(self.generations(), [latest])
        self.assertEqual(list(self.mirror.glob(".tmp-*")), [])

    def test_pinned_generations_survive_until_their_session_is_gone(self):
        session = self.root / "session-a"
        session.mkdir()
        pinned = plugins.sync("example")
        plugins.pin("example", pinned, session)
        middle = plugins.sync("example")
        latest = plugins.sync("example")
        self.assertEqual(self.generations(), sorted([pinned, latest]))
        self.assertNotIn(middle, self.generations())
        session.rmdir()
        plugins.sync("example")
        self.assertNotIn(pinned, self.generations())
        self.assertEqual(list((self.mirror / "refs").iterdir()), [])

    def test_pin_retries_when_collection_won_the_race(self):
        session = self.root / "session-b"
        session.mkdir()
        gone = plugins.sync("example")
        latest = plugins.sync("example")
        self.assertEqual(plugins.pin("example", gone, session), latest)

    def test_pin_waits_while_collection_holds_the_refs(self):
        session = self.root / "session-c"
        session.mkdir()
        generation = plugins.sync("example")
        result = []
        with store.lock(self.mirror / "refs.lock"):
            worker = threading.Thread(
                target=lambda: result.append(plugins.pin("example", generation, session))
            )
            worker.start()
            worker.join(0.3)
            self.assertTrue(worker.is_alive())
        worker.join(5)
        self.assertEqual(result, [generation])

    def test_paths_that_cannot_publish_are_refused_before_writing(self):
        for files in (
            [{"path": "a\x00b", "roles": ["crew"], "text": "x"}],
            [{"path": "a\x1bb", "roles": ["crew"], "text": "x"}],
            [{"path": "manifest.json", "roles": ["crew"], "text": "x"}],
            [
                {"path": "a", "roles": ["crew"], "text": "x"},
                {"path": "a/b", "roles": ["crew"], "text": "x"},
            ],
            [
                {"path": "a/b", "roles": ["crew"], "text": "x"},
                {"path": "a", "roles": ["crew"], "text": "x"},
            ],
        ):
            with self.subTest(files=files):
                self.plugin.script(sync={**snapshot(), "files": files})
                with self.assertRaises(plugins.PluginError) as caught:
                    plugins.sync("example")
                self.assertEqual(caught.exception.code, "invalid_manifest")
                self.assertEqual(plugins.status("example")["error"], "invalid_manifest")

    def test_output_past_the_cap_is_cut_while_reading(self):
        script = self.root / "flood"
        script.write_text("#!/bin/sh\ncat >/dev/null\nexec yes xxxxxxxxxxxxxxxxxxxxxxxxxxxx\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        with self.assertRaises(plugins.PluginError) as caught:
            plugins.invoke({"command": str(script)}, plugins.request("hello", {}))
        self.assertEqual(caught.exception.code, "bad_response")

    def test_an_empty_generation_is_current_and_injects_nothing(self):
        plugins.sync("example")
        self.plugin.script(sync={**snapshot(), "files": []})
        wipe = plugins.sync("example")
        self.assertEqual(plugins.pointer("example")["generation"], wipe)
        self.assertEqual(self.generations(), [wipe])
        self.assertEqual(plugins.section("example", wipe, "captain"), "")

    def test_server_id_is_opaque_and_returned_on_the_next_sync(self):
        plugins.sync("example")
        self.plugin.script(sync=snapshot(server="https://other.example/a b?c"))
        plugins.sync("example")
        self.assertEqual(plugins.pointer("example")["server_id"], "https://other.example/a b?c")
        requests = [r for r in self.plugin.requests() if r["call"] == "sync"]
        self.assertEqual([r["server_id"] for r in requests], [None, "host"])

    def test_status_reports_freshness_without_calling_the_plugin(self):
        plugins.sync("example")
        calls = len(self.plugin.requests())
        report = plugins.status("example")
        self.assertEqual(report["server_id"], "host")
        self.assertFalse(report["stale"])
        self.assertFalse(report["expired"])
        self.assertIsNone(report["error"])
        self.assertEqual(
            report["bytes"]["captain"],
            len(plugins.section("example", report["generation"], "captain").encode()),
        )
        self.assertEqual(len(self.plugin.requests()), calls)
        json.dumps(report)

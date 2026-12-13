import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from captain_barbossa.foundation import store
from captain_barbossa.workspace import app_panel


class ReleaseNotesMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "herdr"
        self.changelog = Path(temp.name) / "CHANGELOG.md"
        self.path = self.home / "data/captain-crew/release.json"
        self.enterContext(mock.patch.object(app_panel, "CHANGELOG", self.changelog))
        self.enterContext(mock.patch.object(app_panel, "__version__", "2.3.4"))

        layout = self.home / "layouts/main.json"
        layout.parent.mkdir(parents=True)
        layout.write_text(
            json.dumps(
                {
                    "children": [
                        {
                            "id": "sidebar",
                            "children": [
                                {
                                    "id": "agents",
                                    "type": "block",
                                    "content": {"mod": "sheet-side", "props": {"part": "agents"}},
                                }
                            ],
                        },
                        {"content": {"mod": "sheet-tabs"}},
                        {"id": "changes"},
                        {
                            "id": "main",
                            "type": "block",
                            "content": {"tab": "active", "pane": {"header": {"height": 30}}},
                        },
                        {
                            "id": "panel",
                            "children": [{"id": "panel-body", "type": "stack", "children": []}],
                        },
                    ]
                }
            )
        )
        for name, source in (("tabs", "main.js"), ("side", "agents.js")):
            mod = self.home / f"mods/sheet-{name}"
            mod.mkdir(parents=True)
            (mod / "mod.json").write_text("{}")
            patches = json.loads((app_panel.ASSETS / f"captain-{name}/patches.json").read_text())
            (mod / source).write_text("\n".join(old for old, _ in patches))

    def test_installs_only_the_exact_captain_version_body_atomically(self):
        notes = "### Added\n\n- **One** detail.\n  Continued.\n\n### Fixed\n\n- Another."
        self.changelog.write_text(
            "# Changelog\n\n## [Unreleased]\n\nUnreleased.\n\n"
            "## [2.3.40] - 2026-01-03\n\nNewer.\n\n"
            f"## [2.3.4] - 2026-01-02\n\n{notes}\n\n"
            "## [2.3.3] - 2026-01-01\n\nOlder.\n",
            encoding="utf-8",
        )
        with mock.patch.object(store.os, "replace", wraps=store.os.replace) as replace:
            self.assertTrue(app_panel.install(self.home, "herdr-9.0"))
            sources = [Path(src) for (src, dst), _ in replace.call_args_list if dst == self.path]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].parent, self.path.parent)
        self.assertNotEqual(sources[0], self.path)
        self.assertEqual(json.loads(self.path.read_text()), {"version": "2.3.4", "notes": notes})

    def test_absent_unreadable_or_empty_notes_do_not_fail_install(self):
        for content in (None, b"\xff", b"## [Unreleased]\n\nNot a release", b"## [2.3.4]\n\n"):
            with self.subTest(content=content):
                if content is not None:
                    self.changelog.write_bytes(content)
                self.assertTrue(app_panel.install(self.home, "herdr-9.0"))
                self.assertEqual(
                    json.loads(self.path.read_text()), {"version": "2.3.4", "notes": None}
                )

    def test_only_updates_owned_unmodified_release_metadata(self):
        self.assertTrue(app_panel.install(self.home, "herdr-9.0"))
        self.changelog.write_text("## [2.3.5]\n\n- New notes.\n", encoding="utf-8")
        with mock.patch.object(app_panel, "__version__", "2.3.5"):
            self.assertTrue(app_panel.install(self.home, "herdr-9.0"))
            self.assertEqual(
                json.loads(self.path.read_text()), {"version": "2.3.5", "notes": "- New notes."}
            )
        self.path.write_text("personal edit")
        manifest = self.home / app_panel.MANIFEST
        before = manifest.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(app_panel.install(self.home, "herdr-10.0"))
        self.assertEqual(self.path.read_text(), "personal edit")
        self.assertEqual(manifest.read_bytes(), before)

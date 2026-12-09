import json
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr
from fnmatch import fnmatchcase
from importlib.resources import files
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from captain_barbossa.foundation.runtime import CaptainError
from captain_barbossa.native import skill_profiles


class SkillProfileLoadingTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = temp / "home"
        self.personal = self.home / ".captain" / "profiles"
        self.personal.mkdir(parents=True)
        self.builtins = temp / "package" / "profiles"
        self.builtins.mkdir(parents=True)
        self.enterContext(patch.object(skill_profiles, "files", return_value=self.builtins.parent))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(
            patch.object(skill_profiles.config, "project_settings", return_value=None)
        )
        self.addCleanup(skill_profiles.config.settings.cache_clear)

    def put(self, directory, stem, *, body="Follow the rule.", source="", **overrides):
        data = dict(revision=1, use_when="A matching task", body=body)
        data.update(overrides)
        text = "\n".join(
            f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in data.items()
        )
        (directory / f"{stem}.toml").write_text(text + "\n" + source, encoding="utf-8")

    def test_load_returns_rendered_section_and_index_lists_use_when(self):
        self.put(self.builtins, "writing")
        self.put(self.personal, "bugs", use_when="Investigating bugs")
        self.assertEqual(
            skill_profiles.load("writing"),
            skill_profiles.Profile(
                "writing",
                1,
                "A matching task",
                "## Skill profile: writing (revision 1)\n\nFollow the rule.\n",
                "builtin",
            ),
        )
        self.assertEqual(skill_profiles.load("bugs").origin, "personal")
        self.assertEqual(
            skill_profiles.index(), "bugs: Investigating bugs\nwriting: A matching task"
        )

    def test_bundled_profiles_fit_the_default_budget_and_ship_attribution(self):
        native = "captain_barbossa.native"
        profiles = {
            path.name: path
            for path in files(native).joinpath("profiles").iterdir()
            if path.name.endswith(".toml")
        }
        self.assertIn("writing.toml", profiles)
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        metadata = tomllib.loads(project.read_text(encoding="utf-8"))
        self.assertIn("THIRD_PARTY_NOTICES.md", metadata["project"]["license-files"])
        patterns = metadata["tool"]["setuptools"]["package-data"][native]
        with patch.object(skill_profiles, "files", files):
            for filename, path in profiles.items():
                with self.subTest(filename=filename):
                    self.assertTrue(any(fnmatchcase(f"profiles/{filename}", p) for p in patterns))
                    self.assertTrue(tomllib.loads(path.read_text(encoding="utf-8"))["sources"])
                    profile = skill_profiles.load(filename.removesuffix(".toml"))
                    self.assertEqual(profile.origin, "builtin")

    def test_personal_may_not_reuse_a_builtin_name(self):
        self.put(self.builtins, "writing")
        self.put(self.personal, "writing", use_when="Personal selector")
        warnings = StringIO()
        with redirect_stderr(warnings):
            self.assertEqual(skill_profiles.index(), "writing: A matching task")
        self.assertIn(str(self.personal / "writing.toml"), warnings.getvalue())
        with self.assertRaisesRegex(CaptainError, "may not reuse a built-in name"):
            skill_profiles.load("writing")

    def test_unknown_name_including_a_path(self):
        self.put(self.personal, "custom")
        for name in ("missing", "../profiles/custom"):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(CaptainError, "Unknown skill profile"),
            ):
                skill_profiles.load(name)

    def test_invalid_fields_and_filenames(self):
        cases = (
            ("bad", {"revision": True}, "revision must be an integer"),
            ("bad", {"use_when": "First\nsecond"}, "use_when must be one line"),
            ("bad", {"use_when": "Trailing newline\n"}, "use_when must be one line"),
            ("bad", {"body": " "}, "body must be a nonempty string"),
            ("bad", {"summary": "Old schema"}, "unknown fields: summary"),
            ("bad", {"name": "bad"}, "unknown fields: name"),
            ("Uppercase", {}, "filename stem must start"),
        )
        for filename, kwargs, message in cases:
            self.put(self.personal, filename, **kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(CaptainError, message):
                skill_profiles.load(filename)

    def test_sources_are_ignored_at_runtime(self):
        self.put(self.builtins, "writing", source="\n[sources]\nanything = true\n")
        self.assertEqual(skill_profiles.load("writing").name, "writing")

    def test_use_when_byte_limit(self):
        limit = skill_profiles._USE_WHEN_MAX_BYTES
        allowed = "é" * (limit // 2) + "a" * (limit % 2)
        self.put(self.personal, "valid", use_when=allowed)
        self.put(self.personal, "oversized", use_when=allowed + "a")
        self.assertEqual(skill_profiles.load("valid").use_when, allowed)
        with self.assertRaisesRegex(CaptainError, "use_when exceeds the .*byte limit"):
            skill_profiles.load("oversized")
        with redirect_stderr(StringIO()) as warnings:
            self.assertEqual(skill_profiles.index(), f"valid: {allowed}")
        self.assertIn("oversized.toml", warnings.getvalue())

    def test_invalid_personal_file_is_skipped_in_index_but_fails_when_selected(self):
        path = self.personal / "invalid.toml"
        path.write_text("not TOML", encoding="utf-8")
        self.put(self.personal, "valid")
        self.put(self.builtins, "writing")
        self.assertEqual(skill_profiles.load("valid").name, "valid")
        warnings = StringIO()
        with redirect_stderr(warnings):
            self.assertEqual(
                skill_profiles.index(), "valid: A matching task\nwriting: A matching task"
            )
        self.assertEqual(len(warnings.getvalue().splitlines()), 1)
        self.assertIn(str(path), warnings.getvalue())
        with self.assertRaisesRegex(CaptainError, "Invalid skill profile 'invalid'"):
            skill_profiles.load("invalid")

    def test_invalid_builtin_fails_the_index(self):
        self.put(self.builtins, "invalid", revision=True)
        with self.assertRaisesRegex(CaptainError, "revision must be an integer"):
            skill_profiles.index()

    def test_full_index_counts_utf8_and_reserves_space_for_builtins(self):
        self.put(self.builtins, "z", use_when="é")
        self.put(self.personal, "a", use_when="éé")
        self.put(self.personal, "b", use_when="é")
        expected = "b: é\nz: é"
        limit = len(expected.encode("utf-8"))
        with patch.object(skill_profiles, "_INDEX_MAX_BYTES", limit):
            with redirect_stderr(StringIO()) as warnings:
                self.assertEqual(skill_profiles.index(), expected)
        self.assertIn("a.toml", warnings.getvalue())
        self.assertIn("index exceeds", warnings.getvalue())
        self.assertEqual(skill_profiles.load("a").use_when, "éé")

    def test_builtin_index_overflow_fails(self):
        self.put(self.builtins, "a", use_when="é")
        self.put(self.builtins, "b", use_when="é")
        limit = len("a: é\nb: é".encode("utf-8")) - 1
        with (
            patch.object(skill_profiles, "_INDEX_MAX_BYTES", limit),
            self.assertRaisesRegex(CaptainError, r"b\.toml: skill profile index exceeds"),
        ):
            skill_profiles.index()

    def test_size_is_rendered_utf8_including_heading(self):
        self.put(self.personal, "unicode", body="é" * 20)
        rendered = skill_profiles.load("unicode").text
        size = len(rendered.encode())
        settings = self.home / ".captain" / "settings.toml"
        settings.write_text(f"[profiles]\nmax_bytes = {size}\n", encoding="utf-8")
        skill_profiles.config.settings.cache_clear()
        self.assertEqual(skill_profiles.load("unicode").text, rendered)
        settings.write_text(f"[profiles]\nmax_bytes = {size - 1}\n", encoding="utf-8")
        skill_profiles.config.settings.cache_clear()
        with self.assertRaisesRegex(CaptainError, rf"is {size} bytes \(limit {size - 1}\)"):
            skill_profiles.load("unicode")

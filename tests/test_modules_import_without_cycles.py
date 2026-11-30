"""The package's internal imports form a layered graph: no module reaches itself again."""

import ast
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "captain_barbossa"
LAYERS = {
    "": 0,
    "foundation": 0,
    "transport": 1,
    "native": 2,
    "checkout": 2,
    "lifetime": 2,
    "protocol_view": 2,
    "coordination": 3,
    "workspace": 4,
    "lifecycle": 4,
    "memory": 4,
    "commands": 5,
    "cli": 6,
    "__main__": 7,
}


def imports(package: Path = PACKAGE) -> dict[str, set[str]]:
    paths = {}
    for path in package.rglob("*.py"):
        parts = path.relative_to(package.parent).with_suffix("").parts
        name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        paths[name] = path
    graph = {}
    for name, path in paths.items():
        found = set()
        parent = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                parts = parent.split(".")
                base = ".".join(parts[: len(parts) - node.level + 1]) if node.level else ""
                base = ".".join(part for part in (base, node.module) if part)
                for alias in node.names:
                    target = f"{base}.{alias.name}"
                    found.add(target if target in paths else base)
        graph[name] = (found & paths.keys()) - {name}
    return graph


def cycle(graph):
    """One import cycle as a module path, or None."""
    state, trail = {}, []

    def visit(module):
        state[module] = "open"
        trail.append(module)
        for target in sorted(graph[module]):
            if state.get(target) == "open":
                return trail[trail.index(target) :] + [target]
            if target not in state and (found := visit(target)):
                return found
        state[module] = "done"
        trail.pop()
        return None

    for module in sorted(graph):
        if module not in state and (found := visit(module)):
            return found
    return None


def upward(graph, layers=LAYERS):
    ranks = {
        name: layers[name.removeprefix("captain_barbossa").lstrip(".").split(".")[0]]
        for name in graph
    }
    return [
        (source, target)
        for source in graph
        for target in graph[source]
        if ranks[source] < ranks[target]
    ]


class ModuleImportCycleTests(unittest.TestCase):
    def test_no_module_imports_itself_through_another(self):
        found = cycle(imports())
        self.assertIsNone(found, " -> ".join(found or ()))

    def test_imports_stay_within_or_below_their_dependency_layer(self):
        self.assertEqual(upward(imports()), [])

    def test_the_check_finds_a_planted_upward_edge(self):
        self.assertEqual(
            upward(
                {
                    "captain_barbossa.foundation.a": {"captain_barbossa.cli"},
                    "captain_barbossa.cli": set(),
                }
            ),
            [("captain_barbossa.foundation.a", "captain_barbossa.cli")],
        )

    def test_subpackages_have_empty_initializers(self):
        for directory in {path.parent for path in PACKAGE.rglob("*.py")} - {PACKAGE}:
            with self.subTest(package=directory.name):
                self.assertEqual((directory / "__init__.py").read_bytes(), b"")

    def test_the_check_finds_a_planted_cycle(self):
        self.assertEqual(cycle({"a": {"b"}, "b": {"a"}}), ["a", "b", "a"])

    def test_nested_relative_and_local_absolute_imports_form_a_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "example"
            nested = package / "nested"
            nested.mkdir(parents=True)
            (package / "__init__.py").touch()
            (nested / "__init__.py").touch()
            (package / "a.py").write_text("from .nested import a\n")
            (nested / "a.py").write_text("from .. import b\n")
            (package / "b.py").write_text("def f():\n    import example.a\n")
            graph = imports(package)
        self.assertEqual(graph["example.a"], {"example.nested.a"})
        self.assertEqual(graph["example.nested.a"], {"example.b"})
        self.assertEqual(cycle(graph), ["example.a", "example.nested.a", "example.b", "example.a"])

    def test_absolute_from_import_resolves_modules_not_attributes(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "example"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "a.py").write_text("from example.b import value\n")
            (package / "b.py").write_text("value = 1\n")
            graph = imports(package)
        self.assertEqual(graph["example.a"], {"example.b"})


if __name__ == "__main__":
    unittest.main()

"""Static regression for shipped from-import names, including lazy imports."""
import ast
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import tokenize
import unittest


APP = Path(__file__).resolve().parents[1] / "app"
PACKAGES = ("qfsky", "bot")
# Prefer the source under app/; also resolve modules supplied by the packaged
# overlay and the local script/support paths, without importing or running them.
LOCAL_ROOTS = (APP, APP / "escort-v31-server", APP / "bot", APP / "src",
               APP / "launcher", APP / "tools")
KNOWN_MISSING = ()


@dataclass(frozen=True)
class ImportName:
    source: str
    line: int
    module: str
    name: str
    found: bool

    @property
    def key(self):
        return self.source, self.module, self.name

    def __str__(self):
        return f"{self.source}:{self.line}: from {self.module} import {self.name}"


def _is_import_error(node):
    if isinstance(node, ast.Tuple):
        return any(_is_import_error(item) for item in node.elts)
    return (
        isinstance(node, ast.Name) and node.id == "ImportError"
        or isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name) and node.value.id == "builtins"
        and node.attr == "ImportError"
    )


class _Imports(ast.NodeVisitor):
    def __init__(self):
        self.nodes = []
        self.protected = False

    def visit_ImportFrom(self, node):
        if not self.protected:
            self.nodes.append(node)

    def visit_Try(self, node):
        # Only the try body is handled, not its else/finally or except suites.
        outer = self.protected
        self.protected = outer or any(_is_import_error(h.type) for h in node.handlers)
        for stmt in node.body:
            self.visit(stmt)
        self.protected = outer
        for stmt in (*node.handlers, *node.orelse, *node.finalbody):
            self.visit(stmt)

    visit_TryStar = visit_Try

    def visit_FunctionDef(self, node):
        # The function body is executed by its caller, not by its definition.
        outer = self.protected
        self.protected = False
        for stmt in node.body:
            self.visit(stmt)
        self.protected = outer

    visit_AsyncFunctionDef = visit_FunctionDef


def _target_names(node):
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, (ast.Tuple, ast.List)):
        for item in node.elts:
            yield from _target_names(item)
    elif isinstance(node, ast.Starred):
        yield from _target_names(node.value)


def _all_names(node):
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        for item in node.elts:
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                yield item.value
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        yield from _all_names(node.left)
        yield from _all_names(node.right)


def _module_names(module):
    names = set()

    def visit_scope(stmt):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(stmt.name)
            return
        if isinstance(stmt, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in stmt.names)
        elif isinstance(stmt, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in stmt.names if alias.name != "*")
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            if stmt.value is None:  # A bare annotation does not bind a name.
                return
            targets = stmt.targets if isinstance(stmt, ast.Assign) else (stmt.target,)
            bound = {name for target in targets for name in _target_names(target)}
            names.update(bound)
            if "__all__" in bound:
                names.update(_all_names(stmt.value))
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            names.update(_target_names(stmt.target))
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                names.update(_target_names(item.optional_vars))
        # Walk control-flow suites at module scope, never class/function bodies.
        for child in ast.iter_child_nodes(stmt):
            if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case)):
                visit_scope(child)

    for stmt in module.body:
        visit_scope(stmt)
    return names


def _source_for(parts):
    namespace = None
    for root in LOCAL_ROOTS:
        path = root.joinpath(*parts)
        init = path / "__init__.py"
        if init.is_file():
            return init, True
        file = path.with_suffix(".py")
        if file.is_file():
            return file, False
        if namespace is None and path.is_dir():
            namespace = path
    return (namespace, True) if namespace is not None else (None, False)


def _module_parts(importer, node):
    suffix = tuple(node.module.split(".")) if node.module else ()
    if node.level == 0:
        return suffix
    package = importer.parent.relative_to(APP).parts
    if node.level > len(package):
        return ()
    return package[:len(package) - node.level + 1] + suffix


def scan_import_names():
    parsed = {}
    exports = {}
    locations = {}
    checked = []

    def parse(path):
        if path not in parsed:
            with tokenize.open(path) as stream:
                parsed[path] = ast.parse(stream.read(), filename=str(path))
        return parsed[path]

    def locate(parts):
        if parts not in locations:
            locations[parts] = _source_for(parts)
        return locations[parts]

    for package in PACKAGES:
        for source in sorted((APP / package).rglob("*.py")):
            imports = _Imports()
            imports.visit(parse(source))
            for node in imports.nodes:
                parts = _module_parts(source, node)
                if not parts:
                    continue
                target, is_package = locate(parts)
                if target is None:
                    continue
                if target not in exports:
                    exports[target] = _module_names(parse(target)) if target.is_file() else set()
                for alias in node.names:
                    if alias.name == "*":
                        continue  # A wildcard does not name a specific export.
                    found = alias.name in exports[target]
                    if not found and is_package:
                        child, _ = locate((*parts, alias.name))
                        found = child is not None
                    checked.append(ImportName(source.relative_to(APP).as_posix(), node.lineno,
                                              ".".join(parts), alias.name, found))
    return checked


class ImportNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checked = scan_import_names()

    def test_prepare_current_long_import_name(self):
        edge = ("qfsky/connection0167.py", "qfsky.map_long0167.load_current_capture",
                "expected_netversion_for_capture")
        matching = [item for item in self.checked if item.key == edge]
        self.assertTrue(matching, "The repaired lazy import must be in the checked scope")
        self.assertTrue(all(item.found for item in matching), "\n".join(map(str, matching)))

    def test_no_unlisted_missing_import_names(self):
        missing = [item for item in self.checked if not item.found]
        self.assertEqual(Counter(item.key for item in missing), Counter(KNOWN_MISSING),
                         "Missing local import names:\n" + "\n".join(map(str, missing)))


if __name__ == "__main__":
    unittest.main()

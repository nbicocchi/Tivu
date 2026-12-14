import ast
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE = _ROOT / "src/tivu"
_SERVICE_MODULES = {
    "archive", "chatgpt", "genres", "guide", "llm", "pipeline", "planning",
    "recommendations", "recorder", "scheduler", "sources",
}
_IO_MODULES = {"sqlite3", "subprocess", "socket", "urllib.request", "fcntl", "uvicorn"}


def _raw_imports(module):
    return {
        name for name in _imports(module)
        if any(name == raw or name.startswith(raw + ".") for raw in _IO_MODULES)
    }


def _imports(module):
    tree = ast.parse((_SOURCE / f"{module}.py").read_text())

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                yield node.module
            else:
                yield from (alias.name for alias in node.names)


class StructureTests(unittest.TestCase):
    def test_function_names(self):
        for directory in (_SOURCE, _ROOT / "tests"):
            for path in directory.rglob("*.py"):
                for node in ast.walk(ast.parse(path.read_text())):
                    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue

                    with self.subTest(path=path.name, function=node.name):
                        self.assertLess(len(node.name), 30)

    def test_no_boolean_defaults(self):
        for path in _SOURCE.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue

                defaults = [*node.args.defaults, *node.args.kw_defaults]

                with self.subTest(path=path.name, function=node.name):
                    self.assertFalse(any(
                        isinstance(value, ast.Constant) and isinstance(value.value, bool)
                        for value in defaults
                    ))

    def test_raw_io_stays_in_drivers(self):
        for module in sorted(_SERVICE_MODULES | {"webserver", "desktop"}):
            with self.subTest(module=module):
                self.assertEqual(_raw_imports(module), set())

    def test_layer_boundaries(self):
        transport = {"webserver", "desktop"}
        drivers = {path.stem for path in _SOURCE.glob("*_driver.py")}
        transport_blocked = (_SERVICE_MODULES - {"recorder"}) | drivers | {"storage", "oauth", "credentials"}
        boundaries = {
            **dict.fromkeys(transport, transport_blocked),
            "webserver": transport_blocked - {"http_driver"},
            **dict.fromkeys(_SERVICE_MODULES, transport | {"runtime"}),
            "storage": _SERVICE_MODULES | transport,
        }

        for module, blocked in sorted(boundaries.items()):
            with self.subTest(module=module):
                self.assertEqual(set(_imports(module)) & blocked, set())

import ast
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE = _ROOT / "src/tivu"
_SERVICE_MODULES = ("recorder", "guide", "scheduler", "encoding", "planning", "recommendations", "genres")
_IO_MODULES = {"sqlite3", "subprocess", "socket", "urllib.request", "fcntl"}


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

    def test_services_hide_raw_io(self):
        for module in _SERVICE_MODULES:
            tree = ast.parse((_SOURCE / f"{module}.py").read_text())

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports = {alias.name for alias in node.names}
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    imports = {node.module or ""}
                else:
                    continue

                with self.subTest(module=module):
                    self.assertFalse(any(
                        name == driver or name.startswith(driver + ".")
                        for name in imports for driver in _IO_MODULES
                    ))

    def test_service_has_no_transport(self):
        tree = ast.parse((_SOURCE / "recorder.py").read_text())
        imports = {
            node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        }
        self.assertFalse(imports & {"webserver", "desktop", "runtime"})

    def test_transport_boundary(self):
        services = set(_SERVICE_MODULES) - {"recorder"}
        drivers = {path.stem for path in _SOURCE.glob("*_driver.py")}
        forbidden = services | drivers | {"storage", "llm", "oauth", "credentials"}

        for module in ("webserver", "desktop"):
            tree = ast.parse((_SOURCE / f"{module}.py").read_text())
            imports = {
                node.module for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.level
            }

            with self.subTest(module=module):
                self.assertFalse(imports & forbidden)

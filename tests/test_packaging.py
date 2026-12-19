import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from importlib.metadata import distributions
from pathlib import Path
from unittest.mock import patch

from tivu import cli as _LAUNCHER
from tivu.configuration import load_config

_ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_aur_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "tivu"
            checkout.mkdir()

            # Stub Git so the version test also runs from source archives.
            script = '''
source "$1"
git() {
  case "$1" in
    rev-list) printf '42' ;;
    rev-parse) printf 'abc1234' ;;
    *) return 1 ;;
  esac
}
pkgver
'''
            for version in ("0.5.0", "1.2.3"):
                with self.subTest(version=version):
                    (checkout / "pyproject.toml").write_text(
                        f'[project]\nversion = "{version}"\n'
                    )
                    result = subprocess.run(
                        ["bash", "-ec", script, "bash",
                         str(_ROOT / "packaging/aur/PKGBUILD")],
                        env={**os.environ, "srcdir": str(root)},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), f"{version}.r42.abc1234")

    def test_check_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tests = root / "tivu/tests"
            tests.mkdir(parents=True)
            (tests / "test_output.py").write_text(
                "import logging, os, unittest\n"
                "class OutputTests(unittest.TestCase):\n"
                "    def test_output(self):\n"
                "        logging.warning('expected test warning')\n"
                "        self.assertNotIn('FAIL_CHECK', os.environ)\n"
            )

            # Exercise check() without rebuilding the wheel or running Node tests.
            script = '''
source "$1"
python() {
  if [[ "$1 $2" == "-m installer" ]]; then
    return
  fi
  "$TEST_PYTHON" "$@"
}
node() { :; }
check
'''
            for fail in (False, True):
                with self.subTest(fail=fail):
                    env = {
                        **os.environ, "srcdir": str(root),
                        "TEST_PYTHON": sys.executable,
                    }
                    if fail:
                        env["FAIL_CHECK"] = "1"

                    result = subprocess.run(
                        ["bash", "-ec", script, "bash",
                         str(_ROOT / "packaging/aur/PKGBUILD")],
                        env=env, capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, int(fail), result.stderr)
                    output = result.stdout + result.stderr
                    if fail:
                        self.assertIn("expected test warning", output)
                        self.assertIn("FAIL:", output)
                    else:
                        self.assertNotIn("expected test warning", output)
                        self.assertIn("OK", output)

    def test_installed_package(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src"
            package = root / "pkg"
            checkout = source / "tivu"
            checkout.mkdir(parents=True)

            # Keep build artifacts and local state out of the packaging fixture.
            for name in ("src", "tests", "docs", "packaging"):
                shutil.copytree(
                    _ROOT / name, checkout / name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
                )

            for name in ("AGENTS.md", "LICENSE", "MANIFEST.in", "README.md", "pyproject.toml"):
                shutil.copyfile(_ROOT / name, checkout / name)

            (source / "tivu.service").symlink_to(checkout / "packaging/aur/tivu.service")

            for dist in (checkout / "dist", source / "tivu-dist"):
                dist.mkdir()
                (dist / "tivu-0.0.0-py3-none-any.whl").touch()

            # Inspect installed files, not just the packaging recipe.
            subprocess.run(
                ["bash", "-ec", 'source "$1"; build; package', "bash",
                 str(_ROOT / "packaging/aur/PKGBUILD")],
                env={
                    **os.environ, "srcdir": str(source), "pkgdir": str(package),
                    "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
                },
                check=True, capture_output=True,
            )
            unit, = package.rglob("*.service")
            self.assertEqual(unit, package / "usr/lib/systemd/user/tivu.service")
            self.assertIn("ExecStart=/usr/bin/tivu", unit.read_text().splitlines())
            self.assertFalse((package / "usr/share/applications").exists())
            self.assertFalse((package / "usr/share/icons").exists())

            # Run outside the checkout so missing wheel resources cannot be masked.
            app = next(path for path in package.rglob("tivu") if (path / "__init__.py").is_file())
            command = next(package.rglob("bin/tivu"))
            env = {**os.environ, "PYTHONPATH": str(app.parent)}
            distribution, = distributions(path=[str(app.parent)])
            self.assertEqual(distribution.metadata.get_all("Provides-Extra"), ["test"])
            release = tomllib.loads((checkout / "pyproject.toml").read_text())["project"]["version"]
            self.assertEqual(distribution.version, release)

            for argument, expected in (("--version", f"Tivu {release}"), ("--help", "--version")):
                result = subprocess.run(
                    [sys.executable, str(command), argument],
                    cwd=root, env=env, check=True, capture_output=True, text=True,
                )
                self.assertIn(expected, result.stdout)

            result = subprocess.run(
                [sys.executable, "-m", "tivu", "--version"],
                cwd=root, env=env, check=True, capture_output=True, text=True,
            )
            self.assertEqual(f"Tivu {release}\n", result.stdout)

            # Check every shipped module and dashboard asset.
            source_app = checkout / "src/tivu"
            self.assertEqual(
                {path.name for path in app.glob("*.py")}, {path.name for path in source_app.glob("*.py")},
            )
            self.assertEqual(
                {path.relative_to(app) for path in (app / "web").rglob("*") if path.is_file()},
                {path.relative_to(source_app) for path in (source_app / "web").rglob("*") if path.is_file()},
            )
            self.assertTrue((app / "config.toml").is_file())

            archive, = (source / "tivu-dist").glob("tivu-*.tar.gz")

            with tarfile.open(archive) as stream:
                names = stream.getnames()
                paths = {Path(name).relative_to(names[0]) for name in names}

            for name in ("AGENTS.md", "README.md", "tests/guide_data.py", "packaging/aur/tivu.service"):
                self.assertIn(Path(name), paths)

    def test_version_without_config(self):
        output = io.StringIO()

        with (
            patch.object(sys, "argv", ["tivu", "--version"]),
            patch("sys.stdout", output),
            patch("tivu.release.project_file", return_value=None),
            patch("tivu.release.version", return_value="0.1.0") as version,
            patch.object(_LAUNCHER, "_config") as config,
            self.assertRaises(SystemExit) as exit,
        ):
            _LAUNCHER.main()

        self.assertEqual(exit.exception.code, 0)
        self.assertEqual(output.getvalue(), "Tivu 0.1.0\n")
        version.assert_called_once_with("tivu")
        config.assert_not_called()

    def test_checkout_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src"
            shutil.copytree(Path(_LAUNCHER.__file__).parent, source / "tivu")
            (root / "pyproject.toml").write_text('[project]\nname = "tivu"\nversion = "1.2.3"\n')
            result = subprocess.run(
                [sys.executable, "-m", "tivu", "--version"],
                cwd=root, env={**os.environ, "PYTHONPATH": str(source)},
                check=True, capture_output=True, text=True,
            )

        self.assertEqual(result.stdout, "Tivu 1.2.3\n")

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._home = Path(self._temp.name)
        self._env = {
            "XDG_CONFIG_HOME": str(self._home / "config"),
            "XDG_DATA_HOME": str(self._home / 'data "TV" 📺'),
        }
        self._patch = patch.dict(os.environ, self._env)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def test_xdg_config(self):
        path = _LAUNCHER._config()
        config = load_config(path)
        data = Path(self._env["XDG_DATA_HOME"]) / "tivu"
        self.assertEqual(path, self._home / "config/tivu/config.toml")
        self.assertEqual(config["storage"]["data_directory"], str(data))
        self.assertEqual(config["storage"]["database"], str(data / "db/recorder.sqlite"))
        self.assertEqual(config["storage"]["recordings_directory"], str(data / "recordings"))
        self.assertNotIn("cache_directory", config["storage"])

    def test_shared_xdg_parent(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": self._env["XDG_CONFIG_HOME"]}):
            path = _LAUNCHER._config()

        self.assertEqual(load_config(path)["storage"]["data_directory"], str(path.parent / "data"))

    def test_existing_config_is_kept(self):
        path = _LAUNCHER._config()
        path.write_text("# User configuration\n")
        self.assertEqual(_LAUNCHER._config(), path)
        self.assertEqual(path.read_text(), "# User configuration\n")

    def test_xdg_fallback(self):
        with (
            patch.object(Path, "home", return_value=self._home),
            patch.dict(os.environ, {
                "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "relative",
            }),
        ):
            path = _LAUNCHER._config()

        config = load_config(path)
        self.assertEqual(path, self._home / ".config/tivu/config.toml")
        self.assertEqual(
            config["storage"]["database"],
            str(self._home / ".local/share/tivu/db/recorder.sqlite"),
        )

    def test_launcher_arguments(self):
        for arguments in (
            [],
            ["--chatgpt-login"], ["--chatgpt-status"],
            ["--chatgpt-logout"],
            ["--config", "/custom/config.toml"], ["--config=/custom/config.toml"],
        ):
            with self.subTest(arguments=arguments):
                with (
                    patch.object(sys, "argv", ["tivu", *arguments]),
                    patch.object(_LAUNCHER, "project_file", return_value=None),
                    patch("tivu.runtime.main") as run,
                ):
                    _LAUNCHER.main()

                run.assert_called_once()
                args, _ = run.call_args.args
                custom = any(value.startswith("--config") for value in arguments)
                expected = Path("/custom/config.toml") if custom else self._home / "config/tivu/config.toml"
                self.assertEqual(args.config, expected)

                for action in ("login", "status", "logout"):
                    self.assertEqual(getattr(args, f"chatgpt_{action}"), f"--chatgpt-{action}" in arguments)

    def test_source_bootstrap(self):
        local = self._home / ".tivu/config.toml"

        with (
            patch.object(sys, "argv", ["python -m tivu"]),
            # Simulate a checkout even when check() imports the installed wheel.
            patch.object(_LAUNCHER, "project_file", return_value=_ROOT / "pyproject.toml"),
            patch.object(Path, "cwd", return_value=self._home),
            patch("tivu.runtime.main", side_effect=lambda args, error: load_config(args.config)),
        ):
            _LAUNCHER.main()

        self.assertEqual(local.read_text(), (_ROOT / "src/tivu/config.toml").read_text())
        self.assertFalse((self._home / "config/tivu/config.toml").exists())

    def test_source_explicit_config(self):
        custom = self._home / "custom/config.toml"

        with (
            patch.object(sys, "argv", ["python -m tivu", "--config", str(custom)]),
            patch("tivu.runtime.main") as run,
        ):
            _LAUNCHER.main()

        run.assert_called_once()
        self.assertEqual(run.call_args.args[0].config, custom)

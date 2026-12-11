import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from configuration import load_config

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "tivu_launcher", _ROOT / "tivu.py",
)
_LAUNCHER = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_LAUNCHER)


class PackagingTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._home = Path(self._temp.name)
        self._env = {
            "XDG_CONFIG_HOME": str(self._home / "config"),
            "XDG_DATA_HOME": str(self._home / 'data "TV" 📺'),
            "XDG_CACHE_HOME": str(self._home / "cache"),
        }
        self._patch = patch.dict(os.environ, self._env)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self._template = patch.object(_LAUNCHER, "_TEMPLATE", _ROOT / "config.toml")
        self._template.start()
        self.addCleanup(self._template.stop)

    def test_xdg_config(self):
        path = _LAUNCHER._config()
        config = load_config(path)
        data = Path(self._env["XDG_DATA_HOME"]) / "tivu"
        self.assertEqual(path, self._home / "config/tivu/config.toml")
        self.assertEqual(config["storage"]["database"], str(data / "recorder.sqlite"))
        self.assertEqual(config["storage"]["recordings_directory"], str(data / "recordings"))
        self.assertEqual(
            config["storage"]["cache_directory"],
            str(Path(self._env["XDG_CACHE_HOME"]) / "tivu"),
        )

    def test_existing_config_is_kept(self):
        path = _LAUNCHER._config()
        path.write_text("# User configuration\n")
        self.assertEqual(_LAUNCHER._config(), path)
        self.assertEqual(path.read_text(), "# User configuration\n")

    def test_xdg_fallback(self):
        with (
            patch.object(Path, "home", return_value=self._home),
            patch.dict(os.environ, {
                "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "relative", "XDG_CACHE_HOME": "",
            }),
        ):
            path = _LAUNCHER._config()

        config = load_config(path)
        self.assertEqual(path, self._home / ".config/tivu/config.toml")
        self.assertEqual(
            config["storage"]["database"],
            str(self._home / ".local/share/tivu/recorder.sqlite"),
        )
        self.assertEqual(
            config["storage"]["cache_directory"], str(self._home / ".cache/tivu"),
        )

    def test_launcher_arguments(self):
        for arguments in (
            [], ["--help"], ["--tray"], ["--recommend"],
            ["--chatgpt-login"], ["--chatgpt-login", "new"], ["--chatgpt-status"],
            ["--chatgpt-logout"],
            ["--tray", "--config", "/custom/config.toml"],
            ["--config", "/custom/config.toml"], ["--tray", "--config=/custom/config.toml"],
        ):
            with self.subTest(arguments=arguments):
                with (
                    patch.object(sys, "argv", ["tivu", *arguments]),
                    patch.object(sys, "path", sys.path.copy()),
                    patch.object(_LAUNCHER.runpy, "run_path") as run,
                ):
                    _LAUNCHER.main()
                    expected = arguments.copy()

                    if "--help" not in arguments and not any(
                        value.startswith("--config") for value in arguments
                    ):
                        expected.extend((
                            "--config", str(self._home / "config/tivu/config.toml"),
                        ))
                    self.assertEqual(sys.argv[1:], expected)
                    run.assert_called_once_with(
                        "/usr/lib/tivu/recorder.py", run_name="__main__",
                    )

import tempfile
import unittest
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

from tivu.configuration import load_config

_ROOT = files("tivu")


class LocalConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._directory = Path(temp.name)
        self._path = self._directory / ".tivu/config.toml"
        self._cwd = patch.object(Path, "cwd", return_value=self._directory)
        self._cwd.start()
        self.addCleanup(self._cwd.stop)

    def test_create_local_config(self):
        config = load_config()

        self.assertEqual(self._path.read_text(), (_ROOT / "config.toml").read_text())

        for key, relative in (
            ("database", "data/recorder.sqlite"),
            ("recordings_directory", "recordings"),
            ("cache_directory", "data/cache"),
        ):
            self.assertEqual(config["storage"][key], str(self._path.parent / relative))

    def test_preserve_local_config(self):
        text = (_ROOT / "config.toml").read_text().replace(
            'recordings_directory = "recordings"', 'recordings_directory = "saved"',
        )
        self._path.parent.mkdir()
        self._path.write_text(text)
        config = load_config()

        self.assertEqual(self._path.read_text(), text)
        self.assertEqual(config["storage"]["recordings_directory"], str(self._path.parent / "saved"))

    def test_explicit_config(self):
        custom = self._directory / "custom.toml"
        custom.write_text((_ROOT / "config.toml").read_text())
        load_config(custom)

        self.assertFalse(self._path.exists())

    def test_preserve_source_text(self):
        text = "# Original configuration\r\n" + (_ROOT / "config.toml").read_text()
        self._path.parent.mkdir()
        self._path.write_bytes(text.encode())

        self.assertEqual(load_config()["_source_text"], text)


class SourceConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "config.toml"
        self._base = (_ROOT / "config.toml").read_text()

    def _load(self, value):
        self._path.write_text(self._base.replace("refresh_minutes = 720", value))
        return load_config(self._path)["sources"]

    def test_default_interval(self):
        self.assertEqual(self._load("")["refresh_minutes"], 720)

    def test_default_disabled_channels(self):
        text = "\n".join(
            line for line in self._base.splitlines()
            if not line.startswith("disable_channels =")
        )
        self._path.write_text(text)
        self.assertEqual(load_config(self._path)["sources"]["disable_channels"], [])

    def test_shared_interval(self):
        sources = self._load("refresh_minutes = 60")
        self.assertEqual(sources["refresh_minutes"], 60)
        self.assertNotIn("channels_refresh_minutes", sources)
        self.assertNotIn("epg_refresh_minutes", sources)

    def test_invalid_interval(self):
        for value in ("0", "-1", "inf", "nan", "true", '"720"'):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "sources.refresh_minutes"),
            ):
                self._load(f"refresh_minutes = {value}")


class RecordingConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "config.toml"
        self._base = (_ROOT / "config.toml").read_text()

    def test_invalid_limits(self):
        invalid = {
            "max_parallel": ("0", "-1", "true", "1.5", "inf", "nan", '"4"'),
            "reconnect_attempts": ("-1", "true", "1.5", "inf", "nan", '"3"'),
            "start_padding_seconds": ("-1", "true", "inf", "nan", '"0"'),
            "end_padding_seconds": ("-1", "true", "inf", "nan", '"0"'),
        }

        for key, values in invalid.items():
            for value in values:
                text = "\n".join(
                    f"{key} = {value}" if line.startswith(f"{key} = ") else line
                    for line in self._base.splitlines()
                )
                self._path.write_text(text)

                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    load_config(self._path)

    def test_zero_and_fractional(self):
        self._path.write_text(
            self._base.replace("reconnect_attempts = 3", "reconnect_attempts = 0")
            .replace("start_padding_seconds = 300", "start_padding_seconds = 0.5")
        )
        recording = load_config(self._path)["recording"]
        self.assertEqual(recording["reconnect_attempts"], 0)
        self.assertEqual(recording["start_padding_seconds"], 0.5)


class LlmConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "config.toml"
        self._base = (_ROOT / "config.toml").read_text().split("\n[llm", 1)[0]

    def _load(self, section=""):
        self._path.write_text(self._base + section)
        return load_config(self._path)["llm"]

    def test_default_settings(self):
        llm = self._load()
        self.assertNotIn("enabled", llm)
        self.assertEqual(llm["model"], "gpt-6.2-sol")
        self.assertEqual(llm["reasoning_effort"], "low")
        self.assertNotIn("interests", llm)
        self.assertEqual(llm["max_results"], 10)
        self.assertEqual(llm["max_programmes"], 100)
        self.assertNotIn("api_key_env", llm)
        self.assertNotIn("base_url", llm)
        self.assertEqual(llm["timeout_seconds"], 30)

    def test_template_loads(self):
        actual = load_config(_ROOT / "config.toml")["llm"]
        self.assertNotIn("enabled", actual)
        self.assertNotIn("interests", actual)
        self.assertTrue(self._load().keys() <= actual.keys())

    def test_custom_connection(self):
        llm = self._load(
            '\n[llm-openai]\n'
            'model = "local-model"\nreasoning_effort = "medium"\n'
            'timeout_seconds = 12.5\n'
            'max_results = 3\nmax_programmes = 50\n',
        )
        self.assertNotIn("enabled", llm)
        self.assertEqual(llm["model"], "local-model")
        self.assertEqual(llm["reasoning_effort"], "medium")
        self.assertEqual(llm["timeout_seconds"], 12.5)
        self.assertEqual(llm["max_results"], 3)
        self.assertEqual(llm["max_programmes"], 50)
        self.assertNotIn("api_key", llm)

    def test_old_section(self):
        with self.assertRaisesRegex(ValueError, "Unknown configuration sections: llm"):
            self._load('\n[llm]\nmodel = "legacy-model"\n')

    def test_unknown_section(self):
        with self.assertRaisesRegex(ValueError, "Unknown configuration sections: typo"):
            self._load('\n[typo]\nmodel = "test-model"\n')

    def test_unknown_setting(self):
        for value in ("true", "false"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "Unknown llm-openai settings: enabled"),
            ):
                self._load(f"\n[llm-openai]\nenabled = {value}\n")

    def test_invalid_settings(self):
        invalid = {
            "model": ('""', '" "', "42"),
            "reasoning_effort": ('""', '" "', "42"),
            "max_results": ("0", "-1", "true", "1.5", '"3"'),
            "max_programmes": ("0", "-1", "true", "1.5", '"100"'),
            "timeout_seconds": ("0", "-1", "inf", "nan", "true", '"30"'),
        }

        for key, values in invalid.items():
            for value in values:
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaisesRegex(ValueError, f"llm-openai.{key}"),
                ):
                    self._load(f"\n[llm-openai]\n{key} = {value}\n")

    def test_invalid_table(self):
        self._path.write_text('llm-openai = "invalid"\n' + self._base)

        with self.assertRaisesRegex(ValueError, "llm-openai must be a table"):
            load_config(self._path)

import tempfile
import unittest
from importlib.resources import files
from pathlib import Path

from tivu.configuration import load_config

_ROOT = files("tivu")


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
            .replace("start_padding_seconds = 0", "start_padding_seconds = 0.5")
        )
        recording = load_config(self._path)["recording"]
        self.assertEqual(recording["reconnect_attempts"], 0)
        self.assertEqual(recording["start_padding_seconds"], 0.5)


class LlmConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "config.toml"
        self._base = (_ROOT / "config.toml").read_text().split("\n[llm]")[0]

    def _load(self, section=""):
        self._path.write_text(self._base + section)
        return load_config(self._path)["llm"]

    def test_legacy_config(self):
        llm = self._load()
        self.assertIs(llm["enabled"], False)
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
        self.assertIs(actual["enabled"], False)
        self.assertNotIn("interests", actual)
        self.assertTrue(self._load().keys() <= actual.keys())

    def test_custom_connection(self):
        llm = self._load(
            '\n[llm]\nenabled = true\n'
            'model = "local-model"\nreasoning_effort = "medium"\n'
            'timeout_seconds = 12.5\n'
            'max_results = 3\nmax_programmes = 50\n',
        )
        self.assertIs(llm["enabled"], True)
        self.assertEqual(llm["model"], "local-model")
        self.assertEqual(llm["reasoning_effort"], "medium")
        self.assertEqual(llm["timeout_seconds"], 12.5)
        self.assertEqual(llm["max_results"], 3)
        self.assertEqual(llm["max_programmes"], 50)
        self.assertNotIn("api_key", llm)

    def test_invalid_settings(self):
        invalid = {
            "enabled": ('"true"', "1"),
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
                    self.assertRaisesRegex(ValueError, f"llm.{key}"),
                ):
                    self._load(f"\n[llm]\n{key} = {value}\n")

    def test_invalid_table(self):
        self._path.write_text('llm = "invalid"\n' + self._base)

        with self.assertRaisesRegex(ValueError, "llm must be a table"):
            load_config(self._path)

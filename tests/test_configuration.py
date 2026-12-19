import tempfile
import tomllib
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

        text = self._path.read_text()
        self.assertEqual(text, (_ROOT / "config.toml").read_text())
        self.assertEqual(
            tomllib.loads(text)["storage"], {"data_directory": "data", "max_recordings_gb": 100},
        )

        for key, relative in (
            ("data_directory", "data"),
            ("database", "data/db/recorder.sqlite"),
            ("recordings_directory", "data/recordings"),
        ):
            self.assertEqual(config["storage"][key], str(self._path.parent / relative))

    def test_preserve_local_config(self):
        text = "# Original configuration\r\n" + (_ROOT / "config.toml").read_text().replace(
            'data_directory = "data"', 'data_directory = "saved"',
        )
        self._path.parent.mkdir()
        self._path.write_bytes(text.encode())
        config = load_config()

        self.assertEqual(self._path.read_bytes(), text.encode())
        self.assertEqual(config["_source_text"], text)
        self.assertEqual(config["storage"]["database"], str(self._path.parent / "saved/db/recorder.sqlite"))
        self.assertEqual(config["storage"]["recordings_directory"], str(self._path.parent / "saved/recordings"))

    def test_explicit_config(self):
        custom = self._directory / "custom.toml"
        custom.write_text((_ROOT / "config.toml").read_text())
        load_config(custom)

        self.assertFalse(self._path.exists())

    def test_missing_explicit_config(self):
        custom = self._directory / "custom/config.toml"

        with self.assertRaises(FileNotFoundError):
            load_config(custom)

        self.assertFalse(custom.parent.exists())
        self.assertFalse(self._path.exists())


class ConfigValueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self._path = Path(temp.name) / "config.toml"
        self._base = (_ROOT / "config.toml").read_text()

    def _load(self, value):
        setting = next(
            line for line in self._base.splitlines() if line.startswith("refresh_minutes =")
        )
        self._path.write_text(self._base.replace(setting, value))
        return load_config(self._path)["sources"]

    def _server(self, setting):
        _, _, rest = self._base.partition("\n\n")
        self._path.write_text(f"[server]\n{setting}\nport = 17863\n\n{rest}")
        return load_config(self._path)["server"]

    def test_bad_data_directory(self):
        for setting in ('data_directory = ""', 'data_directory = "."', 'data_directory = 42'):
            with self.subTest(setting=setting):
                self._path.write_text(self._base.replace('data_directory = "data"', setting))

                with self.assertRaisesRegex(ValueError, "storage.data_directory"):
                    load_config(self._path)

    def test_server_hosts(self):
        for setting, hosts in (
            ('hosts = ["127.0.0.1", "192.168.1.20"]', ["127.0.0.1", "192.168.1.20"]),
            ('hosts = ["192.168.1.20"]', ["192.168.1.20"]),
            ('hosts = ["0.0.0.0", "::"]', ["0.0.0.0", "::"]),
            ("", ["127.0.0.1"]),
        ):
            with self.subTest(setting=setting):
                self.assertEqual(self._server(setting)["hosts"], hosts)

    def test_bad_server_hosts(self):
        for setting in (
            'hosts = []', 'hosts = "127.0.0.1"', 'hosts = [1]', 'hosts = ["tivu.example"]',
            'hosts = ["0.0.0.0", "127.0.0.1"]', 'hosts = ["::", "::1"]',
            'hosts = ["ff02::1"]',
            'hosts = ["localhost", "127.0.0.1"]', 'hosts = ["::1", "0:0:0:0:0:0:0:1"]',
        ):
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, "server.hosts"):
                self._server(setting)

    def test_template_hosts(self):
        self._path.write_text(self._base)
        self.assertEqual(load_config(self._path)["server"]["hosts"], ["0.0.0.0"])

    def test_removed_settings(self):
        for section, setting in (
            ("server", 'host = "::1"'),
            ("recording", 'container = "mkv"'),
            ("storage", 'database = "old.sqlite"'),
            ("storage", 'recordings_directory = "old"'),
            ("storage", 'cache_directory = "old"'),
        ):
            with self.subTest(section=section):
                header = f"[{section}]"
                text = self._base.replace(header, f"{header}\n{setting}")
                self._path.write_text(text)
                with self.assertRaisesRegex(ValueError, f"Unknown {section} settings"):
                    load_config(self._path)

    def test_reject_playback(self):
        self._path.write_text(self._base + '\n[playback]\ncommand = ["mpv"]\n')

        with self.assertRaisesRegex(ValueError, "Unknown configuration sections: playback"):
            load_config(self._path)

    def test_default_interval(self):
        self.assertEqual(self._load("")["refresh_minutes"], 720)

    def test_default_disabled(self):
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

    def test_invalid_values(self):
        invalid = {
            "channels_url": ('"file:///playlist"', "42", '"http://["', '"https://"'),
            "epg_url": ('"relative.xml"', "false", '"https://host:bad/guide"'),
            "disable_channels": ('"Sky"', "[42]", "[true]"),
            "port": ('"17863"', "-1", "0", "65536", "true", "1.5"),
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

    def test_template_encoding(self):
        self._path.write_text(self._base)
        config = load_config(self._path)

        self.assertTrue(config["encoding"]["enabled"])
        self.assertIn("libx264", config["encoding"]["command"])
        self.assertEqual(set(config["encoding"]), {"enabled", "command"})


    def test_zero_and_fractional(self):
        start_padding = next(
            line for line in self._base.splitlines() if line.startswith("start_padding_seconds =")
        )
        self._path.write_text(
            self._base.replace("reconnect_attempts = 3", "reconnect_attempts = 0")
            .replace(start_padding, "start_padding_seconds = 0.5")
        )
        recording = load_config(self._path)["recording"]
        self.assertEqual(recording["reconnect_attempts"], 0)
        self.assertEqual(recording["start_padding_seconds"], 0.5)


class EncodingConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self._path = Path(temporary.name) / "config.toml"
        text = (_ROOT / "config.toml").read_text()
        before, after = text.split("\n[encoding]\n", 1)
        self._base = before + "\n[" + after.split("\n[", 1)[1]

    def _load(self, section=""):
        self._path.write_text(self._base + section)
        return load_config(self._path)["encoding"]

    def test_missing_command_disables(self):
        for section in ("", "[encoding]\nenabled = true\n"):
            with self.subTest(section=section):
                self.assertEqual(self._load(section), {"enabled": False})

    def test_configured_command(self):
        self.assertEqual(self._load(
            '[encoding]\nenabled = true\ncommand = ["custom", "{input}", "{output}"]\n',
        ), {"enabled": True, "command": ["custom", "{input}", "{output}"]})

    def test_invalid_settings(self):
        for setting in (
            'enabled = "true"', 'command = "ffmpeg -i {input} {output}"',
            "command = []", 'command = [""]', 'command = ["ffmpeg", 1]',
            'command = ["ffmpeg", "{input}"]', 'command = ["ffmpeg", "{output}"]',
            'command = ["{input}", "{output}"]',
            'command = ["ffmpeg", "{input}", "{output}", "\\u0000"]',
        ):
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, "encoding"):
                self._load("[encoding]\n" + setting)

    def test_reject_legacy_settings(self):
        for setting in ('encoder = "libx264"', "quality = 26"):
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, "Unknown encoding"):
                self._load("[encoding]\n" + setting)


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
        self.assertEqual(self._load(), {
            "endpoints": [], "max_results": 10, "max_programmes": 100, "timeout_seconds": 30,
        })

    def test_custom_connection(self):
        llm = self._load(
            '\n[llm]\n'
            'timeout_seconds = 12.5\n'
            'max_results = 3\nmax_programmes = 50\n'
            '[[llm.endpoints]]\ndriver = "openai"\n'
            'model = "test-model"\nreasoning_effort = "medium"\n',
        )
        self.assertEqual(llm["endpoints"][0]["model"], "test-model")
        self.assertEqual(llm["endpoints"][0]["reasoning_effort"], "medium")
        self.assertEqual(llm["timeout_seconds"], 12.5)
        self.assertEqual(llm["max_results"], 3)
        self.assertEqual(llm["max_programmes"], 50)

    def test_common_rejects_model(self):
        with self.assertRaisesRegex(ValueError, "Unknown llm settings: model"):
            self._load('\n[llm]\nmodel = "test-model"\n')

    def test_ordered_endpoints(self):
        settings = self._load(
            '\n[llm]\nmax_results = 3\n'
            '[[llm.endpoints]]\ndriver = "openai-compatible"\n'
            'base_url = "http://192.168.1.157:1234/v1"\nmodel = "local-model"\n'
            'timeout_seconds = 120\nmax_input_tokens = 20000\n'
            '[[llm.endpoints]]\ndriver = "openai-compatible"\n'
            'base_url = "https://example.com/v1"\nmodel = "remote-model"\n'
            'api_key_env = "TEST_LLM_KEY"\n',
        )
        self.assertEqual(settings["max_results"], 3)
        self.assertEqual(
            [row["driver"] for row in settings["endpoints"]],
            ["openai-compatible", "openai-compatible"],
        )
        self.assertNotIn("api_key_env", settings["endpoints"][0])
        self.assertEqual(settings["endpoints"][0]["max_input_tokens"], 20000)
        self.assertEqual(settings["endpoints"][1]["api_key_env"], "TEST_LLM_KEY")
        self.assertNotIn("max_input_tokens", settings["endpoints"][1])
        self.assertNotIn("model", settings)

    def test_empty_endpoints(self):
        self.assertEqual(self._load("\n[llm]\n")["endpoints"], [])

    def test_reject_unknown_keys(self):
        base = self._base + "\n[llm]\n"

        for section in ("server", "storage", "sources", "recording", "encoding", "time", "llm"):
            self._path.write_text(base.replace(
                f"[{section}]\n", f"[{section}]\ntypo = 1\n", 1,
            ))

            with self.subTest(section=section), self.assertRaisesRegex(
                ValueError, f"Unknown {section} settings: typo",
            ):
                load_config(self._path)

    def test_invalid_endpoints(self):
        base = '\n[llm]\n[[llm.endpoints]]\ndriver = "openai-compatible"\nmodel = "test"\n'
        invalid = [
            'base_url = "file:///tmp/model"',
            'base_url = "http://user:secret@example.com/v1"',
            'base_url = "http://example.com/v1?key=secret"',
            'base_url = "http://example.com:bad/v1"',
            'base_url = "http://example.com:0/v1"',
            'base_url = "http://example.com/v1#fragment"',
            'base_url = "http://example.com/v1"\nauth = "api-key"',
            'base_url = "http://example.com/v1"\nauth = "none"\napi_key_env = "KEY"',
            'base_url = "http://example.com/v1"\ntimeout_seconds = nan',
            'base_url = "http://example.com/v1"\nmax_input_tokens = 0',
            'base_url = "http://example.com/v1"\nmax_input_tokens = -1',
            'base_url = "http://example.com/v1"\nmax_input_tokens = true',
            'base_url = "http://example.com/v1"\nmax_input_tokens = 1.5',
            'base_url = "http://example.com/v1"\nmax_input_tokens = "20000"',
            'base_url = "http://example.com/v1"\napi_key_env = ""',
            'base_url = "http://example.com/v1"\nreasoning_effort = ""',
            'base_url = "http://example.com/v1"\napi = "unknown"',
            'base_url = "http://example.com/v1"\napi = []',
            'base_url = "http://example.com/v1"\nauth = []',
            'base_url = "http://example.com/v1"\napi_key = "secret"',
            "",
        ]

        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self._load(base + value + "\n")

        for section in (
            '\n[llm]\nendpoints = "invalid"\n',
            '\n[llm]\nendpoints = ["invalid"]\n',
            base.replace('driver = "openai-compatible"\n', "") + 'base_url = "http://localhost/v1"\n',
            base.replace('model = "test"\n', "") + 'base_url = "http://localhost/v1"\n',
        ):
            with self.subTest(section=section), self.assertRaises(ValueError):
                self._load(section)

    def test_driver_settings(self):
        base = '\n[llm]\n[[llm.endpoints]]\nmodel = "test"\n'

        for driver in ('""', '"unknown"', '"chatgpt"', '[]', '{}', 'true', '42'):
            with self.subTest(driver=driver), self.assertRaisesRegex(ValueError, "driver"):
                self._load(base + f'driver = {driver}\nbase_url = "http://localhost/v1"\n')

        for extra in ('base_url = "https://example.com"', 'api_key_env = "KEY"'):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "ChatGPT"):
                self._load(base + f'driver = "openai"\n{extra}\n')

        for extra in ('name = "local"', 'api = "responses"', 'auth = "none"'):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "Unknown"):
                self._load(
                    base + f'driver = "openai-compatible"\nbase_url = "http://localhost/v1"\n{extra}\n',
                )

    def test_unknown_section(self):
        with self.assertRaisesRegex(ValueError, "Unknown configuration sections: typo"):
            self._load('\n[typo]\nmodel = "test-model"\n')

    def test_invalid_settings(self):
        invalid = {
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

    def test_endpoint_text_settings(self):
        base = '\n[llm]\n[[llm.endpoints]]\ndriver = "openai"\n'

        for key in ("model", "reasoning_effort"):
            for value in ('""', '" "', "42"):
                settings = f'{key} = {value}\n'

                if key != "model":
                    settings = 'model = "test-model"\n' + settings

                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    self._load(base + settings)

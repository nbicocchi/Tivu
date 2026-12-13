"""Start the installed app with per-user storage."""

import argparse
import json
import os
import re
import sys
from importlib.metadata import version
from pathlib import Path

_TEMPLATE = Path(__file__).with_name("config.toml")


def _version():
    return version("tivu")


def _source_checkout():
    source = Path(__file__).resolve().parent.parent
    return source.name == "src" and (source.parent / "pyproject.toml").is_file()


def _xdg(name, default):
    value = Path(os.environ.get(name) or default).expanduser()
    return value if value.is_absolute() else Path(default).expanduser()


def _config():
    home = Path.home()
    config = _xdg("XDG_CONFIG_HOME", home / ".config") / "tivu/config.toml"

    if config.exists():
        return config

    data = _xdg("XDG_DATA_HOME", home / ".local/share") / "tivu"
    cache = _xdg("XDG_CACHE_HOME", home / ".cache") / "tivu"
    paths = {
        "database": data / "recorder.sqlite",
        "recordings_directory": data / "recordings",
        "cache_directory": cache,
    }

    # Adapt the shipped defaults without changing existing user settings.
    text = re.sub(
        r"^(database|recordings_directory|cache_directory) = .*$",
        lambda match: f"{match[1]} = {json.dumps(str(paths[match[1]]), ensure_ascii=False)}",
        _TEMPLATE.read_text(), flags=re.MULTILINE,
    )
    config.parent.mkdir(parents=True, exist_ok=True)

    try:
        with config.open("x") as stream:
            stream.write(text)
    except FileExistsError:
        pass

    return config


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--version", action="version", version=f"Tivu {_version()}")
    parser.add_argument("--config")
    args, _ = parser.parse_known_args()

    # Checkouts use local defaults; installed launches keep per-user paths.
    if (
        args.config is None and not _source_checkout()
        and "--help" not in sys.argv and "-h" not in sys.argv
    ):
        sys.argv.extend(("--config", str(_config())))

    # Keep version queries independent of recording and desktop dependencies.
    from .runtime import main as record

    record()


if __name__ == "__main__":
    main()

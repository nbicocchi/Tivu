"""Start the installed app with per-user storage."""

import argparse
import json
import os
import re
from pathlib import Path

from .release import project_file, release_version

_TEMPLATE = Path(__file__).with_name("config.toml")


def _xdg(name, default):
    value = Path(os.environ.get(name) or default).expanduser()
    return value if value.is_absolute() else Path(default).expanduser()


def _config():
    home = Path.home()
    config = _xdg("XDG_CONFIG_HOME", home / ".config") / "tivu/config.toml"

    if config.exists():
        return config

    data = _xdg("XDG_DATA_HOME", home / ".local/share") / "tivu"

    if config.resolve().is_relative_to(data.resolve()):
        data = config.parent / "data"

    # Adapt the shipped defaults without changing existing user settings.
    text = re.sub(
        r"^data_directory = .*$",
        lambda _: f"data_directory = {json.dumps(str(data), ensure_ascii=False)}",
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
    parser = argparse.ArgumentParser(description="TV recording daemon and local dashboard")
    parser.add_argument(
        "--version", action="version", version=f"Tivu {release_version()}",
        help="show the Tivu version and exit",
    )
    parser.add_argument("--config", type=Path, help="use a custom configuration file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--chatgpt-login", action="store_true", help="sign in with ChatGPT through the browser")
    mode.add_argument("--chatgpt-logout", action="store_true", help="sign out of the active ChatGPT account")
    mode.add_argument("--chatgpt-status", action="store_true", help="list saved ChatGPT accounts")
    args = parser.parse_args()

    # Checkouts use local defaults; installed launches keep per-user paths.
    if args.config is None and project_file() is None:
        args.config = _config()

    # Help and version exit before loading runtime dependencies.
    from .runtime import main as record

    record(args, parser.error)


if __name__ == "__main__":
    main()

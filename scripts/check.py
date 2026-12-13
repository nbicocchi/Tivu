"""Check this checkout, never a separately installed Tivu."""

import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def main():
    env = {**os.environ, "PYTHONPATH": str(_ROOT / "src")}
    commands = [
        [sys.executable, "-m", "unittest", "discover", "--buffer", "-s", "tests"],
        ["node", "--test", *sorted(str(path) for path in (_ROOT / "tests").glob("*.mjs"))],
        [sys.executable, "-m", "ruff", "check", "."],
    ]

    for command in commands:
        subprocess.run(command, cwd=_ROOT, env=env, check=True)


if __name__ == "__main__":
    main()

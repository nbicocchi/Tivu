"""Version shared by the CLI, daemon and API."""

import tomllib
from importlib.metadata import version
from pathlib import Path


def project_file():
    source = Path(__file__).resolve().parents[1]
    project = source.parent / "pyproject.toml"
    return project if source.name == "src" and project.is_file() else None


def release_version():
    project = project_file()

    # A checkout can coexist with metadata from an older installed build.
    if project is not None:
        with project.open("rb") as stream:
            return tomllib.load(stream)["project"]["version"]

    return version("tivu")

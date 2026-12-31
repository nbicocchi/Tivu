"""Command-line entry point."""

import argparse

from .release import release_version


def main():
    parser = argparse.ArgumentParser(description="Personal TV streaming library and recorder")
    parser.add_argument(
        "--version", action="version", version=f"Tivu {release_version()}",
        help="show the Tivu version and exit",
    )
    parser.parse_args()

    from .runtime import main as run

    run(parser.error)


if __name__ == "__main__":
    main()

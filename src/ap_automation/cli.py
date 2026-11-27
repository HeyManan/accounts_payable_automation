"""Command-line entry point (`ap-run`). Thin layer over the core package.

Task 1 placeholder: loads and validates configuration, then prints "config OK".
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from ap_automation.config import ConfigError, load_config

# Bootstrap locations: the only paths not read from settings.yaml, because they locate it.
# Relative to the current directory; override with --settings / --rules.
DEFAULT_SETTINGS = "config/settings.yaml"
DEFAULT_RULES = "config/rules.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ap-run", description="Hillpointe AP automation")
    parser.add_argument("--settings", default=DEFAULT_SETTINGS, help="path to settings.yaml")
    parser.add_argument("--rules", default=DEFAULT_RULES, help="path to rules.yaml")
    parser.add_argument(
        "--inbox",
        action="append",
        metavar="FOLDER",
        help="invoice folder to process instead of the configured batches (repeatable)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        load_config(args.settings, args.rules, inbox_override=args.inbox)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    print("config OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

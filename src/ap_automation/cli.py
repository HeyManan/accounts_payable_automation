"""Command-line entry points. Thin layer over the core package.

ap-run      Task 1 placeholder: loads and validates configuration, then prints "config OK".
ap-extract  Extracts every invoice PDF in one folder with the LLM and writes JSON results.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime, timezone

from ap_automation.config import ConfigError, load_config
from ap_automation.core.extract import (
    ExtractionError,
    ExtractionResult,
    extract_folder,
    make_client,
    write_results,
)
from ap_automation.log import ExecutionLogger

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


def build_extract_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ap-extract",
        description="Extract invoice PDFs with the LLM and write one JSON result per PDF",
    )
    parser.add_argument("--inbox", required=True, metavar="FOLDER", help="folder of invoice PDFs")
    parser.add_argument("--settings", default=DEFAULT_SETTINGS, help="path to settings.yaml")
    parser.add_argument("--rules", default=DEFAULT_RULES, help="path to rules.yaml")
    return parser


def _describe(result: ExtractionResult) -> str:
    status = "no answer" if result.invoice is None else (
        f"{len(result.issues)} issue(s)" if result.issues else "ok"
    )
    source = "cached" if result.cache_hit else f"{result.attempts} attempt(s)"
    tokens = f"{result.usage.input_tokens} in / {result.usage.output_tokens} out"
    lines = [f"{result.source_file}: {status} ({source}, {tokens}, {result.duration_ms} ms)"]
    lines += [f"    - {issue.kind}: {issue.message}" for issue in result.issues]
    return "\n".join(lines)


def extract_main(argv: Sequence[str] | None = None) -> int:
    args = build_extract_parser().parse_args(argv)
    try:
        config = load_config(args.settings, args.rules, inbox_override=[args.inbox])
        client = make_client(config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    settings = config.settings
    folder = next(iter(settings.inputs.invoice_batches.values()))
    out_dir = settings.outputs.extract_dir / folder.name
    run_id = datetime.now(timezone.utc).strftime(settings.outputs.run_timestamp_format)
    logger = ExecutionLogger(out_dir / settings.logging.execution_log_file, run_id)
    try:
        run = extract_folder(folder, config, client, logger=logger,
                             on_result=lambda r: print(_describe(r), flush=True))
    except ExtractionError as exc:
        print(f"extraction error: {exc}", file=sys.stderr)
        return 2
    write_results(run.results, out_dir)
    with_issues = sum(1 for r in run.results if r.issues)
    tokens_in = sum(r.usage.input_tokens for r in run.results)
    tokens_out = sum(r.usage.output_tokens for r in run.results)
    print(f"{len(run.results)} document(s), {with_issues} with issues, "
          f"{tokens_in} input / {tokens_out} output tokens. Results in {out_dir}")
    if run.skipped:
        print(f"skipped (not invoices): {', '.join(run.skipped)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

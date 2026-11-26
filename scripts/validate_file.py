#!/usr/bin/env python3
"""Check a real Mislaka or Har HaBituach file against the parsers and print a
report that is safe to send on: it contains no value from the file.

    python scripts/validate_file.py PATH [--out report.json] [--show-vocabulary]

The file is read into memory. Nothing is written except the report (to the
screen, or to --out). No database, no network, no log. The report does not
contain the file name or path either: only the detected kind and the size.

--show-vocabulary (Har HaBituach only) adds the distinct values of the five
category columns (ענף ראשי, ענף (משני), סוג מוצר, סוג פרמיה, סיווג תכנית).
Those are cell values: read that section before sending the report.

What is in the report: app/importer/validation.py.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.importer.validation import REPORT_VERSION, build_report  # noqa: E402


def _failure(reason: str, exc: BaseException) -> dict:
    # Only the class of the error: its text would repeat the path.
    return {"report_version": REPORT_VERSION, "error": reason, "error_type": type(exc).__name__}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validation report without file content.")
    parser.add_argument("path", help="a Mislaka .xml or a Har HaBituach .xlsx / .csv file")
    parser.add_argument("--out", help="write the report to this file instead of the screen")
    parser.add_argument(
        "--show-vocabulary",
        action="store_true",
        help="Har HaBituach: also list the values of the category columns (cell values!)",
    )
    args = parser.parse_args(argv)

    status = 0
    try:
        with open(args.path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        report, status = _failure("cannot_read_file", exc), 2
    else:
        report = build_report(os.path.basename(args.path), data, show_vocabulary=args.show_vocabulary)

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
        except OSError as exc:
            print(json.dumps(_failure("cannot_write_report", exc)), file=sys.stderr)
            return 2
        print("report written")
    else:
        print(text)
    return status


if __name__ == "__main__":
    sys.exit(main())

"""Validate a dataset from the command line.

    python -m rosa_contract <dataset_dir> [--quick]
"""

import argparse
import sys

from rosa_contract.validate import validate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rosa_contract", description="Validate a dataset against the ROSA dataset contract.")
    parser.add_argument("dataset_dir", help="the dataset folder, holding manifest.json")
    parser.add_argument("--quick", action="store_true", help="check structure only; open no tile files")
    args = parser.parse_args(argv)
    report = validate(args.dataset_dir, quick=args.quick)
    print(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())

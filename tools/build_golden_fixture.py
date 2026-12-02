"""Rebuild the golden fixture that ships inside the rosa_contract package.

Run it from the repo root after a change to the generator or the synthetic
zone that ``test_golden_fixture.py`` reports as drift:

    .venv/bin/python tools/build_golden_fixture.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from rosa_contract import golden_fixture_dir, validate

from tests.rosa_contract.golden import build_golden_fixture


def main() -> int:
    out = build_golden_fixture(golden_fixture_dir())
    report = validate(out)
    print(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Fail if a module of the integration is not covered well enough.

pytest-cov only checks the total. SPEC.md section 9 asks for more than 95 % per
module and 100 % for the setup and the options. Reads the file written by
``pytest --cov --cov-report=json``.
"""

import json
from pathlib import Path
import sys

REPOSITORY = Path(__file__).parent.parent
INTEGRATION = "custom_components/openwb2"
MINIMUM = 95.0


def main() -> int:
    """Print every module that misses its limit and return the exit code."""
    report = json.loads((REPOSITORY / "coverage.json").read_text(encoding="utf-8"))
    failed = False
    for file in sorted((REPOSITORY / INTEGRATION).rglob("*.py")):
        name = file.relative_to(REPOSITORY).as_posix()
        if name not in report["files"]:
            print(f"{name}: not measured")
            failed = True
            continue
        covered = report["files"][name]["summary"]["percent_covered"]
        if file.name in ("config_flow.py", "options_flow.py"):
            enough, limit = covered == 100, "must be 100 %"
        else:
            enough, limit = covered > MINIMUM, f"must be above {MINIMUM:g} %"
        if not enough:
            print(f"{name}: {covered:.2f} % covered, {limit}")
            failed = True
    if not failed:
        print("Every module is covered well enough.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

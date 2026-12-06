"""Run the co-pilot evaluation harness (Trace v2 item 4).

Loads every fixture in backend/eval/fixtures/, scores each recorded
explanation against its declared first wrong step, and prints a
per-fixture pass/fail report. Exits 1 when any fixture fails, so the
pytest harness test (and CI) fails with it.

Usage:
    python -m eval.run_copilot_eval            # from backend/
    python backend/eval/run_copilot_eval.py    # from the repo root

The recorded explanations are hand-written references for the offline
harness, not model output: the suite measures whether an explanation
would pass the citation and value rules, without spending a model
call. A scheduled live variant (a later slice) records real model
responses against the same fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running as a script from the repo root as well as -m from backend/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.copilot_eval import (  # noqa: E402
    load_fixtures,
    score_explanation,
    score_fixture,
)


def main(fixtures_dir: str | Path | None = None) -> int:
    """Score every fixture; return 0 only when all of them pass."""
    directory = Path(fixtures_dir or Path(__file__).resolve().parent / "fixtures")
    fixtures = load_fixtures(directory)
    if not fixtures:
        print(f"no fixtures in {directory}")
        return 1
    failed = 0
    passed = 0
    for fixture in fixtures:
        score = score_fixture(fixture)
        status = "PASS" if score.passed else "FAIL"
        detail = "" if score.passed else ": " + "; ".join(score.failures())
        print(f"[{status}] {fixture.fixture_id} ({fixture.bug}){detail}")
        if score.passed:
            passed += 1
        else:
            failed += 1
        if fixture.wrong_explanation is not None:
            control = score_explanation(
                fixture.trace, fixture.first_wrong_step,
                fixture.first_wrong_line, fixture.wrong_explanation,
            )
            control_status = "PASS" if not control.passed else "FAIL"
            control_detail = (
                "" if not control.passed
                else ": wrong explanation scored as passing")
            print(f"[{control_status}] {fixture.fixture_id} "
                  f"(deliberately wrong explanation correctly rejected)"
                  f"{control_detail}")
            if control.passed:
                failed += 1
    print(f"{passed}/{len(fixtures)} fixtures pass")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

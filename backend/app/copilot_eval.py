"""Mechanical scoring for co-pilot explanations (Trace v2 item 4).

The harness asks one question per fixture: does the explanation cite
the correct first wrong step and line, and does it name only values
that are actually in the trace? Both checks are mechanical, so the
suite runs offline in CI with recorded explanations and no model key.

Rules, each deliberately narrow:
- Citation: the text must contain "step <i>" and "line <n>" for the
  fixture's declared first wrong step, with word boundaries, so
  "step 3" never matches "step 30".
- Values: every number and every quoted string in the text must appear
  in the trace. Numbers are compared as floats, so 3 and 3.0 are the
  same value. The allowed set comes from user-visible values only:
  step indices, line numbers, source lines, stdout, and locals with
  dunder keys (``__name__``, ``__builtins__``) skipped, because the
  tracer records the builtins module in every module-level step and
  its docstring would otherwise admit almost any number.

What the rules cannot catch is documented, not hidden: a wrong
variable name, or a number that happens to appear somewhere in the
trace by coincidence, passes. The harness measures citation and value
discipline, not whether the explanation is insightful.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .trace_schema import Trace

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
_QUOTED_RE = re.compile(r'"([^"\n]*)"|\'([^\'\n]*)\'')


@dataclass
class EvalScore:
    """Per-fixture result of scoring one explanation."""

    fixture_id: str
    cites_correct_step: bool
    cites_correct_line: bool
    invented_numbers: list[str]
    invented_strings: list[str]

    @property
    def passed(self) -> bool:
        return (self.cites_correct_step and self.cites_correct_line
                and not self.invented_numbers and not self.invented_strings)

    def failures(self) -> list[str]:
        """One plain line per failed rule, for the report."""
        out = []
        if not self.cites_correct_step:
            out.append("does not cite the correct step")
        if not self.cites_correct_line:
            out.append("does not cite the correct line")
        for number in self.invented_numbers:
            out.append(f"invents number {number}")
        for string in self.invented_strings:
            out.append(f"invents string {string!r}")
        return out


def _user_locals(step) -> dict:
    """A step's locals without the tracer's dunder noise."""
    return {k: v for k, v in step.locals.items() if not k.startswith("__")}


def _allowed_numbers(trace: Trace) -> set[float]:
    """Numbers an explanation may name, from the trace itself."""
    text = "\n".join(trace.source_lines)
    for step in trace.steps:
        text += f"\n{step.i} {step.line}"
        text += "\n" + step.stdout_so_far
        text += "\n" + json.dumps(_user_locals(step), default=str)
    return {float(n) for n in _NUMBER_RE.findall(text)}


def _allowed_strings(trace: Trace) -> set[str]:
    """Quoted strings an explanation may name, from the trace itself."""
    text = "\n".join(trace.source_lines)
    for step in trace.steps:
        text += "\n" + step.stdout_so_far
        text += "\n" + json.dumps(_user_locals(step), default=str)
    found = set()
    for double, single in _QUOTED_RE.findall(text):
        found.add(double or single)
    return found


def score_explanation(trace: Trace, expected_step: int,
                      expected_line: int, text: str) -> EvalScore:
    """Score one explanation against a fixture's declared wrong step."""
    lowered = text.lower()
    cites_step = re.search(rf"\bstep\s+{expected_step}\b", lowered) is not None
    cites_line = re.search(rf"\bline\s+{expected_line}\b", lowered) is not None
    allowed_numbers = _allowed_numbers(trace)
    invented_numbers = sorted(
        {n for n in _NUMBER_RE.findall(text) if float(n) not in allowed_numbers},
        key=float,
    )
    allowed_strings = _allowed_strings(trace)
    invented_strings = sorted(
        {s for double, single in _QUOTED_RE.findall(text)
         for s in (double or single,) if s not in allowed_strings}
    )
    return EvalScore(
        fixture_id="",
        cites_correct_step=cites_step,
        cites_correct_line=cites_line,
        invented_numbers=invented_numbers,
        invented_strings=invented_strings,
    )


@dataclass
class EvalFixture:
    """One seeded bug: a recorded trace, the hand-checked first wrong
    step, and the explanations scored against it."""

    fixture_id: str
    bug: str
    trace: Trace
    first_wrong_step: int
    first_wrong_line: int
    explanation: str
    wrong_explanation: str | None = None


def load_fixture(path: str | Path) -> EvalFixture:
    """Load one fixture JSON file from backend/eval/fixtures/."""
    data = json.loads(Path(path).read_text())
    return EvalFixture(
        fixture_id=data["id"],
        bug=data["bug"],
        trace=Trace.model_validate(data["trace"]),
        first_wrong_step=data["first_wrong_step"],
        first_wrong_line=data["first_wrong_line"],
        explanation=data["explanation"],
        wrong_explanation=data.get("wrong_explanation"),
    )


def load_fixtures(directory: str | Path) -> list[EvalFixture]:
    """Load every fixture in a directory, sorted by file name."""
    directory = Path(directory)
    return [load_fixture(p) for p in sorted(directory.glob("*.json"))]


def score_fixture(fixture: EvalFixture) -> EvalScore:
    """Score a fixture's recorded explanation against its wrong step."""
    score = score_explanation(
        fixture.trace, fixture.first_wrong_step, fixture.first_wrong_line,
        fixture.explanation,
    )
    score.fixture_id = fixture.fixture_id
    return score

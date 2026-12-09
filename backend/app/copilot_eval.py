"""Mechanical scoring for co-pilot explanations (Trace v2 items 4 and 5).

Item 4 is the offline harness: score_explanation asks, for one fixture,
does the explanation cite the correct first wrong step and line, and
does it name only values that are actually in the trace? Both checks
are mechanical, so the suite runs offline in CI with recorded
explanations and no model key.

Item 5 reuses the same rules at runtime: validate_explanation checks
an answer before it reaches the client, against the trace it claims
to explain. The difference is the question: the harness asks "does it
cite the RIGHT step", validation asks "does every step and line it
cites EXIST, and is every value it names in the trace". A text that
cites nothing passes validation vacuously; the caller still adds the
factual header, and the harness (not validation) is what requires a
citation at all.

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
  Runtime validation (item 5) is stricter than the harness: when the
  text cites one or more steps, a named value must appear in a cited
  step's own snapshot (its step index, line, source line, stdout, and
  locals), not just somewhere in the trace, so a value from a later
  step cannot be attributed to an earlier one. A text that cites no
  step falls back to the trace-wide set. The harness (item 4) keeps
  the trace-wide rule: it scores recorded explanations against a
  declared wrong step, and its fixtures cite that step.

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
_CITED_STEP_RE = re.compile(r"\bstep\s+(\d+)\b")
_CITED_LINE_RE = re.compile(r"\bline\s+(\d+)\b")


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


def _numbers_in(text: str) -> set[float]:
    """Numbers named in a block of trace text, compared as floats."""
    return {float(n) for n in _NUMBER_RE.findall(text)}


def _strings_in(text: str) -> set[str]:
    """Quoted strings named in a block of trace text."""
    return {double or single
            for double, single in _QUOTED_RE.findall(text)}


def _step_snapshot_text(step, source_lines: list[str]) -> str:
    """The user-visible text of one step's own snapshot.

    Its step index, line number, the source line it executes, its
    stdout so far, and its locals. Nothing from any other step.
    """
    line = (source_lines[step.line - 1]
            if 0 < step.line <= len(source_lines) else "")
    return (f"{step.i} {step.line}\n{line}\n{step.stdout_so_far}\n"
            + json.dumps(_user_locals(step), default=str))


def _allowed_numbers(trace: Trace) -> set[float]:
    """Numbers an explanation may name, from the trace itself."""
    text = "\n".join(trace.source_lines)
    for step in trace.steps:
        text += f"\n{step.i} {step.line}"
        text += "\n" + step.stdout_so_far
        text += "\n" + json.dumps(_user_locals(step), default=str)
    return _numbers_in(text)


def _allowed_strings(trace: Trace) -> set[str]:
    """Quoted strings an explanation may name, from the trace itself."""
    text = "\n".join(trace.source_lines)
    for step in trace.steps:
        text += "\n" + step.stdout_so_far
        text += "\n" + json.dumps(_user_locals(step), default=str)
    return _strings_in(text)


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


@dataclass
class ValidationResult:
    """Runtime check of one model answer against its own trace (item 5).

    Unlike EvalScore, this does not know which step is "right": it
    only checks that every step and line the text cites exists in the
    trace, and that every number and quoted string it names is in the
    trace. A text citing nothing is valid here; requiring a citation
    is the harness's job, not the runtime check's. When the text does
    cite steps, the value check is per step: a named value must appear
    in a cited step's own snapshot, not just somewhere in the trace.
    """

    bad_steps: list[int]
    bad_lines: list[int]
    invented_numbers: list[str]
    invented_strings: list[str]

    @property
    def valid(self) -> bool:
        return (not self.bad_steps and not self.bad_lines
                and not self.invented_numbers and not self.invented_strings)

    def failures(self) -> list[str]:
        """One plain line per failed rule, for logs and tests."""
        out = []
        for step in self.bad_steps:
            out.append(f"cites step {step}, which is not in the trace")
        for line in self.bad_lines:
            out.append(f"cites line {line}, which is not in the trace")
        for number in self.invented_numbers:
            out.append(f"invents number {number}")
        for string in self.invented_strings:
            out.append(f"invents string {string!r}")
        return out


def validate_explanation(trace: Trace, text: str) -> ValidationResult:
    """Check a model answer against the trace it claims to explain.

    A value named alongside a step citation must appear in that
    step's own snapshot; only a text that cites no step at all is
    checked against the whole trace.
    """
    lowered = text.lower()
    real_steps = {step.i for step in trace.steps}
    bad_steps = sorted(
        {int(n) for n in _CITED_STEP_RE.findall(lowered)}
        - real_steps)
    bad_lines = sorted(
        n for n in {int(m) for m in _CITED_LINE_RE.findall(lowered)}
        if n < 1 or n > len(trace.source_lines))
    cited_steps = ({int(n) for n in _CITED_STEP_RE.findall(lowered)}
                   & real_steps)
    if cited_steps:
        snapshots = [_step_snapshot_text(step, trace.source_lines)
                     for step in trace.steps if step.i in cited_steps]
        allowed_numbers = set().union(
            *(_numbers_in(s) for s in snapshots))
        allowed_strings = set().union(
            *(_strings_in(s) for s in snapshots))
    else:
        allowed_numbers = _allowed_numbers(trace)
        allowed_strings = _allowed_strings(trace)
    invented_numbers = sorted(
        {n for n in _NUMBER_RE.findall(text) if float(n) not in allowed_numbers},
        key=float,
    )
    invented_strings = sorted(
        {s for double, single in _QUOTED_RE.findall(text)
         for s in (double or single,) if s not in allowed_strings}
    )
    return ValidationResult(
        bad_steps=bad_steps,
        bad_lines=bad_lines,
        invented_numbers=invented_numbers,
        invented_strings=invented_strings,
    )

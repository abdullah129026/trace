"""Tests for the co-pilot evaluation harness (Trace v2 item 4).

The harness scores explanations mechanically: cite the correct first
wrong step and line, name only values that are in the trace. The
fixture suite runs offline in CI with recorded explanations; no test
needs a Groq key. The deliberately wrong explanation is the control:
if the scorer ever passes it, the harness is broken, not the model.
"""

from pathlib import Path

from app.copilot_eval import (
    EvalFixture,
    load_fixtures,
    score_explanation,
    score_fixture,
    validate_explanation,
)
from app.trace_schema import Trace, TraceResult, TraceStep

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "eval" / "fixtures"


def _trace() -> Trace:
    return Trace(
        language="python",
        room_id="LOCAL",
        source_lines=["x = 1", "y = x + 2"],
        steps=[
            TraceStep(i=0, line=1, event="line", stack=[], locals={"x": 1}),
            TraceStep(i=1, line=2, event="line", stack=[],
                      locals={"x": 1, "y": 3}),
        ],
        result=TraceResult(status="ok", steps_captured=2),
    )


def test_score_passes_correct_citation_and_values():
    score = score_explanation(
        _trace(), 1, 2, "Step 1 (line 2): y is x + 2, so y is 3.")
    assert score.passed
    assert score.failures() == []


def test_score_fails_wrong_step_and_wrong_line():
    score = score_explanation(_trace(), 1, 2, "Step 0 (line 1): x is 1.")
    assert not score.passed
    assert "does not cite the correct step" in score.failures()
    assert "does not cite the correct line" in score.failures()


def test_score_fails_invented_number():
    score = score_explanation(
        _trace(), 1, 2, "Step 1 (line 2): y is 99.")
    assert not score.passed
    assert "invents number 99" in score.failures()


def test_score_fails_invented_quoted_string():
    score = score_explanation(
        _trace(), 1, 2, 'Step 1 (line 2): y is called "total".')
    assert not score.passed
    assert 'invents string \'total\'' in score.failures()


def test_score_requires_a_citation_at_all():
    score = score_explanation(_trace(), 1, 2, "y is 3.")
    assert not score.passed
    assert "does not cite the correct step" in score.failures()
    assert "does not cite the correct line" in score.failures()


def test_step_citation_needs_a_word_boundary():
    # "step 1" must not match "step 10": the expected step is 1, the
    # text cites step 10, so the citation fails.
    score = score_explanation(
        _trace(), 1, 2, "Step 10 (line 2): y is 3.")
    assert not score.cites_correct_step


def test_validate_passes_correct_citation_and_values():
    result = validate_explanation(
        _trace(), "Step 1 (line 2): y is x + 2, so y is 3.")
    assert result.valid
    assert result.failures() == []


def test_validate_fails_fabricated_step():
    result = validate_explanation(_trace(), "Step 9 (line 2): y is 3.")
    assert not result.valid
    assert result.bad_steps == [9]
    assert result.bad_lines == []
    assert "cites step 9, which is not in the trace" in result.failures()


def test_validate_fails_fabricated_line():
    result = validate_explanation(_trace(), "Step 1 (line 9): y is 3.")
    assert not result.valid
    assert result.bad_lines == [9]
    assert result.bad_steps == []


def test_validate_fails_invented_number():
    result = validate_explanation(_trace(), "Step 1 (line 2): y is 99.")
    assert not result.valid
    assert result.invented_numbers == ["99"]
    assert result.bad_steps == [] and result.bad_lines == []
    assert "invents number 99" in result.failures()


def test_validate_fails_invented_quoted_string():
    result = validate_explanation(
        _trace(), 'Step 1 (line 2): y is called "total".')
    assert not result.valid
    assert result.invented_strings == ["total"]


def test_validate_passes_text_with_no_citation():
    # Validation checks what is cited, it does not require a citation:
    # requiring one is the harness's job. The caller still adds the
    # factual header for a citation-less answer.
    result = validate_explanation(_trace(), "y is 3.")
    assert result.valid


def test_validate_step_citation_needs_a_word_boundary():
    # "step 10" is one citation of a step that does not exist; it must
    # not also read as a citation of step 1.
    result = validate_explanation(_trace(), "Step 10 (line 2): y is 3.")
    assert result.bad_steps == [10]


def test_validate_fails_value_from_another_step():
    # 3 is real (step 1's y), but the text attributes it to step 0,
    # whose snapshot has no 3: per-step, not trace-wide.
    result = validate_explanation(_trace(), "Step 0 (line 1): y is 3.")
    assert not result.valid
    assert result.invented_numbers == ["3"]
    assert result.bad_steps == [] and result.bad_lines == []


def test_validate_passes_value_from_the_cited_step():
    result = validate_explanation(_trace(), "Step 0 (line 1): x is 1.")
    assert result.valid
    assert result.failures() == []


def test_validate_passes_value_from_any_cited_step():
    # Citing both steps allows values from either snapshot.
    result = validate_explanation(
        _trace(),
        "Step 0 (line 1) sets x to 1, then step 1 (line 2) makes y 3.")
    assert result.valid


def _string_trace() -> Trace:
    return Trace(
        language="python",
        room_id="LOCAL",
        source_lines=["x = 1", "name = 'ada'"],
        steps=[
            TraceStep(i=0, line=1, event="line", stack=[], locals={"x": 1}),
            TraceStep(i=1, line=2, event="line", stack=[],
                      locals={"x": 1, "name": "ada"}),
        ],
        result=TraceResult(status="ok", steps_captured=2),
    )


def test_validate_fails_string_from_another_step():
    result = validate_explanation(
        _string_trace(), 'Step 0 (line 1): the name is "ada".')
    assert not result.valid
    assert result.invented_strings == ["ada"]


def test_validate_passes_string_from_the_cited_step():
    result = validate_explanation(
        _string_trace(), 'Step 1 (line 2): the name is "ada".')
    assert result.valid


def test_harness_scores_every_fixture():
    """The suite itself, as CI runs it: every recorded explanation
    passes, and the deliberately wrong one fails."""
    fixtures = load_fixtures(FIXTURES_DIR)
    assert [f.fixture_id for f in fixtures] == [
        "exception-mid-run", "list-aliasing", "off-by-one", "wrong-return"]
    for fixture in fixtures:
        score = score_fixture(fixture)
        assert score.passed, f"{fixture.fixture_id}: {score.failures()}"
        assert fixture.trace.steps[fixture.first_wrong_step].line == (
            fixture.first_wrong_line)
    wrong = next(f for f in fixtures if f.wrong_explanation is not None)
    control = score_explanation(
        wrong.trace, wrong.first_wrong_step, wrong.first_wrong_line,
        wrong.wrong_explanation)
    assert not control.passed
    assert not control.cites_correct_step
    assert not control.cites_correct_line
    assert control.invented_numbers


def test_runner_reports_all_fixtures_passing(capsys):
    from eval.run_copilot_eval import main

    assert main(FIXTURES_DIR) == 0
    out = capsys.readouterr().out
    assert "4/4 fixtures pass" in out
    assert "[PASS] wrong-return" in out
    assert "correctly rejected" in out


def test_runner_fails_when_a_fixture_fails(tmp_path):
    """A bad recorded explanation fails the run, so the harness can
    never silently bless a wrong answer."""
    from eval.run_copilot_eval import main

    fixture = EvalFixture(
        fixture_id="broken",
        bug="test fixture",
        trace=_trace(),
        first_wrong_step=1,
        first_wrong_line=2,
        explanation="Step 0 (line 1): y is 99.",
    )
    import json

    data = {
        "id": fixture.fixture_id,
        "bug": fixture.bug,
        "first_wrong_step": fixture.first_wrong_step,
        "first_wrong_line": fixture.first_wrong_line,
        "explanation": fixture.explanation,
        "trace": json.loads(fixture.trace.model_dump_json()),
    }
    (tmp_path / "broken.json").write_text(json.dumps(data))
    assert main(tmp_path) == 1

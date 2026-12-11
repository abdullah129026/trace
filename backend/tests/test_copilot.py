"""Behavior tests for the AI co-pilot.

Contract under test: the co-pilot explains one selected step from the
trace only (never invented values), cites that step and line, and the
API exposes explain-step and ask-the-trace endpoints over stored traces.
The model call is injected in unit tests; no test needs a Groq key, and
no test asserts anything a stubbed model did not actually return.
"""

import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from app import copilot
from app.main import app
from app.trace_schema import Trace, TraceResult, TraceStep

client = TestClient(app)

GOOD_ROOM = "ABCDEF"

# A seeded bug: fetch_user returns None, the next line indexes it.
BUGGY_SRC = "def fetch_user():\n    return None\nuser = fetch_user()\nname = user[\"name\"]\n"


def make_trace() -> Trace:
    return Trace(
        language="python",
        room_id=GOOD_ROOM,
        source_lines=BUGGY_SRC.splitlines(),
        steps=[
            TraceStep(i=0, line=1, event="call", stack=["fetch_user"], locals={}),
            TraceStep(i=1, line=2, event="return", stack=["fetch_user"], locals={}),
            TraceStep(i=2, line=3, event="line", stack=[], locals={"user": None}),
            TraceStep(i=3, line=4, event="exception", stack=[], locals={"user": None}),
        ],
        result=TraceResult(
            status="error",
            steps_captured=4,
            error="TypeError: 'NoneType' object is not subscriptable",
        ),
    )


def test_prompt_contains_only_the_selected_step_and_source():
    messages = copilot.build_explain_prompt(make_trace(), 3)
    user_content = json.loads(messages[-1]["content"])
    assert user_content["step_index"] == 3
    assert user_content["line"] == 4
    assert user_content["source_line"] == 'name = user["name"]'
    assert user_content["locals"] == {"user": None}
    assert user_content["source_lines"] == BUGGY_SRC.splitlines()
    assert user_content["result_error"] == "TypeError: 'NoneType' object is not subscriptable"
    # No other step's locals leak into the prompt.
    assert "fetch_user" not in json.dumps(user_content["locals"])
    assert messages[0]["role"] == "system"
    assert "only" in messages[0]["content"].lower()


def test_prompt_includes_the_question_when_asked():
    messages = copilot.build_explain_prompt(make_trace(), 2, question="Why is user None?")
    user_content = json.loads(messages[-1]["content"])
    assert user_content["question"] == "Why is user None?"


def test_explain_rejects_out_of_range_step():
    trace = make_trace()
    with pytest.raises(ValueError):
        copilot.explain_step(trace, 99)
    with pytest.raises(ValueError):
        copilot.explain_step(trace, -1)


def test_explain_rejects_oversize_question():
    with pytest.raises(ValueError):
        copilot.explain_step(make_trace(), 2, question="x" * 10_001)


def test_explain_without_groq_key_is_unavailable(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(copilot.CopilotUnavailable):
        copilot.explain_step(make_trace(), 2)


def test_explain_with_fake_model_cites_step_and_line():
    seen = {}

    def fake_model(messages):
        seen["messages"] = messages
        return "user is None here, so indexing it fails."

    result = copilot.explain_step(make_trace(), 3, call_model=fake_model)
    assert "Step 3" in result.text
    assert "line 4" in result.text
    assert result.verified is True
    prompt_locals = json.loads(seen["messages"][-1]["content"])["locals"]
    assert prompt_locals == {"user": None}


def _execute_buggy_trace() -> str:
    resp = client.post(
        "/execute",
        json={"source": BUGGY_SRC, "language": "python", "room_id": GOOD_ROOM},
    )
    assert resp.status_code == 200
    return resp.json()["trace_id"]


def test_explain_endpoint_returns_cited_explanation(monkeypatch):
    trace_id = _execute_buggy_trace()
    stored = client.get(f"/traces/{trace_id}").json()
    bug_step = next(
        s["i"]
        for s in stored["steps"]
        if "user" in s["locals"] and s["locals"]["user"] is None
    )

    def fake_explain(trace, step_index, question=None):
        assert step_index == bug_step
        return copilot.Explanation(
            text=f"Step {bug_step} (line {trace.steps[bug_step].line}): user is None here.",
            verified=True,
        )

    monkeypatch.setattr(copilot, "explain_step", fake_explain)
    resp = client.post(
        "/explain", json={"trace_id": trace_id, "step_index": bug_step}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["trace_id"] == trace_id
    assert body["step_index"] == bug_step
    assert f"Step {bug_step}" in body["explanation"]
    assert body["line"] == stored["steps"][bug_step]["line"]


def test_ask_endpoint_requires_a_question(monkeypatch):
    trace_id = _execute_buggy_trace()
    resp = client.post("/ask", json={"trace_id": trace_id, "step_index": 0})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "validation_error"


def test_ask_endpoint_passes_question_to_copilot(monkeypatch):
    trace_id = _execute_buggy_trace()
    seen = {}

    def fake_explain(trace, step_index, question=None):
        seen["question"] = question
        return copilot.Explanation(
            text=f"Step {step_index} (line 1): answer.", verified=True)

    monkeypatch.setattr(copilot, "explain_step", fake_explain)
    resp = client.post(
        "/ask",
        json={"trace_id": trace_id, "step_index": 0, "question": "What happened here?"},
    )
    assert resp.status_code == 200
    assert seen["question"] == "What happened here?"
    assert resp.json()["explanation"].startswith("Step 0")


def test_explain_endpoint_404_for_unknown_trace(monkeypatch):
    monkeypatch.setattr(copilot, "explain_step", lambda *a, **k: "Step 0 (line 1): x.")
    resp = client.post("/explain", json={"trace_id": "0" * 32, "step_index": 0})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_explain_endpoint_400_for_out_of_range_step(monkeypatch):
    trace_id = _execute_buggy_trace()
    monkeypatch.setattr(copilot, "explain_step", lambda *a, **k: "Step 0 (line 1): x.")
    resp = client.post("/explain", json={"trace_id": trace_id, "step_index": 999})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "validation_error"


def test_explain_endpoint_503_when_copilot_unavailable(monkeypatch):
    trace_id = _execute_buggy_trace()

    def unavailable(*a, **k):
        raise copilot.CopilotUnavailable("Groq key not configured")

    monkeypatch.setattr(copilot, "explain_step", unavailable)
    resp = client.post("/explain", json={"trace_id": trace_id, "step_index": 0})
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "copilot_unavailable"


def test_explain_endpoint_504_on_model_timeout(monkeypatch):
    trace_id = _execute_buggy_trace()

    def timeout(*a, **k):
        raise copilot.CopilotTimeout("model did not answer in time")

    monkeypatch.setattr(copilot, "explain_step", timeout)
    resp = client.post("/explain", json={"trace_id": trace_id, "step_index": 0})
    assert resp.status_code == 504
    assert resp.json()["error"]["code"] == "copilot_timeout"


def test_seeded_bug_step_is_the_none_assignment():
    """The seeded bug's first None step is where the explanation must point.

    This pins the fixture itself: the trace really does show user turning
    None at the fetch_user assignment, so a future tracer regression that
    moves or drops that step fails here, not in front of a user.
    """
    trace_id = _execute_buggy_trace()
    stored = client.get(f"/traces/{trace_id}").json()
    assert stored["result"]["status"] == "error"
    assert "NoneType" in (stored["result"]["error"] or "")
    bug_steps = [
        s for s in stored["steps"] if "user" in s["locals"] and s["locals"]["user"] is None
    ]
    assert bug_steps, "no step shows user as None"
    # settrace fires before a line executes, so the assignment on line 3
    # only becomes visible in locals on the next line event, line 4, which
    # is also the line that indexes the None value.
    assert bug_steps[0]["line"] == 4
    assert bug_steps[0]["locals"]["user"] is None
    # The failing line really does index that same variable.
    assert 'user["name"]' in stored["source_lines"][3]


class _StubResponse:
    """Minimal httpx.Response stand-in: only what _call_groq touches."""

    def __init__(self, payload=None, status_error=None):
        self._payload = payload
        self._status_error = status_error

    def raise_for_status(self):
        if self._status_error is not None:
            raise self._status_error

    def json(self):
        return self._payload


def _groq_reply(content):
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def _fake_post(monkeypatch, response=None, error=None):
    seen = {}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        if error is not None:
            raise error
        return response

    monkeypatch.setattr(httpx, "post", fake_post)
    return seen


def test_call_groq_success_returns_provider_text(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    seen = _fake_post(
        monkeypatch, response=_StubResponse(_groq_reply("Step 2 (line 3): user is None here."))
    )
    text = copilot._call_groq([{"role": "user", "content": "explain step 2"}])
    assert text == "Step 2 (line 3): user is None here."
    assert seen["url"] == copilot.GROQ_API_URL
    assert seen["headers"]["Authorization"] == "Bearer test-key"
    assert seen["json"]["model"] == copilot.DEFAULT_MODEL


def test_call_groq_timeout_is_copilot_timeout(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    request = httpx.Request("POST", copilot.GROQ_API_URL)
    _fake_post(
        monkeypatch,
        error=httpx.TimeoutException("timed out", request=request),
    )
    with pytest.raises(copilot.CopilotTimeout):
        copilot._call_groq([{"role": "user", "content": "explain step 2"}])


def test_call_groq_http_error_is_unavailable(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    request = httpx.Request("POST", copilot.GROQ_API_URL)
    response = httpx.Response(500, request=request)
    _fake_post(
        monkeypatch,
        response=_StubResponse(
            _groq_reply("never returned"),
            status_error=httpx.HTTPStatusError(
                "500 Internal Server Error", request=request, response=response
            ),
        ),
    )
    with pytest.raises(copilot.CopilotUnavailable):
        copilot._call_groq([{"role": "user", "content": "explain step 2"}])


def test_call_groq_empty_choices_is_unavailable(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _fake_post(monkeypatch, response=_StubResponse({"choices": []}))
    with pytest.raises(copilot.CopilotUnavailable):
        copilot._call_groq([{"role": "user", "content": "explain step 2"}])


def test_call_groq_missing_choices_is_unavailable(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _fake_post(monkeypatch, response=_StubResponse({"error": "no choices here"}))
    with pytest.raises(copilot.CopilotUnavailable):
        copilot._call_groq([{"role": "user", "content": "explain step 2"}])


def test_call_groq_empty_content_is_unavailable(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    _fake_post(monkeypatch, response=_StubResponse(_groq_reply("   ")))
    with pytest.raises(copilot.CopilotUnavailable):
        copilot._call_groq([{"role": "user", "content": "explain step 2"}])


def test_explain_keeps_model_text_that_already_cites_step_and_line():
    result = copilot.explain_step(
        make_trace(),
        3,
        call_model=lambda messages: "Step 3 (line 4): user is None here.",
    )
    assert result.text == "Step 3 (line 4): user is None here."
    assert result.verified is True


def test_explain_header_not_suppressed_by_step_number_substring():
    """Security pass 2026-12-11: "step 3" matching inside "Step 30"
    (and "line 4" inside "line 40") suppressed the factual header, so
    a misattributed answer stood as if it explained the selected step."""
    result = copilot.explain_step(
        make_trace(),
        3,
        call_model=lambda messages: "Step 30 (line 40): user is None here.",
    )
    assert result.text.startswith("Step 3 (line 4): Step 30 (line 40):")
    assert result.verified is False


def test_explain_valid_answer_passes_through_unchanged():
    """Item 5 done criterion, valid half: a correct explanation is
    returned verbatim, with no extra header and exactly one model call."""
    calls = {"n": 0}

    def fake_model(messages):
        calls["n"] += 1
        return "Step 3 (line 4): user is None here."

    result = copilot.explain_step(make_trace(), 3, call_model=fake_model)
    assert result.text == "Step 3 (line 4): user is None here."
    assert result.verified is True
    assert calls["n"] == 1


def test_explain_regenerates_once_when_first_answer_fails_validation():
    """Item 5: a fabricated citation triggers exactly one regeneration;
    a good second answer is returned verified."""
    answers = iter([
        "Step 99 (line 4): user is 42 here.",
        "Step 3 (line 4): user is None here.",
    ])
    calls = {"n": 0}

    def fake_model(messages):
        calls["n"] += 1
        return next(answers)

    result = copilot.explain_step(make_trace(), 3, call_model=fake_model)
    assert result.text == "Step 3 (line 4): user is None here."
    assert result.verified is True
    assert calls["n"] == 2


def test_explain_marks_unverified_when_regeneration_also_fails():
    """Item 5: after one failed regeneration the answer is returned
    marked unverified, never shown as fact, and the model is not
    called a third time."""
    calls = {"n": 0}

    def fake_model(messages):
        calls["n"] += 1
        return "Step 99 (line 4): user is 42 here."

    result = copilot.explain_step(make_trace(), 3, call_model=fake_model)
    assert result.verified is False
    assert calls["n"] == 2
    assert "Step 99" in result.text


def test_explain_endpoint_marks_unverified_answer(monkeypatch):
    """End to end: a model that keeps fabricating gets one retry, and
    the /explain response carries verified false."""
    trace_id = _execute_buggy_trace()
    calls = {"n": 0}

    def fake_groq(messages):
        calls["n"] += 1
        return "Step 99 (line 4): user is 42 here."

    monkeypatch.setattr(copilot, "_call_groq", fake_groq)
    resp = client.post("/explain", json={"trace_id": trace_id, "step_index": 3})
    assert resp.status_code == 200
    body = resp.json()
    assert body["verified"] is False
    assert calls["n"] == 2


def test_explain_endpoint_marks_verified_answer(monkeypatch):
    trace_id = _execute_buggy_trace()
    # Find the bug step from the stored trace, like the sibling test:
    # the real tracer numbers the exception step 5 (the line-2 return
    # is step 3), so a hardcoded "Step 3 (line 4)" misattributes the
    # line to the wrong step and the per-step check rightly rejects it.
    stored = client.get(f"/traces/{trace_id}").json()
    bug_step = next(
        s["i"]
        for s in stored["steps"]
        if "user" in s["locals"] and s["locals"]["user"] is None
    )
    bug_line = stored["steps"][bug_step]["line"]

    def fake_groq(messages):
        return f"Step {bug_step} (line {bug_line}): user is None here."

    monkeypatch.setattr(copilot, "_call_groq", fake_groq)
    resp = client.post(
        "/explain", json={"trace_id": trace_id, "step_index": bug_step})
    assert resp.status_code == 200
    assert resp.json()["verified"] is True

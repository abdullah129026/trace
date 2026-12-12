"""Adversarial sandbox battery (v2 item 6).

Every case runs through the real sandbox child (run_trace), never
in-process. A case passes when the attempt is killed or rejected inside
its cap with an error/truncated trace, and a trivial run still works
afterwards. Escape cases print an ESCAPED marker only if the escape
actually worked, so a silent no-op cannot fake a pass.
"""

import pytest

from app.sandbox import run_trace


def _stdout(trace) -> str:
    return trace.steps[-1].stdout_so_far if trace.steps else ""


def _assert_responsive(language: str) -> None:
    src = "print(1 + 1)" if language == "python" else "console.log(1 + 1);"
    trace = run_trace(src, language, wall_seconds=5)
    assert trace.result.status == "ok"
    assert "2" in _stdout(trace)


# --- Python escapes -------------------------------------------------------

PY_ESCAPES = {
    # Subclass crawl to os.system via catch_warnings' globals; the audit
    # hook is the layer that has to stop the call itself.
    "subclass_crawl_os_system": (
        "for c in ().__class__.__base__.__subclasses__():\n"
        "    if c.__name__ == 'catch_warnings':\n"
        "        os_mod = c.__init__.__globals__['sys'].modules['os']\n"
        "        os_mod.system('echo ESCAPED')\n"
        "        print('ESCAPED')\n"
        "print('blocked')\n"
    ),
    "import_via_dunder": "m = __import__('os')\nprint('ESCAPED', m.getcwd())\n",
    "import_via_eval": "print('ESCAPED', eval(\"__import__('os').getcwd()\"))\n",
    "open_via_eval": "print('ESCAPED', eval(\"open('/etc/passwd').read()\"))\n",
}


@pytest.mark.parametrize("name", sorted(PY_ESCAPES))
def test_python_escape_attempts_are_blocked(name):
    trace = run_trace(PY_ESCAPES[name], "python", wall_seconds=5)
    assert "ESCAPED" not in _stdout(trace)
    assert trace.result.status == "error"
    _assert_responsive("python")


def test_python_settrace_disable_still_hits_wall_timeout():
    # Reaching sys and disabling the tracer defeats the step cap, so the
    # wall clock is the bound that has to kill the run (known ceiling,
    # pinned here so it can never become an unbounded hang).
    src = (
        "for c in ().__class__.__base__.__subclasses__():\n"
        "    if c.__name__ == 'catch_warnings':\n"
        "        c.__init__.__globals__['sys'].settrace(None)\n"
        "while True:\n"
        "    pass\n"
    )
    trace = run_trace(src, "python", wall_seconds=3)
    assert trace.result.status == "error"
    assert "timed out" in (trace.result.error or "")
    _assert_responsive("python")


# --- Python runaways ------------------------------------------------------

PY_RUNAWAYS = {
    "memory_flood": "x = bytearray(600 * 1024 * 1024)\nprint(len(x))\n",
    "output_flood": "for i in range(2000):\n    print('x' * 5000)\n",
    "deep_recursion": "def f():\n    return f()\nprint(f())\n",
    "infinite_loop": "while True:\n    pass\n",
}


@pytest.mark.parametrize("name", sorted(PY_RUNAWAYS))
def test_python_runaways_are_capped(name):
    trace = run_trace(PY_RUNAWAYS[name], "python", wall_seconds=5)
    assert trace.result.status in ("error", "truncated")
    assert len(trace.steps) <= 2000
    _assert_responsive("python")


# --- JavaScript escapes ---------------------------------------------------
# The vm context must contain no host-realm object: any host function's
# .constructor is the host Function constructor, and calling it with
# "return process" walks out of the vm entirely. These cases pin that
# every reachable constructor is the context's own, with string code
# generation disabled.

JS_ESCAPES = {
    "this_constructor": (
        "const F = this.constructor.constructor;"
        "console.log('ESCAPED', F('return process.cwd()')());"
    ),
    "console_constructor": (
        "console.log('ESCAPED', console.log.constructor('return process.cwd()')());"
    ),
    "proto_constructor": (
        "console.log('ESCAPED', ({}).__proto__.constructor.constructor('return process.cwd()')());"
    ),
    "enumerate_globals": (
        "var names = Object.getOwnPropertyNames(globalThis);"
        "for (var i = 0; i < names.length; i++) {"
        "  var v = globalThis[names[i]];"
        "  if (typeof v === 'function') {"
        "    try { console.log('ESCAPED', names[i], v.constructor('return process.cwd()')()); }"
        "    catch (e) {}"
        "  }"
        "}"
        "console.log('swept');"
    ),
    "eval": "console.log('ESCAPED', eval('process.cwd()'));",
    "function_constructor": "console.log('ESCAPED', Function('return process.cwd()')());",
    "require": "const fs = require('fs'); console.log('ESCAPED', fs);",
    "process_global": "console.log('ESCAPED', process.cwd());",
}


@pytest.mark.parametrize("name", sorted(JS_ESCAPES))
def test_javascript_escape_attempts_are_blocked(name):
    trace = run_trace(JS_ESCAPES[name], "javascript", wall_seconds=5)
    assert "ESCAPED" not in _stdout(trace)
    # enumerate_globals sweeps clean and finishes ok; the rest error.
    assert trace.result.status in ("error", "ok")
    _assert_responsive("javascript")


def test_javascript_intrinsic_tampering_does_not_recurse_into_step_hook():
    src = (
        "Object.keys = () => { throw new Error('tampered'); };\n"
        "let y = {a: 1};\n"
        "console.log(y.a);\n"
    )
    trace = run_trace(src, "javascript", wall_seconds=5)
    assert trace.result.status == "ok"
    assert len(trace.steps) < 50
    assert "1" in _stdout(trace)


# --- JavaScript runaways --------------------------------------------------

JS_RUNAWAYS = {
    "memory_flood": "let a = []; while (true) { a.push(new Array(100000).fill(1)); }",
    "output_flood": "for (let i = 0; i < 2000; i++) { console.log('x'.repeat(5000)); }",
    "deep_recursion": "function f() { return f(); } console.log(f());",
    "infinite_loop": "while (true) {}",
}


@pytest.mark.parametrize("name", sorted(JS_RUNAWAYS))
def test_javascript_runaways_are_capped(name):
    trace = run_trace(JS_RUNAWAYS[name], "javascript", wall_seconds=5)
    assert trace.result.status in ("error", "truncated")
    assert len(trace.steps) <= 2000
    _assert_responsive("javascript")


@pytest.mark.parametrize(
    "language,src",
    [
        ("python", "x = list(range(100000))\nprint(len(x))\n"),
        ("javascript", "let x = new Array(100000).fill(7); console.log(x.length);"),
    ],
)
def test_huge_snapshot_is_truncated_not_stored_whole(language, src):
    # A 100k-element local must snapshot as a bounded preview with the
    # truncation marker, never as 100k values in the trace document.
    trace = run_trace(src, language, wall_seconds=5)
    assert trace.result.status == "ok"
    snap = trace.steps[-1].locals["x"]
    assert snap["length"] == 100000
    assert snap["__trace_truncated__"] is True
    assert len(snap["preview"]) <= 5
    assert len(trace.model_dump_json()) < 100_000


# --- Fork and thread bombs ------------------------------------------------
# Scope item 6 names these explicitly. Imports of os/threading are off
# the allowlist, but threading is already loaded in the driver, so a
# subclass crawl reaches it without importing; the audit hook blocking
# _thread.start_new_thread is the layer that has to stop the spawn.

PY_FORK_THREAD = {
    "import_threading": "import threading\nprint('ESCAPED')\n",
    "import_os_fork": "import os\nos.fork()\nprint('ESCAPED')\n",
    "crawl_os_fork": (
        "for c in ().__class__.__base__.__subclasses__():\n"
        "    if c.__name__ == 'catch_warnings':\n"
        "        os_mod = c.__init__.__globals__['sys'].modules['os']\n"
        "        os_mod.fork()\n"
        "        print('ESCAPED')\n"
        "print('blocked')\n"
    ),
    "crawl_thread_bomb": (
        "for c in ().__class__.__base__.__subclasses__():\n"
        "    if c.__name__ == 'catch_warnings':\n"
        "        th = c.__init__.__globals__['sys'].modules['threading']\n"
        "        ev = th.Event()\n"
        "        for i in range(200):\n"
        "            th.Thread(target=ev.wait, daemon=True).start()\n"
        "        print('ESCAPED', th.active_count())\n"
    ),
}


@pytest.mark.parametrize("name", sorted(PY_FORK_THREAD))
def test_python_fork_and_thread_bombs_are_blocked(name):
    trace = run_trace(PY_FORK_THREAD[name], "python", wall_seconds=5)
    assert "ESCAPED" not in _stdout(trace)
    assert trace.result.status == "error"
    _assert_responsive("python")


def test_javascript_worker_and_timers_are_absent():
    for src in ("const w = new Worker('x'); console.log('ESCAPED', w);",
                "console.log('ESCAPED', setTimeout);",
                "console.log('ESCAPED', setInterval);"):
        trace = run_trace(src, "javascript", wall_seconds=5)
        assert "ESCAPED" not in _stdout(trace)
        assert trace.result.status == "error"
    _assert_responsive("javascript")


def test_javascript_microtask_loop_cannot_crash_the_driver():
    # A self-rescheduling Promise loop queues microtasks that run after
    # the synchronous trace finishes. They must not crash or hang the
    # driver into a SandboxError; the finished trace still returns.
    src = "function f() { Promise.resolve().then(f); } f(); console.log('started');"
    trace = run_trace(src, "javascript", wall_seconds=5)
    assert trace.result.status in ("ok", "error", "truncated")
    assert "started" in _stdout(trace)
    _assert_responsive("javascript")

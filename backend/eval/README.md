# Co-pilot evaluation harness (Trace v2 item 4)

A fixture suite of seeded bug traces, scored mechanically: an
explanation must cite the correct first wrong step and line, and must
not name values absent from the trace. Runs offline in CI with
recorded explanations, no model key needed.

## Fixtures

Each file in `fixtures/` is one seeded bug: a trace recorded from the
real Python tracer, the hand-checked first wrong step (index and
line), and a reference explanation written to pass the rules.

- `wrong-return`: `add` returns `a - b`, so `total` is -1. First wrong
  step is the return event on line 2. Also carries a deliberately
  wrong explanation (wrong step, invented numbers 99 and 5) that the
  harness must reject.
- `list-aliasing`: `b = a` aliases the list, so `b.append(3)` changes
  `a` too. First wrong step is the append's return event on line 3.
- `off-by-one`: `range(len(xs) - 1)` skips the last element, total
  stays 30. First wrong step is the `for` line evaluating the bound.
  The reference explanation never says 60: the correct total does not
  appear in the trace, so naming it would fail the value rule.
- `exception-mid-run`: `fetch_user` returns `None`, the next line
  indexes it. First wrong step is the line event on line 4 where
  `user` is first visible as `None`.

## Rules

See `backend/app/copilot_eval.py`. Citation needs `step <i>` and
`line <n>` for the declared step, with word boundaries. Values: every
number and quoted string in the explanation must appear in the trace
(user locals only, dunder keys skipped; step indices and line numbers
count). What the rules cannot catch is documented in the module: a
wrong variable name, or a number that appears in the trace by
coincidence, passes.

## Running it

```sh
python -m eval.run_copilot_eval   # from backend/
python -m pytest backend/tests/test_copilot_eval.py -q
```

The pytest harness test runs every fixture through the scorer and is
part of CI. A scheduled live variant that records real model
responses against the same fixtures is a later slice, not this one.

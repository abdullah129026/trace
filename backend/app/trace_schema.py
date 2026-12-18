"""Trace schema v2. The single contract both language tracers must satisfy.

Snapshots are JSON-safe values with explicit truncation markers, never
silent drops: a truncated value always carries "__trace_truncated__": True
and names its type.

v2 (item 10) enriches callable/object snapshots: an instance records the
attributes its constructor stored, and a functools.partial records its
bound call arguments, both under the ADR-001 depth/preview caps. The new
snapshot keys are additive, so stored v1 payloads still validate; new
runs emit version 2 and unknown versions are rejected.
"""

import functools
import types
from typing import Any, Literal

from pydantic import BaseModel

from .config import SUPPORTED_LANGUAGES

SCHEMA_VERSION = 2

TRUNCATED_KEY = "__trace_truncated__"

_CONTAINERS = (dict, list, tuple, set, frozenset)

# Callables whose snapshot stays name-only: they carry no bound arguments
# to record. Instances (callable or not) and partials are handled below.
_NAME_ONLY = (type, types.FunctionType, types.BuiltinFunctionType, types.MethodType, types.ModuleType)


def _instance_attrs(value: Any) -> dict[str, Any] | None:
    """Stored attributes of an instance (what its constructor kept), or
    None when there is nothing honest to show. Constructor arguments that
    were transformed or discarded are not recoverable after the fact, so
    the snapshot names these as attributes, never as the original args."""
    if isinstance(value, _NAME_ONLY) or isinstance(value, functools.partial):
        return None
    attrs: dict[str, Any] = {}
    try:
        stored = getattr(value, "__dict__", None)
    except Exception:
        stored = None
    if isinstance(stored, dict):
        attrs.update(stored)
    for klass in type(value).__mro__:
        slots = klass.__dict__.get("__slots__")
        if not slots:
            continue
        for name in (slots,) if isinstance(slots, str) else slots:
            if name in ("__dict__", "__weakref__") or name in attrs:
                continue
            try:
                attrs[name] = getattr(value, name)
            except Exception:
                pass  # unset slot: nothing stored, nothing to show
    return attrs or None


def snapshot_value(
    value: Any,
    *,
    max_chars: int = 2_000,
    preview_items: int = 5,
    max_depth: int = 3,
    _depth: int = 0,
    _seen: frozenset[int] | None = None,
) -> Any:
    """Convert an arbitrary Python value into a JSON-safe snapshot.

    Primitives pass through. Containers become a summary with type, length
    and a shallow preview. Anything deeper than max_depth, or cut off by
    the preview/size caps, becomes a truncation marker that names its type.
    """
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else repr(value)
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        return {"type": "str", "value": value[:max_chars], TRUNCATED_KEY: True}

    seen = _seen or frozenset()
    # Instances and partials recurse into their stored/bound values, so
    # they share the containers' circular and depth policy (ADR-001).
    attrs = None if isinstance(value, _CONTAINERS) else _instance_attrs(value)
    if isinstance(value, _CONTAINERS) or attrs is not None or isinstance(value, functools.partial):
        if id(value) in seen:
            return {"type": type(value).__name__, TRUNCATED_KEY: True, "circular": True}
        if _depth >= max_depth:
            return {"type": type(value).__name__, TRUNCATED_KEY: True}
        seen = seen | {id(value)}

    def child(v: Any) -> Any:
        return snapshot_value(v, max_chars=max_chars, preview_items=preview_items, max_depth=max_depth, _depth=_depth + 1, _seen=seen)

    def cut(v: Any) -> bool:
        return isinstance(v, dict) and v.get(TRUNCATED_KEY) is True

    if isinstance(value, dict):
        preview = {str(k): child(v) for k, v in list(value.items())[:preview_items]}
        return {
            "type": "dict",
            "length": len(value),
            "preview": preview,
            TRUNCATED_KEY: len(value) > preview_items or any(cut(v) for v in preview.values()),
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        preview = [child(v) for v in list(value)[:preview_items]]
        return {
            "type": type(value).__name__,
            "length": len(value),
            "preview": preview,
            TRUNCATED_KEY: len(value) > preview_items or any(cut(v) for v in preview),
        }

    if attrs is not None:
        # Same summary shape as a dict container: type, count, capped
        # preview of the stored attributes.
        preview = {str(k): child(v) for k, v in list(attrs.items())[:preview_items]}
        return {
            "type": type(value).__name__,
            "length": len(attrs),
            "preview": preview,
            TRUNCATED_KEY: len(attrs) > preview_items or any(cut(v) for v in preview.values()),
        }

    if isinstance(value, functools.partial):
        # The one callable that genuinely carries call arguments.
        func_name = getattr(value.func, "__name__", None) or type(value.func).__name__
        args = [child(v) for v in value.args[:preview_items]]
        keywords = value.keywords or {}
        kwargs = {str(k): child(v) for k, v in list(keywords.items())[:preview_items]}
        return {
            "type": "partial",
            "repr": f"<partial {func_name}>",
            "args": args,
            "kwargs": kwargs,
            TRUNCATED_KEY: (
                len(value.args) > preview_items
                or len(keywords) > preview_items
                or any(cut(v) for v in args)
                or any(cut(v) for v in kwargs.values())
            ),
        }

    if callable(value) or isinstance(value, types.ModuleType):
        # repr() of a function carries a memory address, and a module's
        # carries a host filesystem path; both change per run/machine
        # and clutter the variables panel. Name it instead.
        # Plain functions and classes bind no arguments, so name-only is
        # the honest snapshot; instances and partials are handled above.
        name = getattr(value, "__name__", None)
        label = f"<{type(value).__name__} {name}>" if name else f"<{type(value).__name__}>"
        return {"type": type(value).__name__, "repr": label, TRUNCATED_KEY: False}

    text = repr(value)
    if len(text) > max_chars:
        return {"type": type(value).__name__, "repr": text[:max_chars], TRUNCATED_KEY: True}
    return {"type": type(value).__name__, "repr": text, TRUNCATED_KEY: False}


class TraceStep(BaseModel):
    i: int
    line: int
    # True when this step sits on a user-marked breakpoint line
    # (v2 item 8). Playback jumps marker to marker on these steps.
    marker: bool = False
    event: Literal["line", "call", "return", "exception"] = "line"
    stack: list[str] = []
    locals: dict[str, Any] = {}
    stdout_so_far: str = ""


class TraceResult(BaseModel):
    status: Literal["ok", "error", "truncated"]
    steps_captured: int
    truncated: bool = False
    error: str | None = None


class Trace(BaseModel):
    # Emitted version is SCHEMA_VERSION; 1 stays accepted so stored
    # v1 traces keep loading (v2 snapshot keys are additive).
    version: Literal[1, 2] = SCHEMA_VERSION
    language: str
    room_id: str
    source_lines: list[str]
    # Breakpoint marker lines the user set before the run (1-based,
    # sorted, deduped). Empty for runs without markers.
    markers: list[int] = []
    steps: list[TraceStep]
    result: TraceResult

    def model_post_init(self, __context: Any) -> None:
        if self.language not in SUPPORTED_LANGUAGES:
            raise ValueError(f"unsupported language: {self.language!r}")

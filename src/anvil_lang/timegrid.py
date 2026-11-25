"""The study time block, parsed once for every consumer (the anvil engine and anvil-motion).

    {"end": "1 s", "dt": "1 ms"}            or {"end": "1 s", "steps": 1000}
    {"segments": [{"end": "0.2 s", "dt": "0.5 ms"}, {"end": "1 s", "steps": 80}]}

`time_grid` returns one (t_end, dt) pair per segment, in seconds. What a step MEANS is the consumer's:
the engine's grid is its output grid (and the ODE integrator's largest step); anvil-motion's dt is its
physics step and has its own limits. Each consumer checks its limits with its own message; the grammar,
defaults and error texts here are shared.

Why this exists: `dt` was not a field the engine read. It was ignored without a word and every run used
the default 100 steps (exo-trial F5, 2026-11-25), while anvil-motion read the same block differently.
"""

from __future__ import annotations

from .expr import StudyError
from .units import quantity

TIME_KEYS = frozenset({"end", "steps", "dt", "segments"})
SEGMENT_KEYS = frozenset({"end", "steps", "dt"})
DEFAULT_STEPS = 100  # a single block without steps or dt
DEFAULT_SEGMENT_STEPS = 10


def _seconds(v, what: str, params) -> float:
    try:
        q = quantity(v, params)
        return float(q.to("s").magnitude)
    except Exception as e:  # noqa: BLE001 - pint raises several unrelated types
        raise StudyError(f"{what} must be a time, got {v!r} ({e})", where="time") from None


def _steps(block: dict, t0: float, t1: float, default: int, where: str, params) -> int:
    if "dt" in block:
        dt = _seconds(block["dt"], f"{where}.dt", params)
        if dt <= 0:
            raise StudyError(f"{where}.dt must be positive", where=where)
        n = int(round((t1 - t0) / dt))
        if n < 1 or abs(n * dt - (t1 - t0)) > 1e-9 * (t1 - t0) + 1e-12 * dt:
            raise StudyError(f"{where}: dt {block['dt']} does not divide the span {t1 - t0:g} s into whole "
                             "steps", where=where)
        if "steps" in block and _int(block["steps"], where) != n:
            raise StudyError(f"{where}: steps {block['steps']} and dt {block['dt']} ({n} steps) disagree; "
                             "give one", where=where)
        return n
    n = _int(block.get("steps", default), where)
    if n < 1:
        raise StudyError(f"{where}.steps must be at least 1", where=where)
    return n


def _int(v, where: str) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
        raise StudyError(f"{where}.steps must be a whole number, got {v!r}", where=where)
    return int(v)


def time_grid(block: dict, params: dict | None = None) -> list[tuple[float, float]]:
    """[(t_end, dt), ...] in seconds: one pair per segment, or one for a single block. Raises StudyError
    (shared text) for unknown keys, a missing or non-increasing end, a dt that does not divide its span,
    and steps and dt that disagree."""
    if not isinstance(block, dict):
        raise StudyError("time is an object: {end, steps or dt} or {segments: [...]}", where="time")
    bad = sorted(set(block) - TIME_KEYS)
    if bad:
        raise StudyError(f"time: unknown field(s) {', '.join(bad)}; time takes end with steps or dt, or "
                         "segments", where="time")
    if "segments" in block:
        if set(block) - {"segments"}:
            raise StudyError("time: give segments or end/steps/dt, not both", where="time")
        segs = block["segments"]
        if not isinstance(segs, list) or not segs:
            raise StudyError("time.segments is a non-empty list of {end, steps or dt}", where="time")
        out, t0 = [], 0.0
        for k, sg in enumerate(segs):
            where = f"time.segments[{k}]"
            if not isinstance(sg, dict):
                raise StudyError(f"{where} is an object {{end, steps or dt}}", where=where)
            bad = sorted(set(sg) - SEGMENT_KEYS)
            if bad:
                raise StudyError(f"{where}: unknown field(s) {', '.join(bad)}; a segment takes end with steps "
                                 "or dt", where=where)
            if "end" not in sg:
                raise StudyError(f"{where} needs end", where=where)
            t1 = _seconds(sg["end"], f"{where}.end", params)
            if t1 <= t0:
                raise StudyError(f"{where}: segment ends must increase ({t1:g} s after {t0:g} s)", where=where)
            n = _steps(sg, t0, t1, DEFAULT_SEGMENT_STEPS, where, params)
            out.append((t1, (t1 - t0) / n))
            t0 = t1
        return out
    if "end" not in block:
        raise StudyError("time needs end (a time), with steps or dt", where="time")
    t1 = _seconds(block["end"], "time.end", params)
    if t1 <= 0:
        raise StudyError("time.end must be after 0 s", where="time")
    n = _steps(block, 0.0, t1, DEFAULT_STEPS, "time", params)
    return [(t1, t1 / n)]


def grid_points(segments: list[tuple[float, float]]) -> list[float]:
    """Every grid time from 0 s, segment by segment (the end of each segment once)."""
    pts, t0 = [0.0], 0.0
    for t1, dt in segments:
        n = int(round((t1 - t0) / dt))
        pts += [t0 + (t1 - t0) * k / n for k in range(1, n + 1)]
        t0 = t1
    return pts


# The shared accept/refuse table: anvil-lang's tests run it here, and every consumer's suite runs it
# against its own entry point, so the two services cannot drift (manager-18, 2026-11-25).
CASES: list[tuple[dict, object]] = [
    ({"end": "1 s", "dt": "1 ms"}, [(1.0, 0.001)]),
    ({"end": "1 s", "steps": 1000}, [(1.0, 0.001)]),
    ({"end": "1 s", "steps": 1000, "dt": "1 ms"}, [(1.0, 0.001)]),
    ({"end": "2 s"}, [(2.0, 0.02)]),
    ({"end": "60 s", "steps": 100}, [(60.0, 0.6)]),
    ({"segments": [{"end": "0.2 s", "dt": "0.5 ms"}, {"end": "0.3 s", "dt": "0.05 ms"},
                   {"end": "1 s", "steps": 700}]}, [(0.2, 0.0005), (0.3, 0.00005), (1.0, 0.001)]),
    ({"segments": [{"end": "1 s"}]}, [(1.0, 0.1)]),
    ({"end": "1 s", "dt": "0.3 s"}, "does not divide"),
    ({"end": "1 s", "steps": 10, "dt": "1 ms"}, "disagree; give one"),
    ({"end": "1 s", "dt": "1 ms", "save_every": 10}, "unknown field(s) save_every"),
    ({"end": "1 s", "step": "1 ms"}, "unknown field(s) step"),
    ({"steps": 10}, "time needs end"),
    ({"end": "1 m"}, "must be a time"),
    ({"end": "1 s", "dt": "-1 ms"}, "must be positive"),
    ({"end": "1 s", "steps": 2.5}, "whole number"),
    ({"end": "1 s", "steps": 0}, "at least 1"),
    ({"segments": []}, "non-empty list"),
    ({"segments": [{"end": "1 s"}, {"end": "0.5 s"}]}, "must increase"),
    ({"segments": [{"end": "1 s", "dt": "1 ms", "every": 2}]}, "unknown field(s) every"),
    ({"segments": [{"end": "1 s"}], "end": "1 s"}, "not both"),
]


__all__ = ["CASES", "DEFAULT_SEGMENT_STEPS", "DEFAULT_STEPS", "SEGMENT_KEYS", "TIME_KEYS", "grid_points",
           "time_grid"]

"""Unit parsing. Everything inside the engine is SI magnitudes; pint only at the edges."""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pint

ureg = pint.UnitRegistry()
ureg.formatter.default_format = "~"
Q_ = ureg.Quantity

DIMENSIONLESS = ureg.get_dimensionality("")


class UnitError(ValueError):
    pass


# contract section 30: geometry and parameter expressions take the study math functions.
# pint's parser does arithmetic only, so each call is evaluated here (arguments parsed
# recursively, the numpy ufunc applied to the pint quantity so units carry through) and
# replaced by a temporary parameter before pint sees the string.
_FNS = {"sqrt": np.sqrt, "exp": np.exp, "log": np.log, "sin": np.sin, "cos": np.cos, "tan": np.tan,
        "atan2": np.arctan2, "abs": abs, "min": None, "max": None}
_FN_CALL = re.compile(r"\b(" + "|".join(_FNS) + r")\s*\(")


def _split_args(text: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in text:
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
            continue
        depth += ch == "("
        depth -= ch == ")"
        cur += ch
    out.append(cur)
    return [a.strip() for a in out]


def _expand_calls(s: str, params: dict, orig) -> tuple[str, dict]:
    k = 0
    while True:
        m = _FN_CALL.search(s)
        if not m:
            return s, params
        i, depth = m.end(), 1
        while i < len(s) and depth:
            depth += s[i] == "("
            depth -= s[i] == ")"
            i += 1
        if depth:
            raise UnitError(f"cannot parse quantity {orig!r}: unbalanced parentheses")
        fn = m.group(1)
        args = [quantity(a, params) for a in _split_args(s[m.end():i - 1])]
        try:
            if fn in ("min", "max"):
                base = [a.to(args[0].units) for a in args]
                v = (min if fn == "min" else max)(base, key=lambda q: q.magnitude)
            elif fn == "atan2":
                v = Q_(float(np.arctan2(args[0].magnitude, args[1].to(args[0].units).magnitude)), "radian")
            elif fn in ("sin", "cos", "tan") and args[0].dimensionless:
                v = Q_(float(_FNS[fn](args[0].to("radian").magnitude)), "")
            else:
                v = _FNS[fn](*args)
        except Exception as e:
            raise UnitError(f"cannot parse quantity {orig!r}: {fn}(): {e}") from e
        name = f"__fn{k}_{len(params)}"
        k += 1
        params[name] = v if isinstance(v, pint.Quantity) else Q_(v, "")
        s = s[:m.start()] + f"({name})" + s[i:]


_NAME = re.compile(r"(?<![A-Za-z_.])([A-Za-z_][A-Za-z0-9_]*)")


_LITERAL = re.compile(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*([A-Za-z_\u00b5\u00b0\u03a9].*)?")


def _is_unit(n: str) -> bool:
    try:
        ureg.parse_units(n)
        return True
    except Exception:  # noqa: BLE001 - not a unit
        return False


def _substitute(s: str, params: dict) -> str:
    """Replace parameter names by their exact values, `(magnitude unit)`, before pint parses the text.

    Two readings (exo-trial F8, 2026-11-25):
    - A literal, a number then a unit ("9.81 m/s**2", "2 N"): the tail is a unit. A name in it is a
      parameter only if it is not also a unit. A study with a mass `m` still writes "9.81 m/s**2" for meters.
    - An expression ("N*2", "qa/4", "2*wall + 1 mm"): the study's names win, even over units.
    pint's own substitution (parse_expression(**params)) was silently wrong: "2 N" with N = 18 gave 2 (the
    name dropped) and "N*2 N" gave 648. A scientific-notation exponent ("1e3") is never a name."""
    literal = _LITERAL.fullmatch(s) is not None

    def rep(m):
        n = m.group(1)
        if n not in params:
            return n
        if re.fullmatch(r"[eE]\d*", n) and m.start() > 0 and s[m.start() - 1].isdigit():
            return n
        if literal and _is_unit(n):
            return n
        q = params[n]
        if isinstance(q, str):  # a parameter given as text ("3 mm"), as callers may pass it
            return f"({q})"
        if not isinstance(q, pint.Quantity):
            return f"({float(q)!r})"
        return f"({float(q.magnitude)!r} {format(q.units, 'D')})" if not q.dimensionless or \
            str(q.units) not in ("", "dimensionless") else f"({float(q.magnitude)!r})"

    return _NAME.sub(rep, s)


def quantity(value: Any, params: dict[str, pint.Quantity] | None = None) -> pint.Quantity:
    """Parse '45.7 MJ/kg', {'value':..,'unit':..}, a bare number, or an expression
    over parameters such as 'nozzle_d/2 + 2 mm'."""
    if isinstance(value, pint.Quantity):
        return value
    if isinstance(value, dict):
        if "value" not in value:
            raise UnitError(f"quantity object needs 'value': {value!r}")
        return Q_(value["value"], value.get("unit", "") or "")
    if isinstance(value, (int, float)):
        return Q_(value, "")
    if not isinstance(value, str):
        raise UnitError(f"cannot read a quantity from {value!r}")
    s = value.strip()
    params = params or {}
    if _FN_CALL.search(s):
        s, params = _expand_calls(s, dict(params), value)
    if params:
        s = _substitute(s, params)
    try:
        q = ureg.parse_expression(s)
    except Exception as e:  # pint raises many types
        raise UnitError(f"cannot parse quantity {value!r}: {e}") from e
    if not isinstance(q, pint.Quantity):
        q = Q_(q, "")
    return q


def si(value: Any, params: dict[str, pint.Quantity] | None = None, expect: str | None = None) -> float:
    """SI magnitude of a quantity; `expect` is a unit whose dimension it must have."""
    q = quantity(value, params)
    if expect is not None and q.dimensionality != ureg.get_dimensionality(expect):
        raise UnitError(f"{value!r} has dimension {q.dimensionality}, expected {ureg.get_dimensionality(expect)}")
    return float(q.to_base_units().magnitude)


def si_unit(unit: str) -> pint.Unit:
    """The SI base unit with the same dimension as `unit` (degC -> K)."""
    return Q_(1, unit).to_base_units().units


def dim(unit: str):
    return ureg.get_dimensionality(unit or "")


def from_si(values, unit: str):
    """Convert SI magnitudes (scalar or array) to `unit`; handles offset units."""
    base = si_unit(unit)
    return Q_(values, base).to(unit).magnitude


def fmt_dim(d) -> str:
    s = str(d)
    return s if s else "dimensionless"

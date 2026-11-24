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
    names = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", s))
    used = {n: params[n] for n in names if n in params}
    try:
        if used:
            q = ureg.parse_expression(s, **used)
        else:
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

"""Compile a study's scalar equations into one fast per-step function (contract section 52, step 2a).

Generalised from anvil-motion's working compiler (src/anvil_motion/study.py at 144bea9), as agreed with
its owner: the provider-agnostic core lives here, and each consumer keeps its own domain symbols as a
`Provider` subclass and its own clock (the integrator).

    sys = compile(study, provider, overrides, extras=[("apply[0]", "tau"), ...])
    out = sys.fn(t, y, u)        # lists in, one list out: algebraic values, then dy/dt, then extras

Rules, all checked here at compile so no consumer has to:
- Units and dimensions: every equation's two sides, every state's initial value, and each provider
  input's unit. Values inside `fn` are plain SI floats: no pint, no dicts, no sympy at call time.
- Algebraic equations must be EXPLICIT (`q = expr`); an implicit one (`q*q = 2`) is NotSupported rather
  than silently solved differently from the engine. ODE states are `dt(q) = expr` with an initial value.
- Dependency cycles between algebraic equations are an error that names the chain (a -> b -> a).
- Parameters and constants are baked into `fn` as numbers: an override recompiles (a few ms).
- Scalars only in v1 (vector quantities: a later step).

Measured per-call cost (README): sympy.lambdify over the `math` module with common-subexpression
elimination, Python lists in and out.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import sympy as sp

from . import expr as E
from . import units as U

# lambdify backend: plain floats (faster than numpy arrays at this size: measured 0.28 vs 0.97 us per call)
_MATH = {"Max": max, "Min": min, "Abs": abs, "sign": lambda x: (x > 0) - (x < 0)}


@dataclass
class Input:
    """One per-step value a provider supplies (a joint angle, a pin's pulse width, a reactor pressure)."""
    name: str   # placeholder symbol used in the compiled expressions
    kind: str   # the provider's own category
    fn: str
    args: tuple
    unit: str   # as the provider declares it; checked and converted to SI base units at compile
    label: str  # as written in the study, for series and messages


class Provider:
    """Domain symbols, supplied each step. Subclass it and override `rewrite`, which replaces the domain's
    call syntax in a text (e.g. `angle(arm/base)`, `pin("D9").pulse`) by placeholders from `slot()`
    before sympy sees the text. The base class supplies no symbols."""

    prefix = "__in"

    def __init__(self) -> None:
        self.inputs: dict[str, Input] = {}
        self._by_key: dict[tuple, str] = {}

    def slot(self, kind: str, fn: str, args: tuple, unit: str, label: str) -> str:
        """The placeholder for one input; the same (kind, fn, args) always gets the same slot."""
        key = (kind, fn, args)
        if key not in self._by_key:
            name = f"{self.prefix}{len(self._by_key)}"
            self._by_key[key] = name
            self.inputs[name] = Input(name, kind, fn, args, unit, label)
        return self._by_key[key]

    def rewrite(self, text: str, where: str) -> str:
        return text


def si_unit(unit: str) -> str:
    """SI base-unit string for check(); dimensionless is "" (pint's "dimensionless" would read as a name)."""
    if not unit:
        return ""
    s = str(U.quantity(f"1 {unit}").to_base_units().units)
    return "" if s == "dimensionless" else s


def _si_q(v: Any, params: dict, where: str):
    try:
        q = U.quantity(v, params)
    except Exception as e:  # noqa: BLE001 - pint raises several unrelated types for bad input
        raise E.StudyError(f"{where}: cannot read {v!r} as a quantity: {e}", where=where) from None
    return q.to_base_units()


def _unit_str(q) -> str:
    s = str(q.units)
    return "" if s == "dimensionless" else s


@dataclass
class System:
    y_names: list[str]
    y0: list[float]
    y_units: list[str]
    alg_names: list[str]
    alg_units: list[str]
    inputs: list[Input]
    extra_labels: list[str]
    extra_dims: list[Any]          # dimensionality of each extra expression (the consumer checks its own)
    fn: Callable                   # fn(t, y, u) -> list: algebraic values, then dy/dt, then extras
    values: dict[str, float]       # parameters and constants, SI (baked into fn)
    pparams: dict = field(default_factory=dict)  # the same as pint quantities, for reading other fields
    warnings: list[str] = field(default_factory=list)
    symtab: dict = field(default_factory=dict)
    parse: Callable | None = None   # parse(text, where) with the provider's rewrite: for consumer glue
    dims: Callable | None = None    # dims(expr, where) -> DS

    @property
    def input_names(self) -> list[str]:
        return [i.name for i in self.inputs]

    @property
    def out_names(self) -> list[str]:
        return self.alg_names + [f"d{n}/dt" for n in self.y_names] + self.extra_labels

    def evaluate(self, t: float, y: list[float], u: list[float]) -> list[float]:
        """The algebraic unknowns, in alg_names order."""
        return list(self.fn(t, y, u)[: len(self.alg_names)])

    def rhs(self, t: float, y: list[float], u: list[float]) -> list[float]:
        """dy/dt, in y_names order. (Calling fn once and slicing is cheaper when both are needed.)"""
        na = len(self.alg_names)
        return list(self.fn(t, y, u)[na: na + len(self.y_names)])


def compile(study: dict, provider: Provider | None = None, overrides: dict | None = None,
            extras: list[tuple[str, str]] | None = None) -> System:
    """The study's parameters, constants, scalar quantities and equations as one fused function.
    `extras` are (label, expression text) pairs the consumer wants evaluated each step too (motion's
    apply forces); their dimensions are returned, and checking them against the consumer's meaning is the
    consumer's job."""
    prov = provider or Provider()
    warnings: list[str] = []
    overrides = overrides or {}
    symtab: dict[str, E.Sym] = {"t": E.Sym("t", "coord", "s")}
    values: dict[str, float] = {}
    pparams: dict = {}

    for name, p in (study.get("parameters") or {}).items():
        v = overrides.get(name, p.get("value") if isinstance(p, dict) else p)
        if isinstance(p, dict) and "unit" in p and not isinstance(v, str):
            v = f"{v} {p['unit']}"
        q = _si_q(v, pparams, f"parameter {name}")
        pparams[name] = q
        values[name] = float(q.magnitude)
        symtab[name] = E.Sym(name, "parameter", _unit_str(q), value=values[name],
                             source=p.get("source") if isinstance(p, dict) else None)
    for c in study.get("constants") or []:
        name = c["name"]
        q = _si_q(overrides.get(name, c["value"]), pparams, f"constant {name}")
        pparams[name] = q
        values[name] = float(q.magnitude)
        if not c.get("source"):
            warnings.append(f"constant {name} has no source (section 4: every physical constant carries one)")
        symtab[name] = E.Sym(name, "constant", _unit_str(q), value=values[name], source=c.get("source"))

    qty = {q["name"]: q for q in study.get("quantities") or []}
    for n, q in qty.items():
        if n in E.RESERVED or n in E.COORDS:
            raise E.StudyError(f"quantity {n!r}: a reserved name (a coordinate, an operator or a built-in)",
                               where=f"quantity {n}")
        if q.get("kind", "scalar") != "scalar":
            raise E.NotSupported(f"quantity {n}: a compiled System takes scalar quantities", where=f"quantity {n}")
        symtab[n] = E.Sym(n, "scalar", si_unit(q.get("unit", "")))

    def parse(text: str, where: str) -> E.Parsed:
        p = E.parse(prov.rewrite(text, where), where)
        for name, inp in prov.inputs.items():
            if name not in symtab:
                try:
                    u = si_unit(inp.unit)
                except Exception as e:  # noqa: BLE001 - a provider bug, reported with the input it hit
                    raise E.StudyError(f"input {inp.label}: unit {inp.unit!r} is not readable ({e})",
                                       where=where) from None
                symtab[name] = E.Sym(name, "scalar", u)
        if any(n.startswith(("__chem_", "__geo_", "__flux_")) for n in p.names) or \
                any(s.name.startswith(("__chem_", "__geo_", "__flux_")) for x in (p.lhs, p.rhs)
                    if x is not None for s in x.free_symbols):
            raise E.NotSupported(f"{where}: chemistry, geometry and field functions are not compiled into a "
                                 "System yet (anvil-lang step 2b); pass their values as parameters", where=where)
        return p

    def dims(e, where):
        return E.check(e, symtab, where)

    alg: dict[str, sp.Expr] = {}
    odes: dict[str, sp.Expr] = {}
    for eq in study.get("equations") or []:
        w = f"equation {eq.get('id')}"
        p = parse(eq["expr"], w)
        if p.rhs is None:
            raise E.StudyError(f"{w}: write it as 'name = expression' or 'dt(name) = expression'", where=w)
        lhs = p.lhs
        if isinstance(lhs, sp.Function) and type(lhs).__name__ == "dt" and isinstance(lhs.args[0], sp.Symbol):
            n, target = lhs.args[0].name, odes
        elif isinstance(lhs, sp.Symbol):
            n, target = lhs.name, alg
        else:
            raise E.NotSupported(f"{w}: the left side must be a quantity or dt(quantity), got {lhs}; an "
                                 "implicit equation is not compiled into a System", where=w)
        if n not in qty:
            raise E.StudyError(f"{w}: {n!r} is not a declared quantity", where=w)
        if n in alg or n in odes:
            raise E.StudyError(f"{w}: {n} has two equations", where=w)
        dl, dr = dims(lhs, w), dims(p.rhs, w)
        if dl.d != dr.d:
            raise E.StudyError(f"{w}: left side is [{E.fmt_dim(dl.d)}] but right side is [{E.fmt_dim(dr.d)}]",
                               where=w)
        target[n] = p.rhs
    missing = [n for n in qty if n not in alg and n not in odes]
    if missing:
        raise E.StudyError(f"quantities without an equation: {', '.join(missing)}")

    order: list[str] = []
    temp: set[str] = set()

    def visit(n: str, chain: list[str]) -> None:
        if n in order:
            return
        if n in temp:
            raise E.NotSupported("algebraic loop: " + " -> ".join(chain + [n]) +
                                 "; make one of them a state (dt(...)) or solve it by hand", where=f"equation for {n}")
        temp.add(n)
        for s in alg[n].free_symbols:
            if s.name in alg:
                visit(s.name, chain + [n])
        temp.discard(n)
        order.append(n)

    for n in alg:
        visit(n, [])

    extra_e, extra_labels, extra_dims = [], [], []
    for label, text in extras or []:
        p = parse(str(text), label)
        if p.rhs is not None:
            raise E.StudyError(f"{label}: an expression, not an equation", where=label)
        extra_e.append(p.lhs)
        extra_labels.append(label)
        extra_dims.append(dims(p.lhs, label).d)

    y_names = list(odes)
    y0, y_units = [], []
    for n in y_names:
        init = qty[n].get("initial")
        if init is None:
            raise E.StudyError(f"quantity {n} is a state (dt({n}) = ...) and needs an initial value",
                               where=f"quantity {n}")
        q = _si_q(init, pparams, f"quantity {n}.initial")
        if q.dimensionality != symtab[n].dim:
            raise E.StudyError(f"quantity {n}: initial value is [{E.fmt_dim(q.dimensionality)}] but the quantity is "
                               f"[{E.fmt_dim(symtab[n].dim)}]", where=f"quantity {n}")
        y0.append(float(q.magnitude))
        y_units.append(qty[n].get("unit", ""))

    T = sp.Symbol("t")
    ys = [sp.Symbol(n) for n in y_names]
    inputs = list(prov.inputs.values())
    us = [sp.Symbol(i.name) for i in inputs]
    const = {sp.Symbol(k): sp.Float(v) for k, v in values.items()}
    rep: dict = {}
    for n in order:
        rep[sp.Symbol(n)] = alg[n].xreplace(const).xreplace(rep)
    alg_e = [rep[sp.Symbol(n)] for n in order]
    ode_e = [odes[n].xreplace(const).xreplace(rep) for n in y_names]
    ext_e = [e.xreplace(const).xreplace(rep) for e in extra_e]
    allx = alg_e + ode_e + ext_e
    left = set().union(*[e.free_symbols for e in allx]) if allx else set()
    unknown = sorted(s.name for s in left if s not in set(ys) | set(us) | {T})
    if unknown:
        raise E.StudyError("symbols resolve nowhere: " + ", ".join(unknown) +
                           " (not a quantity, parameter, constant or provider symbol)")
    fn = sp.lambdify([T, ys, us], allx, modules=[_MATH, "math"], cse=True)
    return System(y_names, y0, y_units, order, [qty[n].get("unit", "") for n in order], inputs, extra_labels,
                  extra_dims, fn, values, pparams, warnings, symtab, parse, dims)


def eval_requirement(text: str, arrays: dict[str, Any], units: dict[str, str] | None = None) -> tuple[bool, str]:
    """Section 36 semantics over recorded series: single-argument max()/min() range over every saved step;
    final(), max_t()/min_t() as named. `text` is the provider-rewritten requirement; `arrays` maps symbol
    names to per-step arrays or scalars (SI). Parsed with sympy, never eval'd.

    A side that names none of the symbols is read as a quantity literal ("0.04 newton*m", to SI), as the
    engine's requirements do (anvil-motion-dd: it said "unknown symbols m, newton"). With `units` (symbol ->
    unit), a literal's dimension is checked against a side built from one symbol."""
    from sympy.parsing.sympy_parser import parse_expr, standard_transformations

    t = re.sub(r"\b(max|min)\((?=[^(),]*(?:\([^()]*\)[^(),]*)*\))", lambda m: f"t{m.group(1)}_(", text)
    m = re.split(r"(<=|>=|<|>)", t, maxsplit=1)
    if len(m) != 3:
        raise E.StudyError(f"requirement {text!r}: needs a comparison (<, <=, >, >=)")
    lhs, op, rhs = m
    fns = {"tmax_": sp.Function("tmax_"), "tmin_": sp.Function("tmin_"), "final": sp.Function("final"),
           "max_t": sp.Function("tmax_"), "min_t": sp.Function("tmin_"), "abs": sp.Abs, "sqrt": sp.sqrt,
           "exp": sp.exp, "pi": sp.pi, "max": sp.Max, "min": sp.Min}
    mods = [{"tmax_": np.max, "tmin_": np.min, "final": lambda x: np.asarray(x)[-1] if np.ndim(x) else x,
             "Max": np.maximum, "Min": np.minimum}, "numpy"]
    vals = []
    side_dims: list = []
    for side in (lhs, rhs):
        idents = set(re.findall(r"[A-Za-z_]\w*", side)) - set(fns)
        missing = sorted(i for i in idents if i not in arrays)
        if U._LITERAL.fullmatch(side.strip()):
            # a number then a unit is a literal whatever names it shares with the study: in "25 N*mm" the N
            # is the newton even when the study has a constant N (the F8 rule; anvil-motion-dd)
            try:
                q = U.quantity(side.strip())
            except Exception:  # noqa: BLE001 - not a quantity after all: read it as an expression below
                q = None
            if q is not None:
                vals.append(float(q.to_base_units().magnitude))
                side_dims.append(q.dimensionality)
                continue
        if missing and not (idents & set(arrays)):
            try:
                q = U.quantity(side.strip())
            except Exception as err:  # noqa: BLE001 - pint raises several unrelated types
                raise E.StudyError(f"requirement {text!r}: {side.strip()!r} is neither an expression of the "
                                   f"study's symbols (unknown: {', '.join(missing)}) nor a quantity ({err})") \
                    from None
            b_ = q.to_base_units()
            vals.append(float(b_.magnitude))
            side_dims.append(q.dimensionality)
            continue
        if missing:
            raise E.StudyError(f"requirement {text!r}: unknown symbols {', '.join(missing)}")
        one = sorted(idents & set(arrays))
        side_dims.append(U.dim(units[one[0]]) if units and len(one) == 1 and units.get(one[0]) is not None
                         else None)
        e = parse_expr(side, local_dict={**fns, **{i: sp.Symbol(i) for i in idents}},
                       transformations=standard_transformations)
        args = sorted(idents)
        f = sp.lambdify([sp.Symbol(i) for i in args], e, modules=mods)
        v = np.asarray(f(*[np.asarray(arrays[i], float) for i in args]), float)
        if v.ndim:
            raise E.StudyError(f"requirement {text!r}: {side.strip()} is a time series; wrap it in max() or min()")
        vals.append(float(v))
    if all(d is not None for d in side_dims) and side_dims[0] != side_dims[1]:
        raise E.StudyError(f"requirement {text!r}: the two sides have different dimensions "
                           f"[{U.fmt_dim(side_dims[0])}] vs [{U.fmt_dim(side_dims[1])}]")
    a, b = vals
    ok = {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    return ok, f"{a:.6g} {op} {b:.6g}: {'pass' if ok else 'fail'}"


__all__ = ["Input", "Provider", "System", "compile", "eval_requirement", "si_unit"]

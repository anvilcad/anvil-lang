"""Equation text -> sympy, plus dimension and tensor-shape checking.

The grammar is sympy syntax plus the contract operators. Operators stay as
undefined sympy functions; later passes give them meaning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import sympy as sp
from sympy.parsing.sympy_parser import parse_expr, standard_transformations

from .units import DIMENSIONLESS, dim, fmt_dim, ureg


class StudyError(Exception):
    """kind: validation | not_supported | solver | geometry | internal"""

    def __init__(self, message: str, kind: str = "validation", where: str | None = None):
        super().__init__(message)
        self.kind = kind
        self.where = where

    def to_dict(self):
        d = {"kind": self.kind, "message": str(self)}
        if self.where:
            d["where"] = self.where
        return d


class NotSupported(StudyError):
    def __init__(self, message: str, where: str | None = None):
        super().__init__(f"not supported in v0: {message}", "not_supported", where)


OPS = ("dt", "grad", "div", "laplacian", "dot", "sym_grad", "tr", "integral", "vec", "curl", "cross", "interp")
OPF = {name: sp.Function(name) for name in OPS}
IDENT = sp.Symbol("I")  # identity tensor; NOT the imaginary unit
MATH = {
    "exp": sp.exp, "log": sp.log, "ln": sp.log, "sin": sp.sin, "cos": sp.cos, "tan": sp.tan,
    "sqrt": sp.sqrt, "tanh": sp.tanh, "sinh": sp.sinh, "cosh": sp.cosh, "atan": sp.atan,
    "asin": sp.asin, "acos": sp.acos, "abs": sp.Abs, "Abs": sp.Abs, "pi": sp.pi,
    "min": sp.Min, "max": sp.Max, "erf": sp.erf, "erfc": sp.erfc,
    "sign": sp.sign,
    # step(x) / heaviside(x): 0 below 0, 1 above, 1/2 at 0; x may carry any unit (only its sign matters), the
    # result is dimensionless. For contact and impact models (trial2 #4): F = k*pen*step(pen)
    "step": lambda x: sp.Heaviside(x, sp.Rational(1, 2)),
    "heaviside": lambda x: sp.Heaviside(x, sp.Rational(1, 2)),
    # clamp(x, lo, hi) = min(max(x, lo), hi): the min/max dimension rule makes lo and hi carry x's unit
    "clamp": lambda x, lo, hi: sp.Min(sp.Max(x, lo), hi),
}
COORDS = {"x": sp.Symbol("x"), "y": sp.Symbol("y"), "z": sp.Symbol("z"), "t": sp.Symbol("t")}
NORMAL = sp.Symbol("n")  # outward unit normal, boundary expressions only
REGION_PREFIX = "__region_"
RESERVED = set(OPS) | set(MATH) | set(COORDS) | {"I", "n", "j", "inside", "volume", "area", "length", "mean",
                                                 "equilibrium_T", "equilibrium_p", "equilibrium_X", "equilibrium_gamma",
                                                 "equilibrium_M", "equilibrium_cp", "equilibrium_mu", "equilibrium_k",
                                                 "equilibrium_Pr", "flux"}
# What a user may call in an expression, for the listing (`anvil study functions`) and for the error on an
# unknown one. trial2 #4: "Max", "heaviside" and "pos" all gave "'Symbol' object is not callable", and
# nothing listed what exists.
FUNCTIONS = {
    "exp(x), log(x) = ln(x), sqrt(x)": "dimensionless argument (sqrt keeps units: sqrt(m**2) = m)",
    "sin, cos, tan, asin, acos, atan, sinh, cosh, tanh, erf, erfc": "dimensionless argument",
    "abs(x)": "|x|, keeps x's unit",
    "sign(x)": "-1, 0 or 1; dimensionless",
    "step(x), heaviside(x)": "0 below 0, 1 above, 1/2 at 0; dimensionless (contact: k*pen*step(pen))",
    "min(a, b, ...), max(a, b, ...)": "same unit for every argument (a literal 0 takes any)",
    "clamp(x, lo, hi)": "min(max(x, lo), hi); lo and hi carry x's unit",
    "max(field, region), min(field, region), mean(field, region)": "a field reduced over a region",
    "integral(expr, region)": "integral of a field expression over a region",
    "area(region), volume(part), length(region)": "geometry of the model",
    "inside(part)": "1 inside the part, 0 outside (a field)",
    "flux(field, region)": "the field's flux through a boundary region",
    "interp(x, xs, ys)": "a table: piecewise-linear in x",
    "dt(x), grad(f), div(F), laplacian(f), curl(F), dot(a, b), cross(a, b), tr(T), sym_grad(u), vec(...)":
        "operators",
    "final(x), max_t(x), min_t(x)": "requirements: the final value, the max/min over time",
}
_KNOWN_CALLS = set(OPS) | set(MATH) | {"inside", "volume", "area", "length", "mean", "flux", "final", "max_t",
                                        "min_t", "integral", "interp"}


def reserved_reason(name: str) -> str | None:
    """Why a name cannot be a quantity, definition, parameter or constant (trial2 #5)."""
    if name in COORDS:
        return f"{name!r} is a coordinate ({'time' if name == 't' else 'position'}), always available in equations"
    if name == "n":
        return "'n' is the outward unit normal in boundary expressions"
    if name == "I":
        return "'I' is the identity tensor"
    if name == "j":
        return "'j' is the imaginary unit of complex fields"
    if name in OPS or name in MATH or name in {"inside", "volume", "area", "length", "mean", "flux"}:
        return f"{name!r} is a function or operator name"
    if name.startswith("equilibrium_"):
        return f"{name!r} is a chemistry function name"
    if name in RESERVED:
        return f"{name!r} is reserved by the study language"
    return None


def reserved_names_text() -> str:
    return ("coordinates x, y, z, t; n (normal), I (identity), j (imaginary unit); function and operator names "
            "(" + ", ".join(sorted(set(OPS) | {k for k in MATH if k.islower()})) + ", inside, volume, area, length, "
            "mean, flux, equilibrium_*)")


_PY_KEYWORDS = {"lambda", "in", "is", "as", "if", "or", "and", "not", "for", "def", "del", "from", "with", "pass"}


def _sym_name(name: str) -> str:
    return name + "_" if name in _PY_KEYWORDS else name


def _replace_brackets(text: str) -> str:
    """Inline vector literals [a, b, c] (r31) -> vec(a, b, c); components are expressions."""
    out, depth = [], 0
    for ch in text:
        if ch == "[":
            out.append("vec(")
            depth += 1
        elif ch == "]":
            if depth == 0:
                raise StudyError(f"unbalanced ']' in {text!r}")
            out.append(")")
            depth -= 1
        else:
            out.append(ch)
    if depth:
        raise StudyError(f"unbalanced '[' in {text!r}")
    return "".join(out)


def _replace_integral_regions(text: str, regions: dict[str, str]) -> str:
    """integral(expr, nozzle.outer) -> integral(expr, __region_0); region names
    contain dots, which sympy would read as attribute access."""
    out = []
    i = 0
    while True:
        j = text.find("integral(", i)
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j + 9])
        k = j + 9
        depth, last_comma = 1, -1
        while k < len(text) and depth:
            c = text[k]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            elif c == "," and depth == 1:
                last_comma = k
            k += 1
        if depth or last_comma < 0:
            raise StudyError(f"integral(...) needs two arguments: {text!r}")
        inner = text[j + 9:last_comma]
        rname = text[last_comma + 1:k - 1].strip()
        key = f"{REGION_PREFIX}{len(regions)}"
        regions[key] = rname
        out.append(_replace_integral_regions(inner, regions) + ", " + key + ")")
        i = k
    return "".join(out)


_DOTTED_LAST = re.compile(r"^\s*([A-Za-z_]\w*(?:\.[A-Za-z_][\w\-]*)+)\s*$")


def _replace_extreme_regions(text: str, regions: dict[str, str]) -> str:
    """max(expr, shell.inner) / min(...): a dotted last argument is a face region, which sympy would read as
    attribute access (trial2: "'Symbol' object has no attribute 'inner'"). It becomes a region placeholder,
    as in integral(); the engine decides what the extreme is over. Runs after the chem rewrite, so the dots
    left are region names."""
    out, i = [], 0
    for m in re.finditer(r"\b(max|min)\(", text):
        if m.start() < i:
            continue
        k = m.end()
        depth, last_comma = 1, -1
        while k < len(text) and depth:
            c = text[k]
            depth += c == "("
            depth -= c == ")"
            if c == "," and depth == 1:
                last_comma = k
            k += 1
        if depth or last_comma < 0:
            continue
        mm = _DOTTED_LAST.match(text[last_comma + 1:k - 1])
        if not mm:
            continue
        key = f"{REGION_PREFIX}{len(regions)}"
        regions[key] = mm.group(1)
        out.append(text[i:m.end()])
        out.append(_replace_extreme_regions(text[m.end():last_comma], regions) + ", " + key + ")")
        i = k
    out.append(text[i:])
    return "".join(out)


EXTREME_OPS = ("__xmax", "__xmin")  # max/min of a field expression over a region, placed by the engine

GEO_FUNCS = ("volume", "area", "length")
GEO_PREFIX = "__geo_"


def _replace_geo(text: str, geo: dict[str, tuple[str, str]]) -> str:
    """volume(nozzle) / area(nozzle.tip) / length(r) -> placeholder symbols;
    evaluated from the current B-rep, so studies stay parametric."""
    def sub(m):
        key = f"{GEO_PREFIX}{len(geo)}"
        geo[key] = (m.group(1), m.group(2).strip())
        return key
    return re.sub(r"\b(volume|area|length)\(\s*([A-Za-z_][\w.\-]*)\s*\)", sub, text)


def _rewrite_mean(text: str) -> str:
    """mean(f, R) -> (integral(f, R)/integral(1, R)): both on the same mesh."""
    out, i = [], 0
    while True:
        m = re.search(r"\bmean\(", text[i:])
        if not m:
            out.append(text[i:])
            return "".join(out)
        j = i + m.start()
        out.append(text[i:j])
        k = j + 5
        depth, last = 1, -1
        while k < len(text) and depth:
            c = text[k]
            depth += c == "("
            depth -= c == ")"
            if c == "," and depth == 1:
                last = k
            k += 1
        if depth or last < 0:
            raise StudyError(f"mean(...) needs two arguments: {text!r}")
        inner = _rewrite_mean(text[j + 5:last])
        reg = text[last + 1:k - 1].strip()
        out.append(f"(integral({inner}, {reg})/integral(1, {reg}))")
        i = k


CHEM_PREFIX = "__chem_"
_CHEM_FN = re.compile(r"\b(equilibrium_T|equilibrium_p|equilibrium_X|equilibrium_gamma|equilibrium_M|equilibrium_cp|equilibrium_mu|equilibrium_k|equilibrium_Pr)\(\s*([A-Za-z_]\w*)\s*,\s*([A-Za-z]+)\s*"
                      r"(?:,\s*([A-Za-z0-9_()+\-]+)\s*)?\)")
_CHEM_DOT = re.compile(r"\b([A-Za-z_]\w*)\.(T|p|X_[A-Za-z0-9_]+)\b")


def _replace_chem(text: str, calls: dict) -> str:
    """equilibrium_*(gas, HP[, CO2]) -> placeholder symbols; reactor outputs
    gas.T / gas.p / gas.X_CO2 -> gas__T etc. (a dot would read as attribute access)."""
    def sub(mt):
        key = f"{CHEM_PREFIX}{len(calls)}"
        calls[key] = (mt.group(1), mt.group(2), mt.group(3), mt.group(4))
        return key
    text = _CHEM_FN.sub(sub, text)
    return _CHEM_DOT.sub(lambda mt: f"{mt.group(1)}__{mt.group(2)}", text)


TABLE_PREFIX = "__tab_"
_table_ids = __import__("itertools").count()


def _split_top(text: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in text:
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
            continue
        depth += ch in "(["
        depth -= ch in ")]"
        cur += ch
    out.append(cur)
    return [a.strip() for a in out]


def _table_name(raw: str, role: str) -> str:
    """Deterministic: the same table text gives the same name in every parse (validate, compile, BC
    checks and plasticity blocks each re-parse; counter-based names made each re-parse's tables
    unresolvable). Different texts give different names; equal texts mean equal values."""
    import hashlib

    return f"{TABLE_PREFIX}{role}{hashlib.sha1(raw.strip().encode()).hexdigest()[:12]}"


def _replace_interp(text: str, tables: dict) -> str:
    """interp(x, xs, ys) -> interp(x, __tab_<role><hash>, ...); the raw list texts (which may carry
    units, "[300 K, 600 K]") or constant names are kept for the study to resolve (section 34)."""
    out, i = [], 0
    while True:
        m = re.search(r"\binterp\s*\(", text[i:])
        if not m:
            out.append(text[i:])
            return "".join(out)
        a = i + m.start()
        j, depth = i + m.end(), 1
        while j < len(text) and depth:
            depth += text[j] in "(["
            depth -= text[j] in ")]"
            j += 1
        if depth:
            raise StudyError(f"unbalanced parentheses in interp(): {text!r}")
        args = _split_top(text[i + m.end():j - 1])
        if len(args) != 3:
            raise StudyError(f"interp takes (x, xs, ys), got {len(args)} arguments: {text[a:j]!r}")
        nx, ny = _table_name(args[1], "x"), _table_name(args[2], "y")
        tables[nx] = {"raw": args[1], "role": "x", "pair": ny}
        tables[ny] = {"raw": args[2], "role": "y", "pair": nx}
        out.append(text[i:a] + f"interp({_replace_interp(args[0], tables)}, {nx}, {ny})")
        i = j


INSIDE_PREFIX = "__in_"
_INSIDE = re.compile(r"\binside\(\s*([A-Za-z_][\w\-]*)\s*\)")


def inside_symbol(part: str) -> str:
    return INSIDE_PREFIX + part.replace("-", "__dash__")


def inside_part(sym: str) -> str:
    return sym[len(INSIDE_PREFIX):].replace("__dash__", "-")


FLUX_PREFIX = "__flux_"
_FLUX = re.compile(r"\bflux\(\s*([A-Za-z_]\w*)\s*,\s*([A-Za-z_][\w.\-]*)\s*\)")


def _replace_flux(text: str, fl: dict) -> str:
    def sub(m):
        key = f"{FLUX_PREFIX}{len(fl)}"
        fl[key] = (m.group(1), m.group(2))
        return key
    return _FLUX.sub(sub, text)


@dataclass
class Parsed:
    text: str
    lhs: sp.Expr
    rhs: sp.Expr | None
    names: set[str]
    regions: dict[str, str] = field(default_factory=dict)  # placeholder -> region name
    geo: dict[str, tuple[str, str]] = field(default_factory=dict)  # placeholder -> (fn, region)
    chem: dict = field(default_factory=dict)  # placeholder -> (fn, mixture, mode, species)
    flux: dict = field(default_factory=dict)  # placeholder -> (field, region)

    @property
    def residual(self):
        return self.lhs - self.rhs if self.rhs is not None else self.lhs


_NUMBER = re.compile(r"(?<![A-Za-z_0-9.])(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")


def identifiers(text: str) -> set[str]:
    """The names in an expression text, never the exponent letter of a number ("1e-9", "2.5E3"). Every place
    that lists names from text uses this, so none can take 'e' for a symbol (trial2 #3)."""
    return set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", _NUMBER.sub(" ", text)))


def parse(text: str, where: str = "") -> Parsed:
    if not isinstance(text, str) or not text.strip():
        raise StudyError("empty expression", where=where)
    regions: dict[str, str] = {}
    geo: dict[str, tuple[str, str]] = {}
    chem: dict = {}
    fl: dict = {}
    tables: dict = {}
    t = _replace_interp(text, tables)
    t = _INSIDE.sub(lambda m: inside_symbol(m.group(1)), t)
    t = _replace_geo(_rewrite_mean(_replace_flux(_replace_chem(_replace_brackets(t), chem), fl)), geo)
    t = _replace_extreme_regions(_replace_integral_regions(t, regions), regions)
    # max(f, part.face) / min(f, part.face): a dotted region name (section 50) becomes a region placeholder
    t = re.sub(r"\b(max|min)\(\s*([A-Za-z_]\w*)\s*,\s*([A-Za-z_][\w\-]*(?:\.[\w\-]+)+)\s*\)",
               lambda m: (lambda k: (regions.__setitem__(k, m.group(3)), f"{m.group(1)}({m.group(2)}, {k})")[1])(
                   f"{REGION_PREFIX}{len(regions)}"), t)
    t = t.replace("^", "**")
    for kw in _PY_KEYWORDS:
        t = re.sub(rf"\b{kw}\b", kw + "_", t)
    parts = re.split(r"(?<![<>=!])=(?!=)", t)
    if len(parts) > 2:
        raise StudyError(f"more than one '=' in {text!r}", where=where)
    # numeric literals out first: "1e-9" and "2.5E3" are numbers to sympy, but the bare identifier regex took
    # their exponent letter for a name, and the study was told "symbol 'e' resolves nowhere" (trial2 #3)
    idents = identifiers(t)
    local: dict[str, Any] = {}
    for n in idents:
        if n in OPF:
            local[n] = OPF[n]
        elif n in MATH:
            local[n] = MATH[n]
        elif n == "I":
            local[n] = IDENT
        elif n == "j":
            local[n] = sp.I  # imaginary unit (complex fields, section 25); reserved
        else:
            local[n] = sp.Symbol(n)
    try:
        exprs = [parse_expr(p, local_dict=local, transformations=standard_transformations, evaluate=True)
                 for p in parts]
    except Exception as e:
        if "not callable" in str(e):
            called = sorted(n for n in re.findall(r"([A-Za-z_][A-Za-z_0-9]*)\s*\(", t)
                            if isinstance(local.get(n), sp.Symbol) and n not in _KNOWN_CALLS)
            if called:
                near = sorted({k for k in _KNOWN_CALLS if k.lower() == called[0].lower()})
                hint = f" (did you mean {near[0]!r}?)" if near else ""
                raise StudyError(f"unknown function {called[0]!r}{hint} in {text!r}; available: "
                                 + "; ".join(FUNCTIONS), where=where) from e
        if re.search(r"(?<![A-Za-z_0-9.])(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s+[A-Za-z_]", t):
            # trial2 #2: "0 m" inside an equation is a parse error with nothing to act on
            raise StudyError(f"cannot parse {text!r}: a number followed by a unit is a value, and equations do not "
                             "contain values with units. A literal 0 takes any unit (max(x, 0)); put any other "
                             "value with a unit in a constant and use its name", where=where) from e
        raise StudyError(f"cannot parse {text!r}: {e}", where=where) from e
    names = {n for n in idents if n not in OPF and n not in MATH and n not in ("I", "j") and not n.startswith(REGION_PREFIX)}
    names = {n for n in names if not n.startswith(CHEM_PREFIX) and not n.startswith(FLUX_PREFIX)}
    names |= {f for f, _r in fl.values()}  # the equation depends on the field's solve
    pz = Parsed(text, exprs[0], exprs[1] if len(exprs) == 2 else None, names, regions, geo, chem, fl)
    pz.tables = tables
    return pz


# ------------------------------------------------------------------ symbols

@dataclass
class Sym:
    name: str
    role: str  # field | scalar | parameter | constant | material | coord | normal | region
    unit: str  # SI-dimension carrier, e.g. "K"
    shape: tuple = ()
    value: Any = None  # SI magnitude (float or np.ndarray) for known symbols
    source: str | None = None
    region: str | None = None
    space: str = "h1"  # h1 | hcurl (fields)

    @property
    def dim(self):
        return dim(self.unit)


# ------------------------------------------------------------------ dimension / shape

@dataclass
class DS:
    d: Any  # pint UnitsContainer
    shape: tuple


LEN = ureg.get_dimensionality("m")
TIME = ureg.get_dimensionality("s")


def _same(a: DS, b: DS) -> bool:
    return a.d == b.d and a.shape == b.shape


def check(e: sp.Expr, symtab: dict[str, Sym], where: str, region_dims: dict[str, int] | None = None) -> DS:
    """Dimension and shape of e. Raises StudyError naming the offending term."""
    region_dims = region_dims or {}

    def rec(e) -> DS:
        if isinstance(e, sp.Number) or e in (sp.pi, sp.E) or e == sp.I or (e.is_number and not e.free_symbols):
            return DS(DIMENSIONLESS, ())
        if e == IDENT:
            return DS(DIMENSIONLESS, (3, 3))
        if isinstance(e, sp.Symbol):
            n = e.name
            if n.startswith(REGION_PREFIX):
                raise StudyError(f"region used outside integral() in {where}", where=where)
            if n == "n":
                return DS(DIMENSIONLESS, (3,))
            if n in COORDS:
                return DS(TIME if n == "t" else LEN, ())
            s = symtab.get(n.rstrip("_") if n.rstrip("_") in symtab and n not in symtab else n)
            if s is None:
                raise StudyError(f"symbol {n!r} resolves nowhere (not a quantity, parameter, constant or material property)", where=where)
            return DS(s.dim, s.shape)
        if isinstance(e, sp.Add):
            ds = [(a, rec(a)) for a in e.args]
            a0, d0 = ds[0]
            for a, d in ds[1:]:
                if d.shape != d0.shape:
                    raise StudyError(f"adding a {_shape_name(d0.shape)} and a {_shape_name(d.shape)}: {a0} + {a}", where=where)
                if d.d != d0.d:
                    raise StudyError(
                        f"dimension mismatch: {a0} is [{fmt_dim(d0.d)}] but {a} is [{fmt_dim(d.d)}]", where=where)
            return d0
        if isinstance(e, sp.Mul):
            d = DIMENSIONLESS
            shape: tuple = ()
            for a in e.args:
                r = rec(a)
                d = d * r.d
                if r.shape:
                    if shape:
                        raise StudyError(f"product of two non-scalars in {e}; use dot()", where=where)
                    shape = r.shape
            return DS(d, shape)
        if isinstance(e, sp.Pow):
            b = rec(e.base)
            ex = rec(e.exp)
            if b.shape or ex.shape:
                raise StudyError(f"power of a non-scalar: {e}", where=where)
            if ex.d != DIMENSIONLESS:
                raise StudyError(f"exponent must be dimensionless: {e}", where=where)
            if b.d == DIMENSIONLESS:
                return DS(DIMENSIONLESS, ())
            if not e.exp.is_number:
                raise StudyError(f"dimensional base raised to a symbolic power: {e}", where=where)
            return DS(b.d ** float(e.exp), ())
        if isinstance(e, sp.Function):
            name = type(e).__name__
            if name == "Abs":
                # |x| keeps x's dimension (a stall check is max(abs(tau)) < tau_stall); scalars only
                r = rec(e.args[0])
                if r.shape:
                    raise StudyError(f"abs() of a {_shape_name(r.shape)}; use a norm: {e}", where=where)
                return r
            if name in ("sign", "Heaviside"):
                r = rec(e.args[0])
                if r.shape:
                    raise StudyError(f"{'step' if name == 'Heaviside' else 'sign'}() of a "
                                     f"{_shape_name(r.shape)}: {e}", where=where)
                return DS(DIMENSIONLESS, ())
            if name == "dt":
                r = rec(e.args[0])
                return DS(r.d / TIME, r.shape)
            if name == "grad":
                r = rec(e.args[0])
                if len(r.shape) > 1:
                    raise StudyError(f"grad of a tensor: {e}", where=where)
                return DS(r.d / LEN, r.shape + (3,))
            if name == "sym_grad":
                r = rec(e.args[0])
                if r.shape != (3,):
                    raise StudyError(f"sym_grad needs a vector: {e}", where=where)
                return DS(r.d / LEN, (3, 3))
            if name == "div":
                r = rec(e.args[0])
                if not r.shape:
                    raise StudyError(f"div of a scalar: {e}", where=where)
                return DS(r.d / LEN, r.shape[:-1])
            if name == "laplacian":
                r = rec(e.args[0])
                return DS(r.d / LEN ** 2, r.shape)
            if name == "dot":
                if len(e.args) != 2:
                    raise StudyError(f"dot takes two arguments: {e}", where=where)
                a, b = rec(e.args[0]), rec(e.args[1])
                if not a.shape or not b.shape:
                    raise StudyError(f"dot of a scalar: {e}", where=where)
                return DS(a.d * b.d, a.shape[:-1] + b.shape[1:])
            if name == "interp":
                if len(e.args) != 3:
                    raise StudyError(f"interp takes (x, xs, ys): {e}", where=where)
                x, tx, ty = rec(e.args[0]), rec(e.args[1]), rec(e.args[2])
                if x.shape != ():
                    raise StudyError(f"interp() needs a scalar x: {e}", where=where)
                if len(tx.shape) != 1 or tx.shape != ty.shape:
                    raise StudyError(f"interp() tables must be lists of equal length: {e}", where=where)
                if x.d != tx.d:
                    raise StudyError(f"interp(): x is [{fmt_dim(x.d)}] but the xs are [{fmt_dim(tx.d)}]", where=where)
                return DS(ty.d, ())
            if name == "curl":
                r = rec(e.args[0])
                if r.shape != (3,):
                    raise StudyError(f"curl needs a vector: {e}", where=where)
                return DS(r.d / LEN, (3,))
            if name == "cross":
                if len(e.args) != 2:
                    raise StudyError(f"cross takes two arguments: {e}", where=where)
                a, b = rec(e.args[0]), rec(e.args[1])
                if a.shape != (3,) or b.shape != (3,):
                    raise StudyError(f"cross needs two vectors: {e}", where=where)
                return DS(a.d * b.d, (3,))
            if name == "vec":
                if len(e.args) != 3:
                    raise StudyError(f"a vector literal has 3 components: {e}", where=where)
                cs = [rec(a) for a in e.args]
                nz = [c for a, c in zip(e.args, cs) if a != 0]
                for c in cs:
                    if c.shape:
                        raise StudyError(f"vector components must be scalars: {e}", where=where)
                for c in nz[1:]:
                    if c.d != nz[0].d:
                        raise StudyError(f"vector components have different dimensions: {e}", where=where)
                return DS(nz[0].d if nz else DIMENSIONLESS, (3,))
            if name == "tr":
                r = rec(e.args[0])
                if r.shape != (3, 3):
                    raise StudyError(f"tr needs a tensor: {e}", where=where)
                return DS(r.d, ())
            if name in EXTREME_OPS:
                # max/min over a region of a field expression (the engine's rewrite of max(expr, region)):
                # the unit of the expression; scalars only, the extreme of a vector is ambiguous
                r = rec(e.args[0])
                if r.shape:
                    raise StudyError(f"max/min over a region needs a scalar expression, got shape {r.shape} in "
                                     f"{e.args[0]}; take a component, dot(), or a norm first", where=where)
                return DS(r.d, ())
            if name == "integral":
                r = rec(e.args[0])
                key = e.args[1].name if isinstance(e.args[1], sp.Symbol) else None
                nd = region_dims.get(key, 3)
                return DS(r.d * LEN ** nd, r.shape)
            # elementary functions
            for a in e.args:
                r = rec(a)
                if r.d != DIMENSIONLESS or r.shape:
                    raise StudyError(f"{name}() needs a dimensionless scalar argument, got [{fmt_dim(r.d)}] in {e}", where=where)
            return DS(DIMENSIONLESS, ())
        if isinstance(e, (sp.Min, sp.Max)):
            # a literal zero has every dimension (0 W = 0 m = 0): sympy turns max(P, 0*P) into Max(0, P), and
            # the zero must not make it "mismatched" (exo-trial F9). Only zero: max(P, 1) stays an error.
            args = [a for a in e.args if not (a.is_number and a == 0)] or list(e.args)
            ds = [rec(a) for a in args]
            for d in ds[1:]:
                if not _same(d, ds[0]):
                    others = ", ".join(f"[{fmt_dim(d_.d)}]" for d_ in ds)
                    raise StudyError(f"min/max of mismatched dimensions: {e} has arguments {others}; give every "
                                     "argument the same unit (a literal 0 takes any unit)", where=where)
            return ds[0]
        raise StudyError(f"unsupported expression node {type(e).__name__}: {e}", where=where)

    return rec(e)


def _shape_name(s: tuple) -> str:
    return {(): "scalar", (3,): "vector", (3, 3): "tensor"}.get(s, f"shape {s}")


def find_ops(e: sp.Expr, name: str) -> list[sp.Expr]:
    return [a for a in sp.preorder_traversal(e) if isinstance(a, sp.Function) and type(a).__name__ == name]


def free_names(e: sp.Expr) -> set[str]:
    return {s.name for s in e.free_symbols}


def as_array(v) -> np.ndarray:
    a = np.empty(np.shape(v), dtype=object)
    if a.shape == ():
        a[()] = v
    else:
        for idx in np.ndindex(a.shape):
            a[idx] = v[idx]
    return a

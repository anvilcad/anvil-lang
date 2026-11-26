"""Symbol resolution shared by the anvil engine and compiled systems (contract section 52, step 2b).

Moved from the engine's StudyRun (anvil engine study.py at 557dc11) with unchanged behaviour: reading
parameter and constant values (scalars and vectors, in SI), declared ranges (section 21), constants
looked up in the materials database or Cantera (`materials:<id>#<prop>[@row]`, `species:...`), the
predefined unit vectors, project parameters, and the reserved `j`. The engine's FEM-specific symbols
(fields with regions and spaces, plasticity/topology outputs, mixtures, geometry, fluxes) stay with it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .expr import RESERVED, StudyError, Sym
from .units import DIMENSIONLESS, Q_, dim, fmt_dim, quantity, si_unit, ureg


@dataclass
class Issues:
    """Validation findings: errors stop a solve, warnings are reported with it."""
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def err(self, where, message, kind="validation", hint=None):
        d = {"where": where, "kind": kind, "message": message}
        if hint:
            d["hint"] = hint
        self.errors.append(d)

    def warn(self, where, message):
        if any(w["message"] == message for w in self.warnings):
            return  # the same material row warns once, not once per equation
        self.warnings.append({"where": where, "message": message})

    def add(self, e: StudyError, where):
        self.err(e.where or where, str(e), e.kind)


def vector_value(v) -> tuple[np.ndarray, str] | None:
    """'[0, 0, 1] m/s' or {'value':[...], 'unit':..} -> (SI array, si unit)."""
    if isinstance(v, dict) and isinstance(v.get("value"), (list, tuple)):
        u = v.get("unit", "")
        arr = np.array([Q_(float(c), u).to_base_units().magnitude for c in v["value"]])
        return arr, str(si_unit(u)) if u else ""
    if isinstance(v, str) and v.strip().startswith("["):
        j = v.index("]")
        comps = [float(c) for c in v[1:j].split(",")]
        u = v[j + 1:].strip()
        arr = np.array([Q_(c, u).to_base_units().magnitude for c in comps])
        return arr, str(si_unit(u)) if u else ""
    return None


def si_value(v, pparams) -> tuple[Any, str]:
    vec = vector_value(v)
    if vec is not None:
        return vec
    q = quantity(v, pparams)
    b = q.to_base_units()
    return float(b.magnitude), str(b.units)


def unit_for(d) -> str:
    """An SI unit string for a dimensionality (for checking only)."""
    base = {"[length]": "m", "[mass]": "kg", "[time]": "s", "[temperature]": "K", "[current]": "A",
            "[substance]": "mol", "[luminosity]": "cd"}
    parts = [f"{base[k]}**{v:g}" for k, v in dict(d).items() if k in base]
    return "*".join(parts) if parts else ""


def check_range(issues: Issues, where, rng, val, unit, pp) -> None:
    """Section 21: a declared estimate range; checked, never used by the solve."""
    if not (isinstance(rng, list) and len(rng) == 2):
        issues.err(where, "range must be [low, high]")
        return
    try:
        lo, hi = (quantity(b_, pp) for b_ in rng)
    except Exception as err:  # noqa: BLE001 - pint raises several unrelated types
        issues.err(where, f"range bound does not parse: {err}")
        return
    want = dim(unit) if unit else DIMENSIONLESS
    for b_ in (lo, hi):
        if b_.dimensionality != want:
            issues.err(where, f"range bound {b_} has dimension [{fmt_dim(b_.dimensionality)}], "
                              f"the value has [{fmt_dim(want)}]")
            return
    a, b2 = float(lo.to_base_units().magnitude), float(hi.to_base_units().magnitude)
    if a > b2:
        issues.err(where, "range low is above high")
    elif np.ndim(val) == 0 and not (a <= float(val) <= b2):
        issues.warn(where, f"value lies outside its declared range {rng}")


def warn_rows(db, issues: Issues, warned: set, mid: str, prop: str, rec: dict, where: str) -> None:
    """Section 17: a property with several rows resolves to one; say which (once per mid#prop)."""
    rows = db.prop_rows(mid, prop)
    if len(rows) <= 1:
        return
    key = (mid, prop)
    if key in warned:
        return
    warned.add(key)
    others = [f"@{r['row_id']}: {r['value']} {r['unit']} {r['conditions'] or ''}".strip()
              for r in rows if r["row_id"] != rec.get("row_id")]
    issues.warn(where, f"{mid}#{prop} has {len(rows)} rows; used row {rec.get('row_id')} "
                       f"({rec['value']} {rec['unit']}, {rec['conditions'] or 'no conditions'}, "
                       f"{rec['added_by']}). Others: {'; '.join(others)}. Pin one with a constant "
                       f"sourced materials:{mid}#{prop}@<row_id>.")


def lookup_source(db, src: str, conditions: dict | None, issues: Issues, warned: set):
    """A constant's value from `materials:<id>#<prop>[@row]` (or `species:...` through the database)."""
    ref = src.removeprefix("materials:")
    if "#" not in ref:
        raise StudyError(f"source {src!r} must be <material>#<property>")
    mid, prop = ref.split("#", 1)
    row_id = None
    if "@" in prop:
        prop, rid = prop.split("@", 1)
        try:
            row_id = int(rid)
        except ValueError as e:
            raise StudyError(f"row id in {src!r} must be an integer") from e
    if db is None:
        raise StudyError(f"source {src!r} needs the materials database, which this context does not have")
    try:
        rec = db.prop(mid, prop, row_id, conditions)
    except LookupError as e:
        raise StudyError(str(e)) from e
    if rec is None:
        raise StudyError(f"materials database has no {prop!r} for {mid!r}"
                         + (f" with row id {row_id}" if row_id is not None else ""))
    if row_id is None:
        warn_rows(db, issues, warned, mid, prop, rec, f"constants ({src})")
    q = Q_(rec["value"], rec["unit"] or "").to_base_units()
    return float(q.magnitude), str(q.units)


def unit_name(n: str) -> str | None:
    """The unit pint would read `n` as, by its long name (newton for N, quectoyear for qa), or None."""
    if not isinstance(n, str) or not n:
        return None
    try:
        u = ureg.parse_units(n)
    except Exception:  # noqa: BLE001 - not a unit
        return None
    return None if u == ureg.dimensionless else format(u, "D")


def _value_texts(study: dict) -> list[str]:
    """Every text in the study that is read as a quantity: parameter, constant and range values, quantity
    initials, requirement sides."""
    out: list[str] = []

    def add(v):
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for k in ("value", "unit"):
                if isinstance(v.get(k), str):
                    out.append(v[k])
            for r in v.get("range") or []:
                add(r)
    for v in (study.get("parameters") or {}).values():
        add(v)
    for c in study.get("constants", []) or []:
        if isinstance(c, dict):
            add(c.get("value"))
            for r in c.get("range") or []:
                add(r)
    for q in study.get("quantities", []) or []:
        if isinstance(q, dict):
            add(q.get("initial"))
    for r in study.get("requirements", []) or []:
        if isinstance(r, dict):
            add(r.get("expr"))
    return out


def unit_name_warnings(study: dict, issues: Issues) -> None:
    """Warn for a declared name that is also a unit only where it is read as one: after a number in one of
    the study's value texts ("2 N"). Declaring the name alone is fine: u (displacement) is the atomic mass
    unit to pint, and a warning on every elastic study was noise (exo-trial M31, 2026-11-25)."""
    names = [(f"parameters.{n}", n) for n in (study.get("parameters") or {})]
    names += [(f"constants.{c.get('name')}", c.get("name")) for c in study.get("constants", []) or []
              if isinstance(c, dict)]
    names += [(f"quantities.{q.get('name')}", q.get("name")) for q in study.get("quantities", []) or []
              if isinstance(q, dict)]
    texts = _value_texts(study)
    for where, n in names:
        u = unit_name(n)
        if u and any(re.search(rf"(\d|\.)\s*{re.escape(n)}(?![A-Za-z0-9_])", t) for t in texts):
            issues.warn(where, f"{n!r} is also the unit {u}. In this study's equations {n} means your "
                               f"{where.split('.')[0][:-1]}; in a value after a number (\"2 {n}\") it is still "
                               f"the {u}. Equations never name units (a mistyped name would silently become one): "
                               "a literal 0 takes any unit (max(x, 0)), and any other value with a unit goes in a "
                               "constant")


def declare_values(study: dict, pp: dict, issues: Issues, taken: set, db=None, warned: set | None = None,
                   between=None) -> dict[str, Sym]:
    """Parameters, constants, the predefined unit vectors and project parameters, in the engine's order:
    names already `taken` (quantities) win; parameters before constants; the unit vectors and project
    parameters only fill names still free. `between(base)` runs after constants and before the unit
    vectors (the engine's mixtures). Returns name -> Sym, SI values."""
    base: dict[str, Sym] = {}
    warned = warned if warned is not None else set()
    # The study's own parameters and constants, as quantities, for reading later values: a study's names
    # win over unit names (exo-trial F8: a constant N = 18 used in another constant's value was read as the
    # newton). Earlier declarations only, in document order.
    own: dict = {}
    unit_name_warnings(study, issues)

    def free(n):
        return n not in taken and n not in base

    def scope():
        return {**pp, **own}

    def remember(n, val, u):
        if np.ndim(val) == 0:
            try:
                own[n] = Q_(float(val), u or "")
            except Exception as err:  # noqa: BLE001 - pint raises several unrelated types
                issues.warn(n, f"{n} cannot be used inside other values ({err}); a later value naming it "
                               "would not see it")

    for n, _v in list((study.get("parameters") or {}).items()) + [(c.get("name"), None)
                                                                  for c in study.get("constants", [])]:
        if n == "j":
            issues.err(f"parameters.{n}", "'j' is reserved: it is the imaginary unit of complex fields")
    for n, v in (study.get("parameters") or {}).items():
        if not free(n) or n == "j":
            continue  # quantities first
        try:
            val, u = si_value(v, scope())
        except Exception as e:  # noqa: BLE001 - reported, with the value that failed
            issues.err(f"parameters.{n}", f"cannot read {v!r}: {e}")
            continue
        base[n] = Sym(n, "parameter", u, np.shape(val), val)
        if isinstance(v, dict) and "range" in v:
            check_range(issues, f"parameters.{n}", v["range"], val, u, scope())
        remember(n, val, u)
    for c in study.get("constants", []):
        n = c.get("name")
        where = f"constants.{n}"
        if not n or not free(n) or n == "j":
            continue
        src = c.get("source")
        try:
            if "value" in c:
                val, u = si_value(c["value"], scope())
            elif src and src.startswith(("materials:", "species:")):
                val, u = lookup_source(db, src, study.get("conditions"), issues, warned)
            else:
                issues.err(where, "constant needs a value or a materials:<id>#<prop> source")
                continue
        except StudyError as e:
            issues.add(e, where)
            continue
        except Exception as e:  # noqa: BLE001
            issues.err(where, f"cannot read {c.get('value')!r}: {e}")
            continue
        if not src:
            issues.warn(where, f"constant {n!r} has no source; every physical value should carry one")
        if "range" in c:
            check_range(issues, where, c["range"], val, u, scope())
        base[n] = Sym(n, "constant", u, np.shape(val), val, source=src)
        remember(n, val, u)
    if between is not None:
        between(base)
    for k, n in enumerate(("e_x", "e_y", "e_z")):  # r31: predefined unit vectors (a study may redefine them)
        if free(n) and n not in pp:
            vec = np.zeros(3)
            vec[k] = 1.0
            base[n] = Sym(n, "parameter", "", (3,), vec, source="predefined unit vector")
    for n, q in pp.items():
        if free(n) and n not in RESERVED:
            b = q.to_base_units()
            base[n] = Sym(n, "parameter", str(b.units), (), float(b.magnitude), source="project parameter")
    return base


__all__ = ["Issues", "check_range", "declare_values", "lookup_source", "si_value", "unit_for", "unit_name",
           "unit_name_warnings", "vector_value", "warn_rows"]

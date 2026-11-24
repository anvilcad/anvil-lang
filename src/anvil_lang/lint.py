"""Offline lint of an anvil study: what can be checked without the engine.

Checked here: every expression parses; parameter and constant values are
readable quantities; every name is declared (a quantity, parameter, constant
or definition), is a material property (resolved per part by the engine) or
is reserved; and, where every symbol of an equation is declared with a unit,
both sides have the same dimension.

Not checked here (needs the engine): material values, geometry functions
(area, volume, inside), field reductions, boundary-region resolution. Those
names are reported as info, never as errors, so the lint has no false alarms
on studies the engine accepts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import expr as E
from . import units as U
from .materials import SEED

# placeholders the parser substitutes for domain functions (resolved by the engine or another consumer)
_PLACEHOLDER_PREFIXES = ("__geo_", "__flux_", "__chem_", "__region_", "__int", "__table_", "__interp")
MATERIAL_PROPS = frozenset(row[3] for row in SEED)


class LintError(Exception):
    """The study file itself is unusable (not an object, no equations list)."""


@dataclass(frozen=True)
class Finding:
    level: str  # error | warning | info
    where: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"level": self.level, "where": self.where, "message": self.message}


def _value_unit(v: Any) -> tuple[str | None, str | None]:
    """(SI unit string, error) of a parameter/constant value."""
    raw = v.get("value") if isinstance(v, dict) and "value" in v else v
    unit = v.get("unit") if isinstance(v, dict) else None
    try:
        if isinstance(raw, (list, tuple)):
            q = U.quantity(f"1 {unit}" if unit else "1")
        elif unit is not None and isinstance(raw, (int, float)):
            q = U.quantity(f"{raw} {unit}" if unit else str(raw))
        else:
            q = U.quantity(raw)
        return str(q.to_base_units().units), None
    except Exception as exc:  # noqa: BLE001 - pint raises several unrelated types for bad input
        return None, f"cannot read {v!r} as a quantity ({exc})"


# unit vectors the engine predefines (study.py: "predefined unit vector")
PREDEFINED = {"e_x": (3,), "e_y": (3,), "e_z": (3,)}


def lint(study: dict, project: dict | None = None) -> list[Finding]:
    """Findings for a study; `project` (the .anvil.json document) supplies project parameters, without
    which an undeclared name may be one, so it is a warning rather than an error."""
    if not isinstance(study, dict) or not isinstance(study.get("equations"), list):
        raise LintError("a study is a JSON object with an 'equations' list")
    out: list[Finding] = []
    syms: dict[str, E.Sym] = {n: E.Sym(n, "parameter", "", sh) for n, sh in PREDEFINED.items()}
    if project is not None:
        for name, v in (project.get("parameters") or {}).items():
            su, err = _value_unit(v)
            if err:
                out.append(Finding("error", f"project.parameters.{name}", err))
            else:
                syms[name] = E.Sym(name, "parameter", su or "")
    # names a constitutive block defines (plasticity/topology: the stress, and its output fields)
    block_names: set[str] = set()
    for eq in study.get("equations", []):
        for key in ("plasticity", "topology"):
            blk = eq.get(key) if isinstance(eq, dict) else None
            if isinstance(blk, dict):
                if blk.get("stress"):
                    block_names.add(str(blk["stress"]))
                block_names |= {str(v) for v in (blk.get("outputs") or {}).values()}
    def reserved(name: object, where: str) -> bool:
        """The engine rejects these at validate; a quantity called y would silently be the coordinate."""
        if isinstance(name, str) and (name in E.RESERVED or name in E.COORDS or name == "j"):
            out.append(Finding("error", where, f"{name!r} is reserved (a coordinate, an operator or a "
                                               "built-in name); pick another name"))
            return True
        return False

    for k, q in enumerate(study.get("quantities") or []):
        name, unit = q.get("name"), q.get("unit", "")
        if reserved(name, f"quantities[{k}]"):
            continue
        try:
            su = str(U.quantity(f"1 {unit}" if unit else "1").to_base_units().units)
        except Exception as exc:  # noqa: BLE001 - pint, as above
            out.append(Finding("error", f"quantities[{k}]", f"unit {unit!r} is not readable ({exc})"))
            continue
        shape = (3,) if q.get("shape") == "vector" else ()
        syms[name] = E.Sym(name, "field" if q.get("kind") == "field" else "scalar", su, shape)
    for name, v in (study.get("parameters") or {}).items():
        if reserved(name, f"parameters.{name}"):
            continue
        su, err = _value_unit(v)
        if err:
            out.append(Finding("error", f"parameters.{name}", err))
        else:
            syms[name] = E.Sym(name, "parameter", su or "")
    looked_up: set[str] = set()
    for k, c in enumerate(study.get("constants") or []):
        if c.get("value") is None and isinstance(c.get("source"), str):
            # a lookup ("species:CO2#h_mole", a material row): the engine fetches value and unit
            looked_up.add(str(c.get("name")))
            continue
        su, err = _value_unit(c)
        if err:
            out.append(Finding("error", f"constants[{k}]", err))
        else:
            syms[c.get("name", f"constants[{k}]")] = E.Sym(c.get("name", ""), "constant", su or "")
    definitions = {d.get("name"): d for d in (study.get("definitions") or [])}

    def free(p: E.Parsed) -> set[str]:
        out_ = set(p.names)
        for ex in (p.lhs, p.rhs):
            if ex is not None:
                out_ |= {x.name for x in ex.free_symbols}
        return out_

    def is_placeholder(n: str) -> bool:
        return n.startswith(_PLACEHOLDER_PREFIXES) or n.startswith(E.INSIDE_PREFIX)

    def names_of(p: E.Parsed) -> set[str]:
        return {n for n in free(p) if not is_placeholder(n)}

    def classify(where: str, names: set[str]) -> tuple[set[str], set[str]]:
        """(unresolved, needs-the-engine) names; errors and infos appended."""
        bad, engine = set(), set()
        for n in sorted(names):
            if n in looked_up:
                engine.add(n)
                continue
            if n in syms or n in definitions or n in E.RESERVED or n in E.COORDS or n in block_names:
                continue
            if n in MATERIAL_PROPS:
                engine.add(n)
                out.append(Finding("info", where, f"{n!r} is a material property: the engine resolves it "
                                                  "per part from the materials database"))
            elif project is None:
                engine.add(n)
                out.append(Finding("warning", where, f"{n!r} is not declared in the study; if it is a project "
                                                     "parameter, pass --project to check it"))
            else:
                bad.add(n)
                out.append(Finding("error", where, f"{n!r} is not a quantity, parameter, constant, "
                                                   "definition, project parameter or material property"))
        return bad, engine

    for name, d in definitions.items():
        where = f"definitions.{name}"
        try:
            classify(where, names_of(E.parse(str(d.get("expr", "")), where)))
        except E.StudyError as exc:
            out.append(Finding("error", where, f"does not parse: {exc}"))
    for k, eq in enumerate(study["equations"]):
        where = f"equations.{eq.get('id', k)}"
        try:
            p = E.parse(str(eq.get("expr", "")), where)
        except E.StudyError as exc:
            out.append(Finding("error", where, f"does not parse: {exc}"))
            continue
        names = names_of(p)
        bad, engine = classify(where, names)
        placeholders = {n for n in free(p) if is_placeholder(n)}
        uses_defs = names & (set(definitions) | block_names)
        integrals = bool(E.find_ops(p.residual, "integral")) if hasattr(E, "find_ops") else "integral(" in str(eq.get("expr"))
        if bad or engine or placeholders or uses_defs or integrals or eq.get("kind") == "pde":
            if integrals and not (engine or placeholders or uses_defs):
                engine.add("integral() (needs the region's dimension)")
            why = ("a PDE (operators need the mesh's region dimensions)" if eq.get("kind") == "pde" else
                   "it uses " + ", ".join(sorted(engine | uses_defs | ({"a geometry or field function"}
                                                                       if placeholders else set()))))
            if not bad:
                out.append(Finding("info", where, f"dimension check left to the engine: {why}"))
            continue
        try:
            if p.rhs is None:
                E.check(p.lhs, syms, where)
            else:
                dl, dr = E.check(p.lhs, syms, where), E.check(p.rhs, syms, where)
                zero = (p.lhs == 0) or (p.rhs == 0)
                if not zero and dl.d != dr.d:
                    out.append(Finding("error", where, f"the two sides differ in dimension: "
                                                       f"{U.fmt_dim(dl.d)} vs {U.fmt_dim(dr.d)}"))
        except E.StudyError as exc:
            out.append(Finding("error", where, str(exc)))
        except Exception as exc:  # noqa: BLE001 - an engine-only construct the offline table cannot type
            out.append(Finding("info", where, f"dimension check left to the engine ({type(exc).__name__})"))
    for k, b in enumerate(study.get("boundary_conditions") or []):
        where = f"boundary_conditions[{k}]"
        text = b.get("expr")
        if not isinstance(text, str) or text.strip().startswith("["):
            continue  # vector literals and missing values: the engine checks them against the field
        try:
            classify(where, names_of(E.parse(text, where)))
        except E.StudyError as exc:
            out.append(Finding("error", where, f"does not parse: {exc}"))
    return out


__all__ = ["MATERIAL_PROPS", "Finding", "LintError", "lint"]

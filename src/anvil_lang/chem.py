"""Chemistry through Cantera: mixture quantities, equilibrium functions, reactors.

Cantera is used like the materials database: a library of data and
kinetics, not a domain module. Nothing here knows about torches or flames.

Two quirks of the Cantera 3.2.0 wheel on CPython 3.14 / numpy 2.5 are worked
around here, so do not "clean them up":
- `import cantera` as the very first extension import segfaults; importing
  ruamel.yaml (any module, really) first avoids it.
- `gas["CO2"]` raises numpy's resize refcheck; index X by species_index.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

import ruamel.yaml  # noqa: F401  (must precede cantera, see above)
import cantera as ct

from .expr import StudyError
from .units import quantity

MODES = ("HP", "TP", "UV", "SP")


def bundled_mechanisms() -> list[str]:
    d = os.path.join(os.path.dirname(ct.__file__), "data")
    return sorted(f for f in os.listdir(d) if f.endswith(".yaml"))


@dataclass
class Mixture:
    name: str
    mechanism: str
    composition: dict[str, float]  # canonical species name -> amount
    basis: str
    T: float
    p: float
    path: str = ""  # the file loaded (a user mechanism or a bundled name); mechanism is what the study wrote
    meta: dict | None = None  # mechanisms.resolve metadata: source, licence, sha256 (contract section 28)

    def solution(self) -> ct.Solution:
        load_phase(self.path or self.mechanism)  # validation-grade error for species-only files
        g = ct.Solution(self.path or self.mechanism)
        comp = ", ".join(f"{k}:{v}" for k, v in self.composition.items())
        if self.basis == "mass":
            g.TPY = self.T, self.p, comp
        else:
            g.TPX = self.T, self.p, comp
        return g


_solutions: dict[str, ct.Solution] = {}


def load_phase(mech: str) -> ct.Solution:
    """A mechanism file as a gas phase, or a validation error saying why not."""
    if mech not in _solutions:
        try:
            _solutions[mech] = ct.Solution(mech)
        except Exception as err:
            msg = str(err).strip().splitlines()
            raise StudyError(
                f"{mech} cannot be used as a mixture mechanism: it defines no usable gas phase "
                f"(Cantera: {msg[-1] if msg else type(err).__name__}). Files such as nasa_gas.yaml hold species "
                f"thermo only (no phase, reactions or transport): use them for species:<name> lookups, not as a "
                f"flame mechanism") from err
    return _solutions[mech]


def forget(path: str):
    """Drop a cached phase (a user mechanism file was replaced or deleted)."""
    _solutions.pop(path, None)


def _species_names(mech: str) -> list[str]:
    return load_phase(mech).species_names


def resolve_species(mech: str, name: str) -> str:
    """Exact name, else a unique case-insensitive match; ambiguous or unknown fails."""
    names = _species_names(mech)
    if name in names:
        return name
    ci = [n for n in names if n.lower() == name.lower()]
    if len(ci) == 1:
        return ci[0]
    if len(ci) > 1:
        raise StudyError(f"species {name!r} is ambiguous in {mech}: {ci}")
    import difflib

    near = [n for n in names if name.lower() in n.lower()][:8] or \
        difflib.get_close_matches(name.upper(), [n.upper() for n in names], n=6, cutoff=0.5)
    near = [next(m for m in names if m.upper() == c) if c in [m.upper() for m in names] else c for c in near]
    raise StudyError(f"species {name!r} is not in {mech}" + (f"; candidates: {near}" if near else ""))


def mixture_from(q: dict, params: dict) -> Mixture:
    from . import mechanisms

    mech = q.get("mechanism", "gri30.yaml")
    path, meta = mechanisms.resolve(mech)  # user files first, then bundled (contract section 28)
    basis = q.get("basis", "mole")
    if basis not in ("mole", "mass"):
        raise StudyError(f"basis must be mole or mass, not {basis!r}")
    comp: dict[str, float] = {}
    for part in str(q.get("composition", "")).split(","):
        if not part.strip():
            continue
        if ":" not in part:
            raise StudyError(f"composition entry {part!r} needs species:amount")
        sp, amt = part.split(":", 1)
        a = quantity(amt.strip(), params)
        if not a.dimensionless:
            raise StudyError(f"composition amount {amt!r} must be dimensionless")
        comp[resolve_species(path, sp.strip())] = float(a.to("").magnitude)
    if not comp or sum(comp.values()) <= 0:
        raise StudyError("mixture composition is empty")
    T = float(quantity(q.get("T", "298.15 K"), params).to("K").magnitude)
    p = float(quantity(q.get("p", "1 atm"), params).to("Pa").magnitude)
    return Mixture(q["name"], mech, comp, basis, T, p, path, meta)


def equilibrium(m: Mixture, mode: str):
    if mode not in MODES:
        raise StudyError(f"equilibrium mode {mode!r}; use one of {MODES}")
    g = m.solution()
    g.equilibrate(mode)
    return g


def equilibrium_value(m: Mixture, fn: str, mode: str, species: str | None = None) -> float:
    g = equilibrium(m, mode)
    if fn == "equilibrium_T":
        return float(g.T)
    if fn == "equilibrium_p":
        return float(g.P)
    if fn == "equilibrium_X":
        return float(g.X[g.species_index(resolve_species(m.path or m.mechanism, species))])
    # frozen properties at the equilibrium composition (what frozen-flow nozzle relations use)
    if fn == "equilibrium_gamma":
        return float(g.cp_mass / g.cv_mass)
    if fn == "equilibrium_M":
        return float(g.mean_molecular_weight) / 1000.0  # kg/mol
    if fn == "equilibrium_cp":
        return float(g.cp_mass)  # J/(kg K)
    if fn in ("equilibrium_mu", "equilibrium_k", "equilibrium_Pr"):
        # frozen transport (no reaction conductivity) at the equilibrium state
        if str(g.transport_model).lower() in ("none", "", "transport"):
            raise StudyError(f"{fn}: the mechanism {m.mechanism} has no transport data (transport model "
                             f"{g.transport_model!r}); use a mechanism with transport, e.g. gri30.yaml")
        if fn == "equilibrium_mu":
            return float(g.viscosity)  # Pa s
        if fn == "equilibrium_k":
            return float(g.thermal_conductivity)  # W/(m K)
        return float(g.viscosity * g.cp_mass / g.thermal_conductivity)
    raise StudyError(f"unknown chemistry function {fn!r}")


def run_reactor(m: Mixture, model: str, times, species: list[str]) -> dict[str, list[float]]:
    """Integrate the mechanism's species ODEs (adiabatic, closed) and sample
    T, p and the requested mole fractions at `times`."""
    g = m.solution()
    if model == "const_pressure":
        r = ct.IdealGasConstPressureReactor(g, clone=False)
    elif model == "const_volume":
        r = ct.IdealGasReactor(g, clone=False)
    else:
        raise StudyError(f"reactor model {model!r}; use const_pressure or const_volume")
    net = ct.ReactorNet([r])
    idx = {s: g.species_index(s) for s in species}
    out = {"T": [], "p": [], **{f"X_{s}": [] for s in species}}
    for t in times:
        if t > 0:
            net.advance(float(t))
        out["T"].append(float(r.T))
        out["p"].append(float(r.phase.P))
        X = r.phase.X
        for s, i in idx.items():
            out[f"X_{s}"].append(float(X[i]))
    return out


def version() -> str:
    return ct.__version__

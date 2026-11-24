from __future__ import annotations

import pathlib

import pytest

from anvil_lang.lint import LintError, lint

BASE = {
    "id": "s",
    "parameters": {"P": "2 W", "A": "3 m**2"},
    "quantities": [{"name": "q", "kind": "scalar", "unit": "W/m**2"}],
    "equations": [{"id": "flux", "kind": "algebraic", "expr": "q = P/A"}],
}


def _with(**patch) -> dict:
    import copy

    s = copy.deepcopy(BASE)
    s.update(patch)
    return s


def _levels(findings, level: str) -> list[str]:
    return [f"{f.where}: {f.message}" for f in findings if f.level == level]


def test_clean_study_has_no_errors() -> None:
    assert _levels(lint(BASE), "error") == []


def test_typo_is_an_error_with_a_project_and_a_warning_without() -> None:
    s = _with(equations=[{"id": "flux", "kind": "algebraic", "expr": "q = PP/A"}])
    assert any("'PP'" in m for m in _levels(lint(s, {"parameters": {}}), "error"))
    assert any("'PP'" in m and "--project" in m for m in _levels(lint(s), "warning"))
    assert _levels(lint(s), "error") == []


def test_project_parameter_resolves() -> None:
    s = _with(equations=[{"id": "flux", "kind": "algebraic", "expr": "q = P/A_proj"}])
    assert _levels(lint(s, {"parameters": {"A_proj": "3 m**2"}}), "error") == []


def test_dimension_mismatch_is_an_error() -> None:
    s = _with(equations=[{"id": "flux", "kind": "algebraic", "expr": "q = P*A"}])
    errs = _levels(lint(s), "error")
    assert any("differ in dimension" in m for m in errs), errs


def test_unreadable_unit_and_parse_error() -> None:
    s = _with(parameters={"P": "2 Wattz", "A": "3 m**2"},
              equations=[{"id": "flux", "kind": "algebraic", "expr": "q = P/(A"}])
    errs = _levels(lint(s), "error")
    assert any(m.startswith("parameters.P") for m in errs)
    assert any(m.startswith("equations.flux") and "parse" in m for m in errs)


def test_material_property_is_left_to_the_engine() -> None:
    s = _with(quantities=[{"name": "T", "kind": "field", "unit": "K"}],
              equations=[{"id": "heat", "kind": "pde", "expr": "0 = div(k*grad(T))"}])
    f = lint(s)
    assert _levels(f, "error") == [] and any("'k' is a material property" in m for m in _levels(f, "info"))


def test_not_a_study() -> None:
    with pytest.raises(LintError):
        lint({"equations": "nope"})


EXAMPLES = pathlib.Path("/mnt/anvil/anvil/engine/examples")


@pytest.mark.skipif(not EXAMPLES.exists(), reason="the anvil checkout with its examples is not on this machine")
def test_every_engine_example_lints_clean_with_its_project() -> None:
    """No false alarms: every example study the engine solves lints without errors or warnings."""
    import json

    n = 0
    for f in sorted(EXAMPLES.glob("*/studies/*.json")):
        project = json.loads(next(f.parent.parent.glob("*.anvil.json")).read_text())
        bad = [x for x in lint(json.loads(f.read_text()), project) if x.level in ("error", "warning")]
        assert bad == [], (f.name, bad)
        n += 1
    assert n >= 8


def test_abs_sign_clamp_dimensions() -> None:
    """abs keeps its argument's dimension, sign is dimensionless, clamp needs bounds in x's unit (the servo
    stall law of CR-motion-1: tau = clamp(Kp*err, -tau_s, tau_s))."""
    from anvil_lang.expr import StudyError, Sym, check, parse
    from anvil_lang.units import dim

    nm = "kg*m**2/s**2"
    st = {"tau": Sym("tau", "scalar", nm), "ts": Sym("ts", "scalar", nm), "L": Sym("L", "scalar", "m")}
    assert check(parse("abs(tau)").lhs, st, "w").d == dim(nm)
    assert check(parse("sign(tau)").lhs, st, "w").d == dim("")
    assert check(parse("clamp(tau, -ts, ts)").lhs, st, "w").d == dim(nm)
    with pytest.raises(StudyError):
        check(parse("clamp(tau, -L, ts)").lhs, st, "w")
    f = parse("clamp(x, 0, 1)").lhs
    assert [float(f.subs("x", v)) for v in (-2, 0.5, 3)] == [0.0, 0.5, 1.0]


def test_reserved_names_cannot_be_declared() -> None:
    """A quantity named y silently became the y coordinate in a direct compile (anvil-motion-dd's repro);
    the engine rejects it at validate, and so does the lint."""
    s = _with(quantities=[{"name": "y", "kind": "scalar", "unit": "1/s"}],
              parameters={"w": "2 1/s"}, equations=[{"id": "e", "kind": "algebraic", "expr": "y = abs(w)"}])
    assert any("'y' is reserved" in m for m in _levels(lint(s), "error"))


def test_surface_records_seeded_and_upgrade_keeps_user_rows(tmp_path) -> None:
    """Section 51.2: surface-condition records (kind surface) with cited friction. An existing database
    at an older seed version gains them on open and keeps its user and research rows."""
    import sqlite3

    from anvil_lang import materials as M

    path = tmp_path / "materials.db"
    db = M.MaterialsDB(path)
    db.put({"material_id": "my-steel", "kind": "solid", "property": "rho", "value": 7850, "unit": "kg/m**3",
            "source": "my own measurement"})
    db.conn.execute("UPDATE meta SET value='2' WHERE key='seed_version'")  # pretend: an older install
    db.conn.execute("DELETE FROM properties WHERE kind='surface'")
    db.conn.commit()
    db.conn.close()
    db2 = M.MaterialsDB(path)
    assert db2.prop("my-steel", "rho")["source"] == "my own measurement"
    g = db2.prop("steel-on-steel-greased", "mu_static")
    assert g["value"] == 0.16 and "engineeringtoolbox.com" in g["source"] and "Grease | 0.16" in g["source"]
    assert db2.prop("steel-on-steel-greased", "mu_kinetic") is None          # not published: not invented
    assert "derived here" in db2.prop("steel-on-steel-dry", "mu_static")["source"]
    kinds = {r[0] for r in sqlite3.connect(path).execute("SELECT DISTINCT kind FROM properties")}
    assert "surface" in kinds


def test_primary_friction_sources_and_dimensionless_put(tmp_path) -> None:
    from anvil_lang.materials import MaterialsDB
    db = MaterialsDB(tmp_path / "m.db")
    r = db.prop("pla-on-steel-dry", "mu_kinetic")
    assert r["value"] == 0.437 and "PMC12349581" in r["source"] and "ASTM G99" in r["source"]
    assert db.prop("pla-on-steel-dry", "mu_static") is None           # not published: absent
    assert db.prop("steel-on-steel-oil-unspecified", "mu_kinetic")["value"] == 0.03
    db.put({"material_id": "x-on-y", "kind": "surface", "property": "mu_static", "value": 0.3, "unit": "",
            "source": "test"})                                         # "" is dimensionless, accepted
    assert db.prop("x-on-y", "mu_static")["value"] == 0.3

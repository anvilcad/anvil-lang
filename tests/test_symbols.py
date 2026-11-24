from __future__ import annotations

import numpy as np

from anvil_lang import units as U
from anvil_lang.materials import MaterialsDB
from anvil_lang.symbols import Issues, declare_values


def test_values_vectors_ranges_lookups_and_order(tmp_path) -> None:
    """The engine's parameter/constant rules, moved unchanged: SI values, vector values, declared ranges,
    materials lookups, the missing-source warning, quantities winning names, unit vectors and project
    parameters filling only free names, and the reserved j."""
    db = MaterialsDB(tmp_path / "m.db")
    study = {"parameters": {"P": "2 W", "v": "[0, 0, 3] m/s", "T": "5 K", "j": "1",
                            "L": {"value": 7, "unit": "m", "range": ["1 m", "5 m"]}},
             "constants": [{"name": "rho", "source": "materials:steel-304#rho"},
                           {"name": "c", "value": "3 m/s"}]}
    pp = {"proj": U.quantity("2 mm"), "e_x": U.quantity("1 m")}
    I = Issues()
    base = declare_values(study, pp, I, taken={"T"}, db=db)
    assert "T" not in base and base["P"].value == 2.0 and U.dim(base["P"].unit) == U.dim("W")
    assert np.allclose(base["v"].value, [0, 0, 3]) and base["v"].shape == (3,)
    assert base["rho"].value == 8000.0 and base["rho"].source == "materials:steel-304#rho"
    assert abs(base["proj"].value - 2e-3) < 1e-15 and base["proj"].source == "project parameter"
    # a project parameter named e_x replaces the predefined unit vector (the engine's order, unchanged)
    assert base["e_x"].source == "project parameter" and np.allclose(base["e_z"].value, [0, 0, 1])
    assert any("'j' is reserved" in e["message"] for e in I.errors)
    assert any("outside its declared range" in w["message"] for w in I.warnings)
    assert any("constant 'c' has no source" in w["message"] for w in I.warnings)


def test_lookup_without_a_database_is_a_clear_error() -> None:
    I = Issues()
    declare_values({"constants": [{"name": "rho", "source": "materials:steel-304#rho"}]}, {}, I, set(), db=None)
    assert any("needs the materials database" in e["message"] for e in I.errors)

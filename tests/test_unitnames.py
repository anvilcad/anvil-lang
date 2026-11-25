from __future__ import annotations

import pytest

from anvil_lang.symbols import Issues, declare_values, unit_name


@pytest.mark.parametrize("name,unit", [("qa", "quectoyear"), ("N", "newton"), ("ms", "millisecond"),
                                       ("cd", "candela"), ("Pa", "pascal"), ("ph", "picohour"),
                                       ("dT", "decitesla"), ("Sa", None), ("w_h", None)])
def test_unit_name(name, unit) -> None:
    assert unit_name(name) == unit


def test_own_names_win_over_units() -> None:
    """exo-trial F8: a constant N = 18 used in another constant's value was read as the newton, and the
    error was a misleading dimension mismatch. The study's own (earlier) names win; each such name warns."""
    study = {"constants": [{"name": "N", "value": "18", "source": "t"},
                           {"name": "f1", "value": "N*2 newton", "source": "t"},
                           {"name": "Pa", "value": "3", "source": "t"},
                           {"name": "p1", "value": "Pa * 1 pascal", "source": "t"}],
             "parameters": {"qa": {"value": 2, "unit": "s"}, "w": "qa/4"}}
    iss = Issues()
    b = declare_values(study, {}, iss, set())
    assert not iss.errors, iss.errors
    assert b["f1"].value == pytest.approx(36.0) and b["f1"].unit == "kg * m / s ** 2"
    assert b["p1"].value == pytest.approx(3.0)
    assert b["w"].value == pytest.approx(0.5) and b["w"].unit == "s"
    msgs = [w["message"] for w in iss.warnings]
    for n, u in (("N", "newton"), ("Pa", "pascal"), ("qa", "quectoyear")):
        assert any(m.startswith(f"{n!r} is also the unit {u}") for m in msgs), msgs
    assert not any("'f1'" in m or "'w'" in m for m in msgs)


@pytest.mark.parametrize("text,want", [("2 N", 36.0), ("2N", 36.0), ("N*2", 36.0), ("N*2 N", 648.0),
                                       ("1e-3 N", 0.018), ("1e3", 1000.0), ("2 newton", None)])
def test_a_declared_name_means_the_constant_everywhere(text, want) -> None:
    """The documented rule: in a study that declares N, every N in a value is the constant (pint's own
    substitution silently gave "2 N" -> 2); the unit is written out ("2 newton")."""
    study = {"constants": [{"name": "N", "value": "18", "source": "t"},
                           {"name": "a", "value": text, "source": "t"}]}
    iss = Issues()
    b = declare_values(study, {}, iss, set())
    assert not iss.errors, iss.errors
    if want is None:
        assert b["a"].value == pytest.approx(2.0) and b["a"].unit == "kg * m / s ** 2"
    else:
        assert b["a"].value == pytest.approx(want), (text, b["a"].value)

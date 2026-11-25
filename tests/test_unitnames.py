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
    # none of N, Pa, qa is written after a number in this study: no warning (exo-trial M31)
    assert not any("is also the unit" in m for m in msgs), msgs


def test_unit_name_warning_only_where_read_as_a_unit() -> None:
    """exo-trial M31: 'u' is also the atomic mass unit warned on every elastic study. Warn only where the
    name follows a number in a value text, where it would be read as the unit."""
    quiet = {"quantities": [{"name": "u", "kind": "field", "unit": "m"}],
             "constants": [{"name": "E", "value": "200 GPa", "source": "t"}]}
    iss = Issues()
    declare_values(quiet, {}, iss, {"u"})
    assert not any("is also the unit" in w["message"] for w in iss.warnings), iss.warnings
    loud = {"constants": [{"name": "N", "value": "18", "source": "t"},
                          {"name": "F", "value": "2 N", "source": "t"}]}
    iss = Issues()
    declare_values(loud, {}, iss, set())
    assert any(w["message"].startswith("'N' is also the unit newton") for w in iss.warnings), iss.warnings


NEWTON = "newton"


@pytest.mark.parametrize("text,want", [("2 N", NEWTON), ("2N", NEWTON), ("1e-3 N", 1e-3), ("2 newton", NEWTON),
                                       ("N*2", 36.0), ("N * 2 newton", 36.0), ("N*2 N", 648.0),
                                       ("1e3", 1000.0)])
def test_literal_tails_are_units_expressions_use_the_constant(text, want) -> None:
    """In a study declaring N = 18: a number followed by N is newtons; an expression naming N uses the
    constant (pint's own substitution gave "2 N" -> 2 and "N*2 N" -> 648 silently)."""
    study = {"constants": [{"name": "N", "value": "18", "source": "t"},
                           {"name": "a", "value": text, "source": "t"}]}
    iss = Issues()
    b = declare_values(study, {}, iss, set())
    assert not iss.errors, iss.errors
    if want == NEWTON:
        assert b["a"].unit == "kg * m / s ** 2" and b["a"].value == pytest.approx(2.0), (text, b["a"])
    elif text == "1e-3 N" or text == "N * 2 newton":
        assert b["a"].unit == "kg * m / s ** 2" and b["a"].value == pytest.approx(want)
    else:
        assert b["a"].value == pytest.approx(want), (text, b["a"].value)


def test_a_mass_named_m_does_not_eat_the_meter() -> None:
    """Found by the engine suite: parameter m = 2 kg and constant g0 = "9.81 m/s**2"."""
    iss = Issues()
    b = declare_values({"parameters": {"m": "2 kg", "s": "3 kg"},
                        "constants": [{"name": "g0", "value": "9.81 m/s**2", "source": "t"},
                                      {"name": "w", "value": "m*g0", "source": "t"}]}, {}, iss, set())
    assert not iss.errors, iss.errors
    assert b["g0"].value == pytest.approx(9.81) and b["g0"].unit == "m / s ** 2"
    assert b["w"].value == pytest.approx(19.62) and b["w"].unit == "kg * m / s ** 2"


def test_parameters_given_as_text_or_numbers() -> None:
    """Callers pass parameters as pint quantities, plain numbers or text ("3 mm"); found by the engine's
    pattern test, where d_h = "3 mm" made the substitution fail."""
    from anvil_lang.units import Q_, quantity
    assert quantity("d_h", {"d_h": "3 mm"}) == Q_(3, "mm")
    assert quantity("2*d_h", {"d_h": "3 mm"}) == Q_(6, "mm")
    assert quantity("2*k", {"k": 1.5}) == Q_(3.0, "")
    assert quantity("w/2", {"w": Q_(1.5, "mm")}) == Q_(0.75, "mm")

from __future__ import annotations

import pytest

from anvil_lang.expr import FUNCTIONS, StudyError, Sym, check, parse, reserved_reason
from anvil_lang.symbols import Issues, declare_values
from anvil_lang.units import dim


def test_unit_advice_is_followable() -> None:
    """trial2 #2: the warning said "write 'meter' inside an expression"; doing so failed, and "0 m" was a
    bare parse error. Equations never name units: a literal 0 takes any unit, other values go in constants.
    The warning says that, and following it works."""
    iss = Issues()
    declare_values({"constants": [{"name": "m", "value": "2 kg", "source": "t"},
                                  {"name": "w", "value": "3 m", "source": "t"}]}, {}, iss, set())
    msg = " ".join(w["message"] for w in iss.warnings)
    assert "a literal 0 takes any unit (max(x, 0))" in msg and "goes in a constant" in msg, msg
    syms = {"xk": Sym("xk", "scalar", "m", (), 0.0), "g0": Sym("g0", "constant", "m", (), 0.0)}
    assert check(parse("y = max(xk - g0, 0)", "w").rhs, syms, "w").d == dim("m")  # the advice works
    with pytest.raises(StudyError, match="equations do not contain values with units"):
        parse("y = max(xk - g0, 0 m)", "w")


def test_unknown_functions_and_step() -> None:
    """trial2 #4: "Max", "heaviside" and "pos" gave "'Symbol' object is not callable". Now an unknown function
    is named, with the available ones (and a case hint); step()/heaviside() exist for contact models."""
    with pytest.raises(StudyError, match=r"unknown function 'Max' \(did you mean 'max'\?\).*available: exp"):
        parse("y = Max(a, 0)", "w")
    with pytest.raises(StudyError, match=r"unknown function 'pos'"):
        parse("y = pos(a)", "w")
    syms = {"pen": Sym("pen", "scalar", "m", (), 0.0), "k": Sym("k", "constant", "N/m", (), 1.0)}
    for f in ("step", "heaviside"):
        assert check(parse(f"F = k*pen*{f}(pen)", "w").rhs, syms, "w").d == dim("N")
    assert any("step(x)" in k for k in FUNCTIONS)


@pytest.mark.parametrize("name,part", [("x", "coordinate (position)"), ("t", "coordinate (time)"),
                                       ("n", "outward unit normal"), ("j", "imaginary unit"),
                                       ("dt", "function or operator"), ("qa", None)])
def test_reserved_reasons(name, part) -> None:
    """trial2 #5: "bad or reserved" with no reason; x is reserved because it is a coordinate."""
    r = reserved_reason(name)
    assert (r is None) if part is None else (part in r), (name, r)

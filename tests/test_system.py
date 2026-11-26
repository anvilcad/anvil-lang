from __future__ import annotations

import re
import timeit

import pytest

from anvil_lang import system as S
from anvil_lang.expr import NotSupported, StudyError


class Joints(S.Provider):
    """A toy provider: angle(j) and omega(j) of named joints, as motion's seats are."""

    def __init__(self, joints: set[str]) -> None:
        super().__init__()
        self.joints = joints

    def rewrite(self, text: str, where: str) -> str:
        def sub(m: re.Match) -> str:
            if m.group(2) not in self.joints:
                raise StudyError(f"no joint {m.group(2)!r}", where=where)
            return self.slot("joint", m.group(1), (m.group(2),), {"angle": "rad", "omega": "rad/s"}[m.group(1)],
                             m.group(0))
        return re.sub(r"\b(angle|omega)\(\s*([A-Za-z_]\w*)\s*\)", sub, text)


SERVO = {
    "parameters": {"Kp": {"value": "5 N*m/rad"}, "Kd": {"value": "0.1 N*m*s/rad"}},
    "constants": [{"name": "tau_stall", "value": "0.18 N*m", "source": "test"},
                  {"name": "theta_t", "value": "0.5 rad", "source": "test"}],
    "quantities": [{"name": "tau", "kind": "scalar", "unit": "N*m"}],
    "equations": [{"id": "servo", "kind": "algebraic",
                   "expr": "tau = clamp(Kp*(theta_t - angle(arm)) - Kd*omega(arm), -tau_stall, tau_stall)"}],
}


def test_servo_clamp_values_and_lists() -> None:
    s = S.compile(SERVO, Joints({"arm"}))
    assert [i.label for i in s.inputs] == ["angle(arm)", "omega(arm)"] and s.alg_names == ["tau"]
    assert s.evaluate(0.0, [], [0.5, 0.0]) == [0.0]
    assert s.evaluate(0.0, [], [0.0, 0.0]) == [0.18]          # 5*0.5 = 2.5 clamps to the stall torque
    assert s.evaluate(0.0, [], [0.49, 0.0])[0] == pytest.approx(0.05)


def test_ode_state_initial_and_rhs() -> None:
    st = {"parameters": {"k": "2 1/s"},
          "quantities": [{"name": "pos1", "kind": "scalar", "unit": "m", "initial": "3 m"},
                         {"name": "v", "kind": "scalar", "unit": "m/s"}],
          "equations": [{"id": "a", "expr": "v = -k*pos1"}, {"id": "b", "expr": "dt(pos1) = v"}]}
    s = S.compile(st)
    assert s.y_names == ["pos1"] and s.y0 == [3.0]
    assert s.rhs(0.0, [3.0], []) == [-6.0] and s.out_names == ["v", "dpos1/dt"]


def test_compile_time_checks() -> None:
    bad_units = {**SERVO, "equations": [{"id": "s", "expr": "tau = Kp*omega(arm)"}]}
    with pytest.raises(StudyError, match="left side"):
        S.compile(bad_units, Joints({"arm"}))
    implicit = {**SERVO, "equations": [{"id": "s", "expr": "tau*tau = tau_stall*tau_stall"}]}
    with pytest.raises(NotSupported, match="implicit"):
        S.compile(implicit, Joints({"arm"}))
    loop = {"quantities": [{"name": "a", "unit": "m"}, {"name": "b", "unit": "m"}],
            "equations": [{"id": "1", "expr": "a = b"}, {"id": "2", "expr": "b = a"}]}
    with pytest.raises(NotSupported, match=r"a -> b -> a|b -> a -> b"):
        S.compile(loop)
    with pytest.raises(StudyError, match="no joint"):
        S.compile(SERVO, Joints({"other"}))
    with pytest.raises(StudyError, match="reserved"):
        S.compile({"quantities": [{"name": "y", "unit": "m"}], "equations": [{"id": "e", "expr": "y = 1 m"}]})


def test_extras_and_requirement() -> None:
    s = S.compile(SERVO, Joints({"arm"}), extras=[("apply[0]", "tau"), ("power", "tau*omega(arm)")])
    out = s.fn(0.0, [], [0.0, 2.0])
    assert out[0] == out[1] and s.extra_labels == ["apply[0]", "power"]
    ok, msg = S.eval_requirement("max(abs(tau)) < 0.95*tau_s", {"tau": [0.1, -0.2, 0.15], "tau_s": 0.18})
    assert not ok and "0.2 <" in msg


def _chain(n: int) -> dict:
    eqs = [{"id": "0", "expr": "q0 = k*angle(arm)"}] + [
        {"id": str(i), "expr": f"q{i} = q{i - 1} + k*angle(arm)*{i}"} for i in range(1, n)]
    return {"parameters": {"k": "2 N*m/rad"}, "quantities": [{"name": f"q{i}", "unit": "N*m"} for i in range(n)],
            "equations": eqs}


def per_call_us(s: S.System, n_u: int, number: int = 20000) -> float:
    y, u = [0.0] * len(s.y_names), [0.1] * n_u
    return timeit.timeit(lambda: s.fn(0.0, y, u), number=number) / number * 1e6


def test_per_call_cost_is_far_under_the_budget() -> None:
    """The motion budget is 50 us per call; the README carries the measured numbers."""
    servo = S.compile(SERVO, Joints({"arm"}))
    chain = S.compile(_chain(20), Joints({"arm"}))
    assert per_call_us(servo, 2) < 50 and per_call_us(chain, 1) < 50


def test_requirement_literals() -> None:
    """anvil-motion-dd: "max(tau) < 0.04 newton*m" said "unknown symbols m, newton". A side naming none of
    the symbols is a quantity literal (to SI); with units, its dimension is checked."""
    import numpy as np
    import pytest

    from anvil_lang.expr import StudyError
    from anvil_lang.system import eval_requirement
    arr = {"tau": np.array([0.01, 0.03, 0.02])}
    ok, msg = eval_requirement("max(tau) < 0.04 newton*m", arr)
    assert ok and msg.startswith("0.03 < 0.04")
    ok, _ = eval_requirement("max(tau) < 25 N*mm", arr)
    assert not ok  # 25 N*mm = 0.025 N*m
    with pytest.raises(StudyError, match=r"different dimensions"):
        eval_requirement("max(tau) < 0.04 m", arr, units={"tau": "N*m"})
    assert eval_requirement("max(tau) < 0.04 N*m", arr, units={"tau": "N*m"})[0]
    with pytest.raises(StudyError, match=r"neither an expression of the study's symbols \(unknown: frob\) nor a quantity"):
        eval_requirement("max(tau) < frob", arr)
    with pytest.raises(StudyError, match=r"unknown symbols omega"):
        eval_requirement("max(tau) < 2*omega*tau", arr)  # names a symbol: an expression, so omega is unknown


def test_max_with_a_zero_keeps_the_unit() -> None:
    """exo-trial F9: max(P, 0*P) failed "min/max of mismatched dimensions: Max(0, P)" because sympy turns 0*P
    into 0. A literal zero takes the other arguments' unit; max(P, 1) is still an error, and says how."""
    import pytest

    from anvil_lang.expr import StudyError, Sym, check, parse
    from anvil_lang.units import dim
    syms = {"P": Sym("P", "constant", "W", (), 5.0), "w": Sym("w", "scalar", "W", (), 0.0)}
    for text in ("w = max(P, 0*P)", "w = min(0, P)", "w = max(P, 0)"):
        p = parse(text, "x")
        assert check(p.rhs, syms, "x").d == dim("W"), text
    with pytest.raises(StudyError, match=r"give every argument the same unit"):
        check(parse("w = max(P, 1)", "x").rhs, syms, "x")


def test_requirement_literal_with_a_name_the_study_also_has() -> None:
    """anvil-motion-dd: with a constant N in the study, "max(tau) < 25 N*mm" was read as an expression and
    failed "unknown symbols mm". A number then a unit is a literal; its N is the newton."""
    import numpy as np

    from anvil_lang.system import eval_requirement
    arr = {"tau": np.array([0.01, 0.03]), "N": np.array(18.0)}
    ok, msg = eval_requirement("max(tau) < 25 N*mm", arr)
    assert not ok and msg.startswith("0.03 < 0.025")
    ok, _ = eval_requirement("max(tau) < N*0.01", arr)  # an expression: N is the constant (0.18)
    assert ok


def test_scientific_notation_is_never_a_symbol() -> None:
    """trial2 #3: `1e-9*tl` failed with "symbol 'e' resolves nowhere": sympy read the number, but the name
    list came from a regex that took the exponent letter for a name. Also in requirement sides."""
    import numpy as np

    from anvil_lang.expr import identifiers, parse
    from anvil_lang.system import eval_requirement
    for text, want in (("y = 1e-9*tl", {"y", "tl"}), ("y = 2.5E3*tl", {"y", "tl"}), ("y = 1e+3*x1", {"y", "x1"}),
                       ("y = e2 + 3e2", {"y", "e2"}), ("y = .5e-3*k", {"y", "k"})):
        assert parse(text, "w").names == want, text
        assert identifiers(text) == want, text
    ok, _ = eval_requirement("max(tau) < 1e-3*xs", {"tau": np.array([1e-4, 5e-4]), "xs": np.array(2.0)})
    assert ok

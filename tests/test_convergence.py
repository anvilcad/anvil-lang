from __future__ import annotations

import numpy as np
import pytest

from anvil_lang.convergence import relative_change, scale


def test_final_value_near_zero_is_measured_against_the_run() -> None:
    """exo-trial F22: a_h ends at sin(6 pi) ~ 1e-12; relative to the final value the two runs differed
    "86 %", relative to the run's amplitude they agree."""
    t1, t2 = np.linspace(0, 1, 101), np.linspace(0, 1, 201)
    a = 0.5 * np.sin(6 * np.pi * t1) + 1e-12
    b = 0.5 * np.sin(6 * np.pi * t2) + 1.4e-13
    assert abs(a[-1] - b[-1]) / abs(b[-1]) > 0.8  # the old rule
    assert relative_change(a, b) < 1e-10


def test_ordinary_change_and_zero_run() -> None:
    assert relative_change([0.0, 2.0, 1.0], [0.0, 2.0, 1.02]) == pytest.approx(0.01)
    assert relative_change([0.0, 0.0], [0.0, 0.0]) == 0.0
    assert relative_change(3.0, 3.03) == pytest.approx(0.01 / 1.01, rel=1e-6)
    assert scale([1, -4], 2.5) == 4.0
    with pytest.raises(ValueError):
        relative_change([], [1.0])

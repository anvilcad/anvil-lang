from __future__ import annotations

import numpy as np
import pytest

from anvil_lang.convergence import relative_change, relative_change_series, scale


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


def test_series_catches_a_mid_run_difference_the_final_value_misses() -> None:
    """anvil-motion-dd: a pendulum's angle can end near 0 in both runs and still differ mid-run."""
    tb, tf = np.linspace(0, 1, 101), np.linspace(0, 1, 201)
    base = np.sin(2 * np.pi * tb)
    fine = np.sin(2 * np.pi * tf) + 0.02 * np.sin(np.pi * tf)  # +2 % in the middle, 0 at both ends
    assert relative_change(base, fine) < 1e-12
    # the denominator is max |x| over BOTH runs: the fine run peaks at ~1.014, not 1
    assert relative_change_series(tb, base, tf, fine) == pytest.approx(0.02 / np.abs(fine).max(), rel=2e-3)
    assert relative_change_series(tb, np.zeros(101), tf, np.zeros(201)) == 0.0
    with pytest.raises(ValueError):
        relative_change_series(tb, base[:-1], tf, fine)
    with pytest.raises(ValueError):
        relative_change_series(tb, base, tf[::-1], fine)

"""How much a result changed between two solves (time and mesh convergence), shared by the anvil engine and
anvil-motion so one study passes or fails a check the same way in both.

The change is relative to the quantity's SCALE over the run (the largest |x| in either solve), not to its
final value: a_h = A*sin(w*t) ending at sin(6*pi) ~ 1e-12 showed an "86 %" change between dt and dt/2 and
failed a correct study (exo-trial F22, 2026-11-25). A quantity that is zero throughout changes by 0.
"""

from __future__ import annotations

import numpy as np


def scale(*runs) -> float:
    """The largest |x| over every sample of every run given (scalars or series)."""
    m = 0.0
    for r in runs:
        a = np.abs(np.asarray(r, dtype=complex).ravel())
        if a.size:
            m = max(m, float(np.nanmax(a)))
    return m


def relative_change(base, fine) -> float:
    """|final(base) - final(fine)| / scale(base, fine); 0.0 when both runs are identically zero."""
    a = np.asarray(base, dtype=complex).ravel()
    b = np.asarray(fine, dtype=complex).ravel()
    if not a.size or not b.size:
        raise ValueError("relative_change needs at least one value per run")
    s = scale(a, b)
    d = abs(complex(a[-1]) - complex(b[-1]))
    if s == 0.0:
        return 0.0
    return d / s


def relative_change_series(t_base, base, t_fine, fine) -> float:
    """The worst |base(t) - fine(t)| over the base run's times (fine interpolated onto them), divided by
    scale(base, fine); 0.0 when both runs are identically zero. For trajectories that can agree at the end and
    differ in between (a pendulum's angle ending near 0): anvil-motion's time and exchange convergence."""
    tb = np.asarray(t_base, dtype=float).ravel()
    tf = np.asarray(t_fine, dtype=float).ravel()
    b = np.asarray(base, dtype=complex).ravel()
    f = np.asarray(fine, dtype=complex).ravel()
    if not (tb.size and tf.size) or tb.size != b.size or tf.size != f.size:
        raise ValueError("relative_change_series needs times and values of equal, non-zero length per run")
    if np.any(np.diff(tf) <= 0):
        raise ValueError("the fine run's times must increase")
    fi = np.interp(tb, tf, f.real) + 1j * np.interp(tb, tf, f.imag)
    s = scale(b, f)
    if s == 0.0:
        return 0.0
    return float(np.max(np.abs(b - fi))) / s


__all__ = ["relative_change", "relative_change_series", "scale"]

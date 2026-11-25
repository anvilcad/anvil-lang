from __future__ import annotations

import math

import pytest

from anvil_lang.expr import StudyError
from anvil_lang.timegrid import CASES, grid_points, time_grid


@pytest.mark.parametrize("block,want", CASES, ids=[str(c[0])[:60] for c in CASES])
def test_shared_time_table(block, want) -> None:
    """The shared accept/refuse table; consumers run the same CASES against their own entry points."""
    if isinstance(want, str):
        with pytest.raises(StudyError, match=want.replace("(", r"\(").replace(")", r"\)")):
            time_grid(block)
    else:
        got = time_grid(block)
        assert len(got) == len(want)
        for (a, b), (c, d) in zip(got, want):
            assert math.isclose(a, c, rel_tol=1e-12) and math.isclose(b, d, rel_tol=1e-9)


def test_grid_points() -> None:
    pts = grid_points(time_grid({"segments": [{"end": "1 s", "dt": "0.1 s"}, {"end": "3 s", "steps": 4}]}))
    assert len(pts) == 15 and pts[0] == 0.0 and math.isclose(pts[10], 1.0) and math.isclose(pts[-1], 3.0)

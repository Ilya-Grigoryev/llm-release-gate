"""Experiment 8's machinery: the vectorised rule on checks equals criterion.whole_runs; the effects hit mu exactly;
in a cell without correlated noise the gate keeps its levels."""

import numpy as np
import pytest

from analysis import synthetic as sy
from llm_release_gate import criterion


@pytest.mark.parametrize("seed", range(40))
def test_vectorised_checks_equal_whole_runs(seed):
    rng = np.random.default_rng(seed)
    h = int(rng.integers(5, 60))
    q = rng.uniform(0.3, 1.0, h)
    broken = rng.random(h) < rng.choice([0.0, 0.05, 0.3, 0.9])
    b = rng.random((5, h)) < q
    c = rng.random((5, h)) < np.where(broken, rng.uniform(0, 0.4, h), q)
    keys = [(f"c{i // 3}", f"h{i}") for i in range(h)]
    base = {k: [bool(b[t, j]) for t in range(5)] for j, k in enumerate(keys)}
    cand = {k: [bool(c[t, j]) for t in range(5)] for j, k in enumerate(keys)}
    expected = criterion.whole_runs(base, cand, alpha=0.025).outcome == "block"
    assert sy.checks_block(b, c, 0.025) == expected


def release(aggregate="all"):
    rng = np.random.default_rng(1)
    case = np.repeat(np.arange(12), 3)
    q = rng.uniform(0.7, 0.99, len(case))
    return sy.Release(q, case, [f"c{i:02}" for i in range(12)], aggregate)


@pytest.mark.parametrize("aggregate", ["all", "mean"])
@pytest.mark.parametrize("shape", sy.SHAPES)
def test_effects_hit_mu(aggregate, shape):
    rel = release(aggregate)
    cell = sy.Cell(0.1, 0.1, 0.5)
    a0 = sy.thresholds(rel.q, cell.c)
    a = sy.candidate(rel, -0.05, shape, cell.c, cell.tau2)
    if a is None:
        pytest.skip("no headroom")
    diff = (
        sy.case_scores(rel, a, cell.tau2).mean()
        - sy.case_scores(rel, a0, cell.tau2).mean()
    )
    assert diff == pytest.approx(-0.05, abs=1e-6)


def test_marginal_pass_rate_is_q():
    rel = release("mean")
    cell = sy.Cell(0.3, 0.3, 0.0)
    a = sy.thresholds(rel.q, cell.c)
    b, _ = sy.draw(rel, a, a, cell, 4000, np.random.default_rng(2), 5)
    assert np.abs(b.mean(axis=0) - rel.q).max() < 0.04


def test_cells_are_21():
    assert len(sy.cells()) == 21

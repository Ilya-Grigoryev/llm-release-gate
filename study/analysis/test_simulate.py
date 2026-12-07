"""The simulator's orderings and disjoint decisions, the drift job's ANOVA and the intervals."""

import random

import pytest

from analysis import drift, simulate, stats
from analysis.pools import Round, Session, Side
from analysis.rules import Decision


def session(sid, n=5):
    side = Side({"a": 1.0}, {}, {}, 1.0, 0.0, 1.0, 0)
    return Session(
        sid, "B", "solo", "S01", sid, [Round(sid, t, side, side) for t in range(n)]
    )


def test_orderings_are_reproducible_and_keep_rounds_of_a_session_together():
    ss = [session("s1"), session("s2"), session("s3")]
    a = list(simulate.orderings(ss, 5, 7))
    b = list(simulate.orderings(ss, 5, 7))
    assert [[(r.session, r.index) for r in seq] for seq in a] == [
        [(r.session, r.index) for r in seq] for seq in b
    ]
    for seq in a:
        assert len(seq) == 15
        firsts = [r.session for r in seq[:5]]
        assert len(set(firsts)) == 1  # a session's five rounds come together


def test_disjoint_decisions_start_at_the_first_untouched_session():
    ss = [session("s1"), session("s2"), session("s3")]

    def rule(seq):  # uses 7 rounds: touches two sessions
        if len(seq) < 7:
            return Decision(
                "r",
                "undecided",
                "pool end",
                len(seq),
                0.0,
                tuple(dict.fromkeys(r.session for r in seq)),
            )
        return Decision(
            "r",
            "pass",
            "mean",
            7,
            7.0,
            tuple(dict.fromkeys(r.session for r in seq[:7])),
        )

    ds = simulate.disjoint(ss, rule)
    assert [d.sessions for d in ds] == [("s1", "s2"), ("s3",)]
    assert ds[-1].pool_end


def test_a_session_copy_in_a_resample_is_skipped_within_one_decision():
    s1, s2 = session("s1"), session("s2")
    seen = []

    def rule(seq):
        seen.append([r.session for r in seq])
        return Decision("r", "pass", "mean", 5, 5.0, (seq[0].session,))

    simulate.disjoint([s1, s1, s2], rule)
    assert (
        seen[0] == ["s1"] * 5 + ["s2"] * 5
    )  # the copy of s1 is skipped in the first decision


def test_resample_draws_changes_and_sessions_with_replacement():
    pools = {"a": [session("a1"), session("a2")], "b": [session("b1")]}
    out = simulate.resample(pools, random.Random(1))
    assert len(out) == 2 and all(len(v) == len(pools[k[0]]) for k, v in out.items())


def test_icc_is_zero_without_a_job_effect_and_large_with_one():
    rng = random.Random(3)
    flat = [[rng.gauss(0, 1) for _ in range(5)] for _ in range(60)]
    assert drift.icc(flat)["high"] < 0.3
    shifted = [
        [mu + rng.gauss(0, 0.2) for _ in range(5)]
        for mu in (rng.gauss(0, 1) for _ in range(60))
    ]
    r = drift.icc(shifted)
    assert r["rho"] > 0.8 and r["p"] < 1e-6


def test_intervals():
    assert stats.clopper_pearson(0, 10)[0] == 0.0
    assert stats.clopper_pearson(10, 10)[1] == 1.0
    lo, hi = stats.wilson(5, 10)
    assert lo == pytest.approx(0.2366, abs=1e-3) and hi == pytest.approx(
        0.7634, abs=1e-3
    )
    assert (
        stats.cp_upper(0, 146, 0.025) <= 0.025
    )  # 146 disjoint decisions without a pass confirm the level


def test_reml_warnings_are_counted_not_raised():
    import warnings

    import pandas as pd

    rows = [
        {
            "S": 0.5,
            "day": f"d{i % 3}",
            "job": f"j{i % 6}",
            "side": f"j{i % 6}/b",
            "tod": "day",
        }
        for i in range(30)
    ]  # no variance at all: the fit warns or fails
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # any warning escaping _reml fails the test
        out = drift._reml(pd.DataFrame(rows), "S", True)
    assert "warnings" in out


def test_the_validity_window_stops_at_the_first_unsafe_bin():
    def row(lo, hi):
        return {"rules": {"AgentiCI": {"delta_interval": (lo, hi)}}}

    apart = {
        str((0, 0.5)): row(-0.01, 0.01),
        str((0.5, 18)): row(-0.01, 0.02),
        str((18, 30)): row(-0.01, 0.06),
    }
    combos = [(g, None, None, None, drift.bin_of(g)) for g in (0.2, 10.0, 17.5, 20.0)]
    assert drift.validity_window(apart, combos) == "17.5 hours"
    # the change pair's old side within a job sits in [0, 0.5) at its measured gap, whatever that gap is
    in_job = [(0.15, None, None, None, (0, 0.5)), (0.7, None, None, None, (0, 0.5))]
    assert (
        drift.validity_window({str((0, 0.5)): row(-0.01, 0.01)}, in_job) == "0.7 hours"
    )
    assert (
        drift.validity_window({str((0, 0.5)): row(0.01, 0.05)}, combos)
        == "no reuse recommended"
    )


def test_worse_than_counts_a_break_of_exactly_delta():
    from analysis.pools import worse_than

    assert worse_than(-53 / 1060, 0.05) and not worse_than(-0.0499, 0.05)


def test_a_pair_of_jobs_weighs_the_product_of_its_days_draws():
    draws = {"d1": 2, "d2": 3}
    assert drift.pair_weight(("d1", "d2"), draws) == 6
    assert (
        drift.pair_weight(("d1", "d1"), draws) == 4
    )  # two jobs of one day drawn twice: 2 x 2 copy pairs
    assert drift.pair_weight(("d2", None), draws) == 3  # one job: its day's draws
    assert drift.pair_weight(("d3", "d1"), draws) == 0  # a day not drawn


def test_icc_reads_a_perfect_job_effect_as_one_and_no_variance_as_undefined():
    import math

    from analysis import drift

    perfect = drift.icc([[0.1] * 5, [0.3] * 5, [0.5] * 5])
    assert perfect["rho"] == 1.0 and perfect["high"] == 1.0
    assert math.isnan(drift.icc([[0.2] * 5] * 3)["rho"])

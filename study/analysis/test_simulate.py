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

"""The study's rules: AgentiCI's loop against the gate's own (pr.buy with gate.main), and the comparators and reference
rules on cases computed by hand (preregistration, "Simulator", validation before use)."""

import json
import random
import sys
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "tests"))
from test_adaptive import GOLDEN, RIGHT, WRONG_DATE, args, arm

from analysis import pools, rules
from analysis.pools import Round, Side
from llm_release_gate import gate, pr
from llm_release_gate.prices import load_prices


def gate_loop(dest, prices, limit, base, cand, delta):
    """The real adaptive gate on recorded answers (as tests/test_adaptive.py's loop)."""

    def run(k):
        arm(dest / "base.jsonl", base, k, "b")
        arm(dest / "candidate.jsonl", cand, k, "c")

    code = pr.buy(
        GOLDEN,
        dest,
        str(prices),
        run,
        lambda: gate.main(args(dest, prices, limit, delta=delta)),
    )
    return code, json.loads((dest / "verdict.json").read_text())


OUTCOME = {
    gate.PASS: "pass",
    gate.QUALITY_FAIL: "block",
    gate.INCONCLUSIVE: "undecided",
}


@pytest.mark.parametrize("seed", range(8))
def test_agentici_matches_the_gates_own_loop(tmp_path, seed):
    rng = random.Random(seed)
    delta = rng.choice([10, 30, 50])
    limit = rng.choice([1.0, 2.0, 4.0, 8.0])
    base = [RIGHT if rng.random() < 0.9 else WRONG_DATE for _ in range(30)]
    cand = [
        RIGHT if rng.random() < rng.choice([0.2, 0.6, 0.9]) else WRONG_DATE
        for _ in range(30)
    ]
    prices = tmp_path / "prices.yaml"
    prices.write_text(f"{RIGHT.model}: [1000, 1000]\n")
    code, v = gate_loop(tmp_path, prices, limit, base, cand, delta)
    recs = [
        [json.loads(x) for x in (tmp_path / f).read_text().splitlines()]
        for f in ("base.jsonl", "candidate.jsonl")
    ]
    seq, why = pools.pair_rounds("s", *recs, v["runs"], load_prices(prices))
    assert why is None or v["runs"] < 4
    d = rules.agentici(
        seq,
        rules.Params(delta=delta / 100, budget=None, limit=limit, aggregate="mean"),
    )
    assert (d.outcome, d.rounds) == (OUTCOME[code], v["runs"])
    if d.outcome == "block":
        assert (d.why in ("checks", "both")) == bool(v["checks"]["broken"])


def side(score: float, hit: bool | None = None, cost: float = 1.0) -> Side:
    hits = {("a", "x"): score >= 1 if hit is None else hit}
    return Side({"a": score}, hits, {"a": 1}, cost, 0.0, 1.0, 0)


def rounds(pairs, session="s"):
    return [Round(session, i, side(b), side(c)) for i, (b, c) in enumerate(pairs)]


def test_reference_rules_by_hand():
    p = rules.Params(budget=2, tau=0.9, d=0.05, aggregate="all")
    seq = rounds([(1, 0), (1, 1)])
    assert rules.single_run(seq, p).outcome == "block"  # 0 < 0.9
    assert rules.single_run(rounds([(1, 1)]), p).outcome == "pass"
    assert rules.fixed_n(seq, p).outcome == "block"  # 1 - 0.5 > 0.05
    assert rules.stored(seq, p, [1.0, 1.0]).outcome == "block"
    assert rules.stored(seq, p, [0.5, 0.5]).outcome == "pass"
    # the case flips in the candidate: left out, no discordant case, p = 1
    assert rules.mcnemar(seq, p).outcome == "pass"
    assert (
        rules.confidence_bound(rounds([(1, 1), (1, 1)]), p).outcome == "block"
    )  # 2 of 2
    assert rules.fixed_n(seq[:1], p).why == "pool end"


def test_mcnemar_blocks_on_enough_regressions():
    cases = [f"c{i}" for i in range(6)]

    def s(score):
        return Side({c: score for c in cases}, {}, {}, 1.0, 0.0, 1.0, 0)

    seq = [Round("s", i, s(1.0), s(0.0)) for i in range(2)]
    # 6 cases always right before and always wrong after: p = 1 / 64 < 0.05
    assert rules.mcnemar(seq, rules.Params(budget=2)).outcome == "block"


def test_wilson_and_clopper_pearson():
    assert rules.wilson_lower(10, 10) == pytest.approx(
        10 / (10 + 1.6448536269514722**2)
    )
    lo, hi = rules.clopper_pearson(0, 10, 0.025)
    assert lo == 0 and hi == pytest.approx(0.3085, abs=1e-4)


def test_fs_n_passes_and_blocks_on_clear_cases():
    cases = [f"c{i}" for i in range(50)]

    def s(score):
        return Side({c: score for c in cases}, {}, {}, 1.0, 0.0, 1.0, 0)

    good = [Round("s", i, s(1.0), s(1.0)) for i in range(5)]
    bad = [Round("s", i, s(1.0), s(0.0)) for i in range(5)]
    p = rules.Params(budget=5)
    assert rules.fs(good, p).outcome == "pass"
    assert rules.fs(bad, p).outcome == "block"
    assert rules.fs(good[:3], replace(p, budget=5)).why == "pool end"


def test_proof_of_harm_passes_what_agentici_leaves_undecided():
    seq = rounds([(1, 1)] * 3)
    p = rules.Params(budget=3)
    assert (
        rules.agentici(seq, p).outcome == "undecided"
    )  # one case cannot pass in 3 rounds
    assert rules.ph(seq, p).outcome == "pass"

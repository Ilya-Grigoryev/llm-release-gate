"""The decision rules of the study (preregistration, "The gate under test", "Decision rules").

Every rule reads an ordered sequence of rounds and returns a Decision. AgentiCI uses the gate's own functions: the rule
on the mean (mean.capitals and mean.first, method cases-c0.75), the rule on checks (criterion.whole_runs) and the
planning of rounds within a money limit (gate.plan); only the loop that buys rounds is written here, as pr.buy runs it.
mean.py is unchanged since the freeze tag v0.1.0-dev.22, and criterion.whole_runs too (README.md).
"""

import hashlib
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from scipy.stats import beta

from analysis.pools import Round, Side
from llm_release_gate import criterion, mean
from llm_release_gate.gate import MAX_ROUNDS, plan

INF = float("inf")


@dataclass(frozen=True)
class Params:
    delta: float = 0.05
    alpha: float = (
        0.05  # the whole gate: half to the rule on the mean, half to the rule on checks
    )
    k_c: int = 5
    budget: int | None = 10  # B: rounds per version at most; None: no cap
    limit: float | None = (
        None  # money per decision (USD), both versions; None: no limit
    )
    aggregate: str = "all"  # case score: "all" (0/1) or "mean" (share of fields)
    tau: float | None = None  # threshold of single run and confidence bound
    d: float = 0.05  # allowed drop of fixed n and stored baseline
    stored: tuple[float, ...] = ()  # S of the stored release runs (stored baseline)
    fields: dict[str, int] = field(default_factory=dict, hash=False, compare=False)

    @property
    def alpha_mean(self) -> float:
        return self.alpha / 2

    @property
    def alpha_checks(self) -> float:
        return self.alpha / 2


@dataclass(frozen=True)
class Decision:
    rule: str
    outcome: str  # pass, block, undecided
    why: str  # block: mean, checks or both; undecided: limit, budget, rounds or pool end; pass: mean or ""
    rounds: int  # rounds used (of each version)
    cost: float  # USD of the rounds used, as the rule spends it
    sessions: tuple[str, ...]  # sessions the decision touched, in order
    time: float = 0.0  # seconds, by the time model of "Definitions" (set by the caller)

    @property
    def pool_end(self) -> bool:
        return self.why == "pool end"


def ys(rounds: Sequence[Round]) -> list[list[float]]:
    """Y = (D + 1) / 2 per case of each round, D = candidate - base."""
    return [
        [(r.cand.scores[c] - r.base.scores[c] + 1) / 2 for c in sorted(r.base.scores)]
        for r in rounds
    ]


def check_runs(rounds: Sequence[Round]) -> tuple[dict, dict]:
    """Per (case, check) the results of each version, run i at position i (None: not scored or missing)."""
    keys = sorted({k for r in rounds for side in (r.base, r.cand) for k in side.hits})
    return tuple(
        {k: [getattr(r, side).hits.get(k) for r in rounds] for k in keys}
        for side in ("base", "cand")
    )


_checks_cache: dict = {}


def _digest(side: Side) -> bytes:
    """A 16-byte digest of a side's check results, computed once per side: the cache key stays small."""
    d = side.__dict__.get("_digest")
    if d is None:
        items = sorted((k, str(v)) for k, v in side.hits.items())
        d = hashlib.blake2b(repr(items).encode(), digest_size=16).digest()
        object.__setattr__(side, "_digest", d)
    return d


def checks(rounds: Sequence[Round], alpha: float) -> bool:
    """Whether the rule on checks blocks on these rounds (its first MAX_RUNS runs of each version). The test splits
    whole runs, so it does not depend on which round is which: the rounds go in a canonical order (session, repetition),
    which makes the verdict a function of the set of rounds; with more than 2000 splits the gate draws random ones with
    seed 0 over positions, and the canonical order fixes them too. The cache is keyed by the rounds' results, not their
    names: the chain's version pairs and the sensitivity analyses reuse the names with other content. The key holds a
    digest of each side's results, so the cache stays small."""
    rounds = sorted(rounds[: criterion.MAX_RUNS], key=lambda r: (r.session, r.index))
    key = (tuple((_digest(r.base), _digest(r.cand)) for r in rounds), alpha)
    if key not in _checks_cache:
        b, c = check_runs(rounds)
        _checks_cache[key] = (
            bool(b) and criterion.whole_runs(b, c, alpha=alpha).outcome == "block"
        )
    return _checks_cache[key]


def touched(rounds: Sequence[Round]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(r.session for r in rounds))


def agentici(
    seq: Sequence[Round],
    p: Params,
    name: str = "AgentiCI",
    proof_of_harm: bool = False,
    steps: list | None = None,
) -> Decision:
    """The gate's adaptive decision: round 1 alone, then rounds to K_c as one batch, then one round at a time, each only
    if the last round's cost fits in what is left of the money limit; checks once at K_c; the mean from K_c on. With
    `proof_of_harm` an undecided end becomes pass (comparator PH). `steps`: capitals over `seq`, if computed."""
    cap = min(p.budget or MAX_ROUNDS, MAX_ROUNDS)
    limit = INF if p.limit is None else p.limit
    if steps is None:
        steps = mean.capitals(ys(seq[:cap]), (1 - p.delta) / 2, p.alpha_mean)
    bought, spent, blocked = 0, 0.0, None
    while True:
        n = plan(
            bought,
            p.k_c,
            spent,
            limit,
            lambda j, last=(seq[bought - 1].cost if bought else None): last,
        )
        n = min(n, cap - bought)
        if n == 0:
            why = "budget" if bought >= cap else "limit"
            break
        short = bought + n > len(seq)
        for _ in range(min(n, len(seq) - bought)):
            spent += seq[bought].cost
            bought += 1
            if bought < p.k_c:
                continue
            # as the gate: before K_c the verdict is inconclusive; from K_c on, mean.decide's first look (from run 2)
            # at which a side crossed decides, and the checks, read once on rounds 1..K_c, block whatever the mean did
            outcome, _ = mean.first(steps[:bought], p.alpha_mean, 2)
            if blocked is None:  # read once, on rounds 1..K_c
                blocked = checks(seq[: p.k_c], p.alpha_checks)
            if blocked:
                by = "both" if outcome == "block" else "checks"
                return Decision(name, "block", by, bought, spent, touched(seq[:bought]))
            if outcome != "inconclusive":
                return Decision(
                    name, outcome, "mean", bought, spent, touched(seq[:bought])
                )
        if short:
            return Decision(name, "undecided", "pool end", bought, 0.0, touched(seq))
    if proof_of_harm:
        return Decision(name, "pass", why, bought, spent, touched(seq[:bought]))
    return Decision(name, "undecided", why, bought, spent, touched(seq[:bought]))


def rc(seq: Sequence[Round], p: Params, steps: list | None = None) -> Decision:
    """Sequential with a run cap: AgentiCI stopped by B rounds instead of a money limit."""
    return agentici(seq, replace(p, limit=None), "RC", steps=steps)


def ph(seq: Sequence[Round], p: Params, steps: list | None = None) -> Decision:
    """AgentiCI with the burden of proof on harm: undecided at the end becomes pass."""
    return agentici(seq, p, "PH", proof_of_harm=True, steps=steps)


def trials(side: Side, aggregate: str, fields: dict[str, int]) -> tuple[int, int]:
    """(successes, trials) of one run: case runs (score 0/1) or field results (receipts)."""
    if aggregate == "all":
        return sum(v >= 1 for v in side.scores.values()), len(side.scores)
    s = t = 0
    for case, score in side.scores.items():
        n = side.fields.get(case) or fields.get(case, 4)
        s, t = s + round(score * n), t + n
    return s, t


def clopper_pearson(x: int, n: int, tail: float) -> tuple[float, float]:
    lo = 0.0 if x == 0 else float(beta.ppf(tail, x, n - x + 1))
    hi = 1.0 if x == n else float(beta.ppf(1 - tail, x + 1, n - x))
    return lo, hi


def wilson_lower(x: int, n: int, z: float = 1.6448536269514722) -> float:
    if n == 0:
        return 0.0
    ph_ = x / n
    centre = ph_ + z * z / (2 * n)
    margin = z * math.sqrt(ph_ * (1 - ph_) / n + z * z / (4 * n * n))
    return (centre - margin) / (1 + z * z / n)


def fs(seq: Sequence[Round], p: Params, n: int | None = None) -> Decision:
    """Fixed-sample non-inferiority (FS-n): after exactly n rounds, per-arm Clopper-Pearson bounds at tail alpha / 4,
    the difference bounded by Bonferroni; the rule on checks once at round n if n >= 5."""
    n = n or p.budget or 1
    name = f"FS-{n}"
    if len(seq) < n:
        return Decision(name, "undecided", "pool end", len(seq), 0.0, touched(seq))
    used = seq[:n]
    cost = sum(r.cost for r in used)
    tail = p.alpha / 4
    xb = [trials(r.base, p.aggregate, p.fields) for r in used]
    xc = [trials(r.cand, p.aggregate, p.fields) for r in used]
    lb, ub = clopper_pearson(sum(x for x, _ in xb), sum(t for _, t in xb), tail)
    lc, uc = clopper_pearson(sum(x for x, _ in xc), sum(t for _, t in xc), tail)
    if n >= p.k_c and checks(used, p.alpha_checks):
        by = "both" if uc - lb < -p.delta else "checks"
        return Decision(name, "block", by, n, cost, touched(used))
    if lc - ub > -p.delta:
        return Decision(name, "pass", "mean", n, cost, touched(used))
    if uc - lb < -p.delta:
        return Decision(name, "block", "mean", n, cost, touched(used))
    return Decision(name, "undecided", "rounds", n, cost, touched(used))


def _binary(
    seq: Sequence[Round], n: int, name: str, decide: Callable, cand_only: bool
) -> Decision:
    if len(seq) < n:
        return Decision(name, "undecided", "pool end", len(seq), 0.0, touched(seq))
    used = seq[:n]
    cost = sum(r.cand.cost if cand_only else r.cost for r in used)
    return Decision(
        name, "block" if decide(used) else "pass", "", n, cost, touched(used)
    )


def single_run(seq: Sequence[Round], p: Params, tau: float | None = None) -> Decision:
    """One run of the candidate; block if its score is below tau."""
    t = p.tau if tau is None else tau
    name = "single run" if tau is None else f"single run {tau:g}"
    return _binary(seq, 1, name, lambda u: u[0].cand.score < t, True)


def fixed_n(seq: Sequence[Round], p: Params) -> Decision:
    """n = B runs per version; block if the base's mean exceeds the candidate's by more than d."""
    n = p.budget

    def decide(u):
        return sum(r.base.score for r in u) / n - sum(r.cand.score for r in u) / n > p.d

    return _binary(seq, n, "fixed n", decide, False)


def stored(seq: Sequence[Round], p: Params, runs: Sequence[float]) -> Decision:
    """n = B candidate runs against the mean of n stored release runs; block if the drop exceeds d."""
    n = p.budget

    def decide(u):
        return sum(runs[:n]) / n - sum(r.cand.score for r in u) / n > p.d

    if len(runs) < n:
        return Decision(
            "stored baseline", "undecided", "no stored runs", 0, 0.0, touched(seq[:0])
        )
    return _binary(seq, n, "stored baseline", decide, True)


def mcnemar(seq: Sequence[Round], p: Params, level: float = 0.05) -> Decision:
    """Binary case outcome (all checks right); cases that flip between the runs of either version are left out; exact
    one-sided McNemar on the rest; block if p < level."""
    n = p.budget

    def decide(u):
        regress = improve = 0
        cases = set.intersection(*(set(r.base.scores) & set(r.cand.scores) for r in u))
        for case in sorted(
            cases
        ):  # a case dropped from some round is left out, not counted as a failure
            b = {r.base.scores[case] >= 1 for r in u}
            c = {r.cand.scores[case] >= 1 for r in u}
            if len(b) == 1 and len(c) == 1:
                (bb,), (cc,) = b, c
                regress += bb and not cc
                improve += cc and not bb
        m = regress + improve
        pval = sum(math.comb(m, k) for k in range(regress, m + 1)) / 2**m if m else 1.0
        return pval < level

    return _binary(seq, n, "McNemar", decide, False)


def confidence_bound(seq: Sequence[Round], p: Params) -> Decision:
    """Wilson one-sided 95 % lower bound of the candidate's pass rate over n runs; block if below tau."""
    n = p.budget

    def decide(u):
        x = [trials(r.cand, p.aggregate, p.fields) for r in u]
        return wilson_lower(sum(a for a, _ in x), sum(t for _, t in x)) < p.tau

    return _binary(seq, n, "confidence bound", decide, True)


COMPARED = ("AgentiCI", "FS", "RC", "PH")  # rules compared at equal model calls
REFERENCE = ("single run", "fixed n", "stored baseline", "McNemar", "confidence bound")


def all_rules(
    seq: Sequence[Round], p: Params, stored_runs: Sequence[float] = ()
) -> dict[str, Decision]:
    """Every rule of the study on one sequence, AgentiCI's capitals computed once."""
    cap = min(p.budget or MAX_ROUNDS, MAX_ROUNDS)
    steps = mean.capitals(ys(seq[:cap]), (1 - p.delta) / 2, p.alpha_mean)
    out = {
        "AgentiCI": agentici(seq, p, steps=steps),
        "FS": fs(seq, p),
        "RC": rc(seq, p, steps=steps),
        "PH": ph(seq, p, steps=steps),
        "fixed n": fixed_n(seq, p),
        "McNemar": mcnemar(seq, p),
    }
    if p.tau is not None:
        out["single run"] = single_run(seq, p)
        out["single run 0.8"] = single_run(seq, p, 0.80)
        out["confidence bound"] = confidence_bound(seq, p)
    if stored_runs:
        out["stored baseline"] = stored(seq, p, stored_runs)
    return out

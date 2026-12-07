"""Experiment 8 (preregistration): a synthetic simulation with a known effect, correlated runs and drift, through the
gate's own construction. No model calls.

Check h of case i in run t of job j for version v passes if Z < c * Phi^-1(q_hi) + zeta_it + u_jt + w_j: zeta (SD 0.5)
is shared by the checks of one case run, u (SD sigma_r) by all calls of one run, w (SD sigma_j) by all runs of one
version in one job, with correlation r between the versions; c = sqrt(1 + 0.25 + sigma_r^2 + sigma_j^2) keeps every
check's marginal pass rate at q. The candidate's thresholds are shifted so that the true mean difference is exactly mu,
in four shapes.

The rule on the mean is mean.capitals and mean.first; the rule on checks is criterion.whole_runs' test, vectorised for
complete runs (every check scored) and checked against it in test_synthetic.py.
"""

import itertools
import math
from dataclasses import dataclass

import numpy as np
from scipy.stats import norm

from llm_release_gate import criterion, mean

SHAPES = ("diffuse", "slice", "tail", "flips")
GRID_SR = (0.0, 0.1, 0.3)
GRID_SJ = (0.0, 0.1, 0.3)
GRID_R = (1.0, 0.5, 0.0)
NODES, WEIGHTS = np.polynomial.hermite_e.hermegauss(
    60
)  # E[f(L)] for L ~ N(0, 1): sum(w f(x)) / sqrt(2 pi)
WEIGHTS = WEIGHTS / math.sqrt(2 * math.pi)


def cells() -> list[tuple[float, float, float]]:
    """The 21 distinct cells: r matters only when sigma_j > 0."""
    out = []
    for sr, sj in itertools.product(GRID_SR, GRID_SJ):
        for r in GRID_R if sj > 0 else (1.0,):
            out.append((sr, sj, r))
    return out


# --- the rule on checks, vectorised ---


@dataclass(frozen=True)
class SplitTable:
    masks: np.ndarray  # (M, n) bool: run k labelled base in split m
    worse: (
        np.ndarray
    )  # (kb + 1, kc + 1): one-sided Fisher p for x base passes and y candidate passes
    kb: int
    kc: int


_tables: dict = {}


def table(kb: int, kc: int) -> SplitTable:
    if (kb, kc) not in _tables:
        ms = criterion.splits(kb, kc, 0)
        n = kb + kc
        masks = np.array([[(m >> i) & 1 for i in range(n)] for m in ms], dtype=bool)
        w = np.array(
            [
                [criterion.worse(x, kb, y, kc) for y in range(kc + 1)]
                for x in range(kb + 1)
            ]
        )
        _tables[kb, kc] = SplitTable(masks, w, kb, kc)
    return _tables[kb, kc]


def checks_block(base: np.ndarray, cand: np.ndarray, alpha: float) -> bool:
    """criterion.whole_runs(...).outcome == "block" for complete runs: BASE (kb, H) and CAND (kc, H) booleans."""
    kb, kc = base.shape[0], cand.shape[0]
    t = table(kb, kc)
    runs = np.concatenate([base, cand]).T  # (H, n)
    passes = runs.sum(axis=1)
    live = (passes > 0) & (passes < kb + kc)
    if not live.any():
        return False
    runs = runs[live]
    x_real, y_real = runs[:, :kb].sum(axis=1), runs[:, kb:].sum(axis=1)
    xs = runs.astype(np.int16) @ t.masks.T.astype(
        np.int16
    )  # (H, M): base passes per split
    ys = passes[live][:, None] - xs
    p = t.worse[xs, ys]  # (H, M)
    real = t.worse[x_real, y_real]
    order = np.argsort(real, kind="stable")
    p, bar = p[order], real[order]
    suffix = np.minimum.accumulate(p[::-1], axis=0)[
        ::-1
    ]  # min over ranks j.. per split
    hits = (suffix <= bar[:, None]).sum(axis=1)
    adj = np.maximum.accumulate(hits)
    worse_side = (y_real * kb < x_real * kc)[order]
    a = math.floor(
        alpha * len(t.masks) + 1e-9
    )  # share <= alpha, as Fraction(hits, M) <= alpha
    return bool(np.any((adj <= a) & worse_side))


# --- the model ---


@dataclass
class Release:
    """The release's checks: per (case, check) its pass rate q; the case of each check; the case score's kind."""

    q: np.ndarray  # (H,)
    case: np.ndarray  # (H,) index of the case
    cases: list[str]
    aggregate: str  # all, mean

    @property
    def n(self) -> int:
        return len(self.cases)


def thresholds(q: np.ndarray, c: float) -> np.ndarray:
    return c * norm.ppf(q)


def case_score(rel: Release, a: np.ndarray, tau2: float, i: int) -> float:
    """Expected score of case i for check thresholds `a` (pass if Z < a + L), L ~ N(0, tau2) shared by a case run."""
    ai = a[rel.case == i]
    if rel.aggregate == "mean":
        return float(norm.cdf(ai / math.sqrt(1 + tau2)).mean())
    s = math.sqrt(tau2)
    return float(WEIGHTS @ np.prod(norm.cdf(ai[None, :] + s * NODES[:, None]), axis=1))


def case_scores(rel: Release, a: np.ndarray, tau2: float) -> np.ndarray:
    return np.array([case_score(rel, a, tau2, i) for i in range(rel.n)])


def _solve(f, target: float, lo: float = -12.0, hi: float = 12.0) -> float:
    """f increasing in its argument; the x with f(x) = target, by bisection."""
    for _ in range(80):
        mid = (lo + hi) / 2
        if f(mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def candidate(
    rel: Release, mu: float, shape: str, c: float, tau2: float
) -> np.ndarray | None:
    """The candidate's thresholds whose expected mean score differs from the release's by exactly mu; None when the
    shape has no room for mu (negative flips)."""
    a0 = thresholds(rel.q, c)
    base = case_scores(rel, a0, tau2)
    n = rel.n
    if mu == 0:
        return a0.copy()
    rank = sorted(
        range(n), key=lambda i: (-base[i], rel.cases[i])
    )  # most reliable first, ties by id

    def shifted(a, idx, s):
        b = a.copy()
        m = np.isin(rel.case, idx)
        b[m] = a0[m] + s
        return b

    def drop_cases(a, need):
        """Fail cases fully in rank order, the last one partly, until the mean has dropped by `need`; returns a and the
        cases used."""
        used = []
        for i in rank:
            if need <= 1e-15:
                break
            full = base[i] / n
            if full <= need:
                a = shifted(a, [i], -np.inf)
                need -= full
            else:
                s = _solve(
                    lambda x, i=i, a=a: (
                        case_score(rel, shifted(a, [i], x), tau2, i) / n
                    ),
                    base[i] / n - need,
                )
                a = shifted(a, [i], s)
                need = 0
            used.append(i)
        return a, need, used

    target = base.mean() + mu
    if shape == "diffuse":
        s = _solve(lambda x: case_scores(rel, a0 + x, tau2).mean(), target)
        return a0 + s
    if shape == "slice":
        a, left, _ = drop_cases(a0.copy(), -mu)
        return a if left <= 1e-12 else None
    if shape == "tail":
        a, left, used = drop_cases(a0.copy(), -mu / 2)
        rest = [i for i in range(n) if i not in used]
        s = _solve(
            lambda x, a=a: case_scores(rel, shifted(a, rest, x), tau2).mean(), target
        )
        return shifted(a, rest, s)
    if shape == "flips":
        a, left, used = drop_cases(a0.copy(), -1.5 * mu)
        gain = -0.5 * mu
        for i in reversed(rank):
            if gain <= 1e-15:
                break
            if i in used:
                return None
            room = (1 - base[i]) / n
            if room <= gain:
                a = shifted(a, [i], np.inf)
                gain -= room
            else:
                s = _solve(
                    lambda x, i=i, a=a: (
                        case_score(rel, shifted(a, [i], x), tau2, i) / n - base[i] / n
                    ),
                    gain,
                    0,
                    12,
                )
                a = shifted(a, [i], s)
                gain = 0
        return a if gain <= 1e-12 else None
    raise ValueError(shape)


@dataclass(frozen=True)
class Cell:
    sigma_r: float
    sigma_j: float
    r: float

    @property
    def c(self) -> float:
        return math.sqrt(1 + 0.25 + self.sigma_r**2 + self.sigma_j**2)

    @property
    def tau2(self) -> float:
        return 0.25 + self.sigma_r**2 + self.sigma_j**2


def draw(
    rel: Release,
    a_b: np.ndarray,
    a_c: np.ndarray,
    cell: Cell,
    rounds: int,
    rng: np.random.Generator,
    job_every: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Pass/fail of every check in `rounds` runs of each version: (rounds, H) booleans per version."""
    h = len(rel.q)
    out = []
    jobs = math.ceil(rounds / job_every)
    w = rng.standard_normal((jobs, 2))
    w[:, 1] = cell.r * w[:, 0] + math.sqrt(max(0.0, 1 - cell.r**2)) * w[:, 1]
    w *= cell.sigma_j
    for v, a in enumerate((a_b, a_c)):
        zeta = rng.standard_normal((rounds, rel.n)) * 0.5
        u = rng.standard_normal((rounds, 1)) * cell.sigma_r
        wj = np.repeat(w[:, v], job_every)[:rounds, None]
        latent = zeta[:, rel.case] + u + wj
        out.append(rng.standard_normal((rounds, h)) < a[None, :] + latent)
    return out[0], out[1]


def scores(rel: Release, passes: np.ndarray) -> np.ndarray:
    """(rounds, H) booleans -> (rounds, cases) case scores."""
    out = np.zeros((passes.shape[0], rel.n))
    for i in range(rel.n):
        m = rel.case == i
        out[:, i] = (
            passes[:, m].all(axis=1)
            if rel.aggregate == "all"
            else passes[:, m].mean(axis=1)
        )
    return out


def decide(
    rel: Release,
    b: np.ndarray,
    c: np.ndarray,
    delta: float,
    alpha: float,
    budget: int,
    k_c: int = 5,
) -> dict[str, str]:
    """AgentiCI on synthetic runs (unit case), and beside it: unit run, the rule on the mean alone, the rule on checks
    alone. Outcomes pass, block, undecided."""
    sb, sc = scores(rel, b[:budget]), scores(rel, c[:budget])
    ys = ((sc - sb + 1) / 2).tolist()
    m = (1 - delta) / 2
    out = {}
    chk = checks_block(b[:k_c], c[:k_c], alpha / 2)
    for unit in ("case", "run"):
        steps = mean.capitals(ys, m, alpha / 2, unit=unit)
        o, _ = mean.first(steps, alpha / 2, 2)
        o = "undecided" if o == "inconclusive" else o
        out[f"mean {unit}"] = o
        out[f"AgentiCI {unit}"] = "block" if chk else o
    out["checks"] = "block" if chk else "pass"
    return out


def run_cell(
    rel: Release,
    cell: Cell,
    mu: float,
    shape: str,
    n: int,
    budget: int,
    delta: float,
    alpha: float,
    seed: int,
    job_every: int,
    a_c: np.ndarray | None = None,
) -> dict | None:
    a_b = thresholds(rel.q, cell.c)
    if a_c is None:
        a_c = candidate(rel, mu, shape, cell.c, cell.tau2)
    if a_c is None:
        return None
    rng = np.random.default_rng(seed)
    counts: dict[str, dict[str, int]] = {}
    for _ in range(n):
        b, c = draw(rel, a_b, a_c, cell, budget, rng, job_every)
        for rule, o in decide(rel, b, c, delta, alpha, budget).items():
            counts.setdefault(rule, {"pass": 0, "block": 0, "undecided": 0})[o] += 1
    return {rule: {k: v / n for k, v in cs.items()} for rule, cs in counts.items()}


def verdicts(results: dict, delta: float, alpha: float, n_big: int) -> dict:
    """Experiment 8's rule: an error exceeds its level if above level + 3 Monte Carlo SE; with sigma_r = sigma_j = 0 no
    error may exceed (else the code is wrong)."""
    se_pass = 3 * math.sqrt(alpha / 2 * (1 - alpha / 2) / n_big)
    se_block = 3 * math.sqrt(alpha * (1 - alpha) / n_big)
    out = {"exceeds": [], "code_error": []}
    for (cell, mu, shape), res in results.items():
        if res is None:
            continue
        if (
            abs(mu + delta) < 1e-12
            and res["AgentiCI case"]["pass"] > alpha / 2 + se_pass
        ):
            out["exceeds"].append(
                ("false pass", cell, shape, res["AgentiCI case"]["pass"])
            )
        if mu == 0 and res["AgentiCI case"]["block"] > alpha + se_block:
            out["exceeds"].append(
                ("false block", cell, shape, res["AgentiCI case"]["block"])
            )
    out["code_error"] = [e for e in out["exceeds"] if e[1][0] == 0 and e[1][1] == 0]
    return out


def release_from(rounds_by_setting, setting: str) -> Release:
    """q per (case, check) from the release's runs in B, clipped to [0.5 / R, 1 - 0.5 / R] with R its runs of the case."""
    passes, runs = {}, {}
    for side in rounds_by_setting:
        for (case, check), v in side.hits.items():
            if v is None:
                continue
            passes[case, check] = passes.get((case, check), 0) + bool(v)
            runs[case, check] = runs.get((case, check), 0) + 1
    keys = sorted(runs)
    cases = sorted({k[0] for k in keys})
    idx = {c: i for i, c in enumerate(cases)}
    q = np.array(
        [min(max(passes[k] / runs[k], 0.5 / runs[k]), 1 - 0.5 / runs[k]) for k in keys]
    )
    return Release(
        q,
        np.array([idx[k[0]] for k in keys]),
        cases,
        "mean" if setting in ("rc1", "rc2") else "all",
    )

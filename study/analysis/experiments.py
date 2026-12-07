"""Experiments 2 (A/A pools of B), 3-7 and 10 (preregistration, "Experiments"): settings and changes, every rule on
1000 orderings and on disjoint decisions, and the tables and confirmation verdicts each experiment registers."""

import itertools
import math
import random
import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from analysis import rules, simulate, stats
from analysis.pools import ORDER, Round, Session, true_effect
from analysis.rules import Decision, Params
from llm_release_gate import mean

DELTA, ALPHA, K_C = 0.05, 0.05, 5
BINS = [
    (-math.inf, 0),
    (0, 2.5),
    (2.5, 5),
    (5, 7.5),
    (7.5, 10),
    (10, 15),
    (15, math.inf),
]  # size of a break, -Delta in points; half-open
BOUNDARY = (5, 7.5)
SPECIAL = {
    ("solo", "S12"),
    ("rc1", "R09"),
}  # old side on Sonnet 5.5: no stored release, S_release from own old side


def size_bin(size: float) -> tuple[float, float]:
    return next(b for b in BINS if b[0] <= size < b[1])


@dataclass
class Change:
    setting: str
    id: str
    position: int
    sessions: list[Session]
    effect: float  # Delta, as a share
    rounds: int  # R: rounds per version in the pool
    c_pair: float  # mean cost of a round of this pool (both versions)

    @property
    def key(self) -> str:
        return f"{self.setting}/{self.id}"

    @property
    def size(self) -> float:
        return -100 * self.effect

    def worse(self, delta: float = DELTA) -> bool:
        return self.effect <= -delta + 1e-12

    def clearly_harmless(self, delta: float = DELTA) -> bool:
        return self.effect >= -delta / 2


@dataclass
class Setting:
    name: str
    cases: int
    aggregate: str
    c_release: float
    s_release: float | None
    aa: list[Session]
    fields: dict[str, int] = field(default_factory=dict)

    def k_pass(self, delta: float = DELTA, alpha: float = ALPHA) -> int:
        need = mean.runs_for_pass(self.cases, delta, alpha / 2)
        return max(K_C, need or 10_000)

    def budget(self, rounds: int, delta: float = DELTA, alpha: float = ALPHA) -> int:
        return min(2 * self.k_pass(delta, alpha), rounds)

    def l_team(
        self, delta: float = DELTA, alpha: float = ALPHA, rounds: int = 20
    ) -> float:
        return (self.budget(rounds, delta, alpha) + 0.5) * self.c_release


def aggregate_of(setting: str) -> str:
    return "mean" if setting in ("rc1", "rc2") else "all"


def build(
    pools: dict[tuple[str, str], list[Session]], c_release: dict[str, float]
) -> tuple[dict[str, Setting], dict[str, Change]]:
    """Settings and changes of one analysis (B and C together, or E alone)."""
    position = {k: i for i, k in enumerate(ORDER)}
    settings, changes = {}, {}
    for (setting, cid), ss in sorted(
        pools.items(), key=lambda kv: position.get(kv[0], 999)
    ):
        rs = [r for s in ss for r in s.rounds]
        if not rs:
            continue
        changes[f"{setting}/{cid}"] = Change(
            setting,
            cid,
            position.get((setting, cid), 999),
            ss,
            true_effect(ss),
            len(rs),
            sum(r.cost for r in rs) / len(rs),
        )
    for name in {c.setting for c in changes.values()}:
        mine = [c for c in changes.values() if c.setting == name]
        rs = [r for c in mine for s in c.sessions for r in s.rounds]
        fields: dict[str, int] = {}
        for r in rs:
            for side in (r.base, r.cand):
                for case, n in side.fields.items():
                    fields[case] = max(fields.get(case, 0), n)
        aa = changes.get(f"{name}/AA")
        if aa:
            ss = [
                x.score for s in aa.sessions for r in s.rounds for x in (r.base, r.cand)
            ]
        else:  # telecom: the old sides of its pools
            ss = [r.base.score for c in mine for s in c.sessions for r in s.rounds]
        cr = c_release.get(name)
        if cr is None and aa:  # simulated user, two calls: the first A/A session
            first = min(aa.sessions, key=lambda s: s.start)
            cr = sum(r.cost for r in first.rounds) / len(first.rounds)
        settings[name] = Setting(
            name,
            max(len(r.base.scores) for r in rs),
            aggregate_of(name),
            cr if cr is not None else float("nan"),
            sum(ss) / len(ss) if ss else None,
            aa.sessions if aa else [],
            fields,
        )
    return settings, changes


def params(
    st: Setting,
    ch: Change,
    delta: float = DELTA,
    alpha: float = ALPHA,
    limit: str = "pair",
    factor: float = 1.0,
) -> Params:
    """The registered parameters of a change: B, the money limit (L_pair with the cap of B, or L_team without a cap) and
    the thresholds of the reference rules."""
    b = st.budget(ch.rounds, delta, alpha)
    s_rel = (
        sum(r.base.score for s in ch.sessions for r in s.rounds) / ch.rounds
        if (ch.setting, ch.id) in SPECIAL
        else st.s_release
    )
    if limit == "pair":
        money, cap = (b + 0.5) * ch.c_pair * factor, max(1, round(b * factor))
    else:  # team: no cap (the gate's own 60 rounds)
        money, cap = (b + 0.5) * st.c_release * factor, None
    return Params(
        delta=delta,
        alpha=alpha,
        k_c=K_C,
        budget=cap,
        limit=money,
        aggregate=st.aggregate,
        tau=None if s_rel is None else s_rel - delta,
        d=0.05,
        fields=st.fields,
    )


def stored_runs(
    st: Setting, ch: Change, rng: random.Random, exclude: set[str]
) -> list[float]:
    """Side b of the setting's A/A pool, its sessions in random order, without the sessions the candidate uses."""
    if not st.aa or (ch.setting, ch.id) in SPECIAL or st.name == "tel":
        return []
    order = [s for s in st.aa if s.id not in exclude]
    rng.shuffle(order)
    return [
        r.base.score for s in order for r in sorted(s.rounds, key=lambda r: r.index)
    ]


def decide_all(
    seq: list[Round], st: Setting, ch: Change, p: Params, rng: random.Random
) -> dict[str, Decision]:
    used = {r.session for r in seq[: p.budget or 10]}
    return rules.all_rules(seq, p, stored_runs(st, ch, rng, used))


@dataclass
class Result:
    """Decisions of every rule on one change: over the orderings and as disjoint decisions."""

    change: Change
    orderings: list[dict[str, Decision]]
    disjoint: dict[str, list[Decision]]

    def share(self, rule: str, outcome: str) -> float:
        ds = [o[rule] for o in self.orderings if rule in o]
        return sum(d.outcome == outcome for d in ds) / len(ds) if ds else float("nan")

    def counts(self, rule: str, outcome: str) -> tuple[int, int]:
        ds = self.disjoint.get(rule, [])
        return sum(d.outcome == outcome for d in ds), len(ds)

    def mean_of(self, rule: str, attr: str) -> float:
        ds = [
            getattr(o[rule], attr)
            for o in self.orderings
            if rule in o and not o[rule].pool_end
        ]
        return statistics.fmean(ds) if ds else float("nan")


def run_change(
    st: Setting,
    ch: Change,
    p: Params,
    n: int = simulate.ORDERINGS,
    extra: Callable[[list[Round]], dict[str, Decision]] | None = None,
) -> Result:
    rng = random.Random(
        simulate.seed_of(ch.position) + 7_777
    )  # stored runs: a stream apart from the orderings
    out = []
    for seq in simulate.orderings(ch.sessions, n, simulate.seed_of(ch.position)):
        ds = decide_all(seq, st, ch, p, rng)
        if extra:
            ds.update(extra(seq))
        out.append(ds)
    names = list(out[0]) if out else []
    disj = {
        name: simulate.disjoint(
            ch.sessions,
            lambda seq, name=name: {
                **decide_all(seq, st, ch, p, rng),
                **(extra(seq) if extra else {}),
            }[name],
        )
        for name in names
    }
    return Result(ch, out, disj)


# --- Experiment 3: false passes and detection ---


def pooled(
    results: Sequence[Result], rule: str, outcome: str
) -> tuple[float, int, int, int]:
    """A rate pooled over changes, every change weighted equally; with x/M over their disjoint decisions and the
    number of changes."""
    shares = [r.share(rule, outcome) for r in results]
    shares = [s for s in shares if not math.isnan(s)]
    x = sum(r.counts(rule, outcome)[0] for r in results)
    m = sum(r.counts(rule, outcome)[1] for r in results)
    return (statistics.fmean(shares) if shares else float("nan")), x, m, len(shares)


def confirm_bound(results: Sequence[Result], delta: float = DELTA) -> str:
    """Experiment 3's verdict on AgentiCI's bound in one setting: refuted, at its level or undetermined."""
    worse = [r for r in results if r.change.worse(delta)]
    if not worse:
        return "no change worse than delta"
    m = len(worse)
    for r in worse:
        x, n = r.counts("AgentiCI", "pass")
        if stats.cp_lower(x, n, 0.025 / m) > 0.025:
            return "refuted"
    x = sum(r.counts("AgentiCI", "pass")[0] for r in worse)
    n = sum(r.counts("AgentiCI", "pass")[1] for r in worse)
    if stats.cp_lower(x, n, 0.025) > 0.025:
        return "refuted"
    edge = [r for r in worse if BOUNDARY[0] <= r.change.size < BOUNDARY[1]]
    xe = sum(r.counts("AgentiCI", "pass")[0] for r in edge)
    ne = sum(r.counts("AgentiCI", "pass")[1] for r in edge)
    if ne and stats.cp_upper(xe, ne, 0.025) <= 0.025:
        return "at its level"
    return "undetermined"


def table_9a(
    results_by_setting: dict[str, list[Result]], rule_names: Sequence[str]
) -> list[dict]:
    rows = []
    for setting, rs in sorted(results_by_setting.items()):
        worse = [r for r in rs if r.change.worse() and r.change.id != "AA"]
        edge = [r for r in worse if BOUNDARY[0] <= r.change.size < BOUNDARY[1]]
        for rule in rule_names:
            rate, x, m, k = pooled(worse, rule, "pass")
            lo, hi = stats.clopper_pearson(x, m)
            erate, ex, em, ek = pooled(edge, rule, "pass")
            rows.append(
                {
                    "setting": setting,
                    "rule": rule,
                    "changes": k,
                    "false_pass": rate,
                    "x": x,
                    "M": m,
                    "cp_low": lo,
                    "cp_high": hi,
                    "boundary_changes": ek,
                    "boundary_false_pass": erate,
                    "boundary_x": ex,
                    "boundary_M": em,
                }
            )
    return rows


def detection_rows(
    results_by_setting: dict[str, list[Result]], rule_names: Sequence[str]
) -> list[dict]:
    """Per change and rule: block, pass, undecided (orderings), which rule blocked, rounds and cost; Fig. 3's points."""
    rows = []
    for setting, rs in sorted(results_by_setting.items()):
        for r in rs:
            if r.change.id == "AA":
                continue
            for rule in rule_names:
                ds = [o[rule] for o in r.orderings if rule in o]
                if not ds:
                    continue
                n = len(ds)
                rows.append(
                    {
                        "setting": setting,
                        "change": r.change.id,
                        "size": r.change.size,
                        "bin": str(size_bin(r.change.size)),
                        "rule": rule,
                        "block": sum(d.outcome == "block" for d in ds) / n,
                        "pass": sum(d.outcome == "pass" for d in ds) / n,
                        "undecided": sum(d.outcome == "undecided" for d in ds) / n,
                        "pool_end": sum(d.pool_end for d in ds) / n,
                        "by_mean": sum(
                            d.why == "mean" and d.outcome == "block" for d in ds
                        )
                        / n,
                        "by_checks": sum(d.why == "checks" for d in ds) / n,
                        "by_both": sum(d.why == "both" for d in ds) / n,
                        "rounds_mean": r.mean_of(rule, "rounds"),
                        "cost_mean": r.mean_of(rule, "cost"),
                        "cost_median": statistics.median(
                            [d.cost for d in ds if not d.pool_end] or [math.nan]
                        ),
                        "mc_se_block": stats.mc_se(
                            sum(d.outcome == "block" for d in ds) / n, n
                        ),
                        "disjoint_block": "{}/{}".format(*r.counts(rule, "block")),
                        "disjoint_pass": "{}/{}".format(*r.counts(rule, "pass")),
                    }
                )
    return rows


# --- Experiment 2 (pool part): false blocks on the A/A pools of B ---


def table_9b_pools(
    results_by_setting: dict[str, list[Result]], rule_names: Sequence[str]
) -> list[dict]:
    rows = []
    for setting, rs in sorted(results_by_setting.items()):
        aa = [r for r in rs if r.change.id == "AA"]
        for r in aa:
            for rule in rule_names:
                x, m = r.counts(rule, "block")
                lo, hi = stats.clopper_pearson(x, m)
                rows.append(
                    {
                        "setting": setting,
                        "rule": rule,
                        "false_block": r.share(rule, "block"),
                        "undecided": r.share(rule, "undecided"),
                        "x": x,
                        "M": m,
                        "cp_low": lo,
                        "cp_high": hi,
                        "note": "descriptive (A/A pool of B, full budget)",
                    }
                )
    return rows


# --- Experiment 4: adaptive evidence against a fixed sample ---


def fs_curves(
    st: Setting, changes: Sequence[Change], b: int, n_orderings: int
) -> dict[int, dict[str, float]]:
    """FS-n for n = 2..B on the orderings: block share over the changes worse than delta, pass share over the clearly
    harmless ones, mean cost per decision over all changes of the setting."""
    out = {}
    for n in range(2, b + 1):
        blocks, passes, costs = [], [], []
        for ch in changes:
            p = params(st, ch)
            ds = [
                rules.fs(seq, p, n)
                for seq in simulate.orderings(
                    ch.sessions, n_orderings, simulate.seed_of(ch.position)
                )
            ]
            ds = [d for d in ds if not d.pool_end]
            if not ds:
                continue
            share_b = sum(d.outcome == "block" for d in ds) / len(ds)
            share_p = sum(d.outcome == "pass" for d in ds) / len(ds)
            if ch.worse():
                blocks.append(share_b)
            if ch.clearly_harmless():
                passes.append(share_p)
            costs.append(statistics.fmean(d.cost for d in ds))
        out[n] = {
            "block_worse": statistics.fmean(blocks) if blocks else math.nan,
            "pass_harmless": statistics.fmean(passes) if passes else math.nan,
            "cost_mean": statistics.fmean(costs) if costs else math.nan,
        }
    return out


def n_star(
    curves: dict[int, dict[str, float]], block: float, pass_: float
) -> int | None:
    for n in sorted(curves):
        c = curves[n]
        if c["block_worse"] >= block and c["pass_harmless"] >= pass_:
            return n
    return None


def experiment_4(
    st: Setting,
    results: Sequence[Result],
    n_orderings: int,
    boot: int,
    seed: int = simulate.SEED,
) -> dict:
    changes = [r.change for r in results if r.change.id != "AA"]
    if not changes:
        return {"setting": st.name, "verdict": "no changes"}
    b = max(params(st, c).budget for c in changes)
    curves = fs_curves(st, changes, b, n_orderings)
    worse = [r for r in results if r.change.worse() and r.change.id != "AA"]
    harmless = [
        r for r in results if r.change.clearly_harmless() and r.change.id != "AA"
    ]
    a_block = (
        statistics.fmean(r.share("AgentiCI", "block") for r in worse)
        if worse
        else math.nan
    )
    a_pass = (
        statistics.fmean(r.share("AgentiCI", "pass") for r in harmless)
        if harmless
        else math.nan
    )
    a_cost = statistics.fmean(
        r.mean_of("AgentiCI", "cost") for r in results if r.change.id != "AA"
    )
    ns = n_star(curves, a_block, a_pass) if worse and harmless else None
    out = {
        "setting": st.name,
        "B": b,
        "agentici_block_worse": a_block,
        "agentici_pass_harmless": a_pass,
        "agentici_cost_mean": a_cost,
        "n_star": ns,
        "fs": curves,
        "cheaper_bins": [],
    }
    if st.name == "tel" or not worse or not harmless:
        out["verdict"] = "described only"
        return out
    # bootstrap: changes, then sessions, resampled; disjoint decisions; n* chosen again in every resample
    rng = random.Random(seed + 4)
    pools = {c.key: c.sessions for c in changes}
    by_key = {c.key: c for c in changes}
    ratios, gaps = [], []
    for _ in range(boot):
        sample = simulate.resample(pools, rng)
        rows = []
        for (key, _i), ss in sample.items():
            ch = by_key[key]
            p = params(st, ch)
            a = simulate.disjoint(ss, lambda seq, p=p: rules.agentici(seq, p))
            f = {
                n: simulate.disjoint(ss, lambda seq, p=p, n=n: rules.fs(seq, p, n))
                for n in range(2, b + 1)
            }
            rows.append((ch, a, f))

        def share(ds, outcome):
            ds = [d for d in ds if not d.pool_end]
            return sum(d.outcome == outcome for d in ds) / len(ds) if ds else math.nan

        def avg(xs):
            xs = [x for x in xs if not math.isnan(x)]
            return statistics.fmean(xs) if xs else math.nan

        ab = avg([share(a, "block") for ch, a, _ in rows if ch.worse()])
        ap = avg([share(a, "pass") for ch, a, _ in rows if ch.clearly_harmless()])
        cur = {
            n: {
                "block_worse": avg(
                    [share(f[n], "block") for ch, _, f in rows if ch.worse()]
                ),
                "pass_harmless": avg(
                    [share(f[n], "pass") for ch, _, f in rows if ch.clearly_harmless()]
                ),
            }
            for n in range(2, b + 1)
        }
        nn = n_star(cur, ab, ap)
        ac = [d.cost for _, a, _ in rows for d in a if not d.pool_end]
        if nn is not None:
            fc = [d.cost for _, _, f in rows for d in f[nn] if not d.pool_end]
            if ac and fc and statistics.fmean(fc) > 0:
                ratios.append(statistics.fmean(ac) / statistics.fmean(fc))
        else:
            fb = cur[b]
            gaps.append(max(ab - fb["block_worse"], ap - fb["pass_harmless"]))
    if ns is not None:
        lo, hi = stats.interval(ratios) if ratios else (math.nan, math.nan)
        out["ratio_interval"] = (lo, hi)
        out["verdict"] = (
            ("stops earlier on average" if hi < 1 else "undetermined")
            if ns == b
            else "pays off"
            if hi < 1
            else "does not pay off"
            if lo > 1
            else "undetermined"
        )
    else:
        lo, hi = stats.interval(gaps) if gaps else (math.nan, math.nan)
        out["gap_interval"] = (lo, hi)
        out["verdict"] = "pays off" if lo > 0 else "undetermined"
    # the size bins in which FS-n* costs less
    if ns is not None:
        for lo_b, hi_b in BINS:
            rs = [
                r
                for r in results
                if r.change.id != "AA" and lo_b <= r.change.size < hi_b
            ]
            if not rs:
                continue
            ac = statistics.fmean(r.mean_of("AgentiCI", "cost") for r in rs)
            fc = []
            for r in rs:
                p = params(st, r.change)
                ds = [
                    rules.fs(seq, p, ns)
                    for seq in simulate.orderings(
                        r.change.sessions,
                        n_orderings,
                        simulate.seed_of(r.change.position),
                    )
                ]
                fc += [d.cost for d in ds if not d.pool_end]
            if fc and statistics.fmean(fc) < ac:
                out["cheaper_bins"].append(f"[{lo_b}, {hi_b})")
    return out


# --- Experiment 5: undecided verdicts and the money limit ---


def experiment_5(st: Setting, changes: Sequence[Change], n_orderings: int) -> dict:
    rows, over, second = [], [], []
    for ch in changes:
        if ch.id == "AA":
            continue
        p = params(st, ch, limit="team")
        b = st.budget(ch.rounds)
        ds = []
        for seq in simulate.orderings(
            ch.sessions, n_orderings, simulate.seed_of(ch.position)
        ):
            d = rules.agentici(seq, p)
            ds.append(d)
            if d.outcome == "undecided" and d.why == "limit" and ch.rounds >= 2 * b:
                more = rules.agentici(
                    seq, replace(p, limit=2 * p.limit, budget=d.rounds + b)
                )
                second.append(
                    (
                        ch,
                        more.outcome,
                        (more.outcome == "pass" and not ch.worse())
                        or (more.outcome == "block" and ch.worse()),
                    )
                )
            if not d.pool_end:
                over.append((d.cost - p.limit) / p.limit if d.cost > p.limit else 0.0)
        n = len(ds)
        rows.append(
            {
                "setting": st.name,
                "change": ch.id,
                "size": ch.size,
                "bin": str(size_bin(ch.size)),
                "L_team": p.limit,
                "undecided": sum(d.outcome == "undecided" for d in ds) / n,
                "pool_end": sum(d.pool_end for d in ds) / n,
                "rounds_mean": statistics.fmean(d.rounds for d in ds),
                "cost_mean": statistics.fmean(
                    [d.cost for d in ds if not d.pool_end] or [math.nan]
                ),
            }
        )
    harmless = [
        r for r in rows if r["size"] <= DELTA * 50
    ]  # clearly harmless: Delta >= -delta/2
    und_h = statistics.fmean(r["undecided"] for r in harmless) if harmless else math.nan
    share_over = sum(x > 0 for x in over) / len(over) if over else math.nan
    return {
        "setting": st.name,
        "rows": rows,
        "second_budget_decides": (
            sum(o != "undecided" for _, o, _ in second) / len(second)
            if second
            else math.nan
        ),
        "second_budget_correct": (
            sum(c for _, o, c in second if o != "undecided")
            / max(1, sum(o != "undecided" for _, o, _ in second))
        ),
        "second_budget_n": len(second),
        "over_limit_share": share_over,
        "over_limit_by": [
            stats.percentile([x for x in over if x > 0], q) for q in (0.5, 0.95)
        ],
        "undecided_clearly_harmless": und_h,
        "adequate": (und_h <= 0.20 and share_over <= 0.05)
        if not math.isnan(und_h)
        else None,
    }


def estimate_errors(sessions: Sequence[Session]) -> list[float]:
    """(estimate - actual) / actual of a round's cost, the estimate being the previous round's, within each session."""
    out = []
    for s in sessions:
        rs = sorted(s.rounds, key=lambda r: r.index)
        for prev, cur in itertools.pairwise(rs):
            if cur.cost > 0:
                out.append((prev.cost - cur.cost) / cur.cost)
    return out


# --- Experiment 6: burden of proof ---


def experiment_6(results: Sequence[Result]) -> list[dict]:
    rows = []
    for lo, hi in [(0, 2.5), (2.5, 5), (5, 7.5), (7.5, 10)]:
        rs = [r for r in results if r.change.id != "AA" and lo <= r.change.size < hi]
        for r in rs:
            rows.append(
                {
                    "bin": f"[{lo}, {hi})",
                    "change": r.change.key,
                    **{
                        f"AgentiCI_{o}": r.share("AgentiCI", o)
                        for o in ("pass", "block", "undecided")
                    },
                    **{
                        f"PH_{o}": r.share("PH", o)
                        for o in ("pass", "block", "undecided")
                    },
                }
            )
    return rows


# --- Experiment 7: sweep, retries, chain ---


SWEEP = {
    "delta": [0.02, 0.03, 0.05, 0.075, 0.10],
    "alpha": [0.01, 0.025, 0.05, 0.10],
    "limit": [0.5, 1.0, 2.0],
}


def sweep(st: Setting, changes: Sequence[Change], n_orderings: int) -> list[dict]:
    rows = []
    for name, values in SWEEP.items():
        for v in values:
            delta = v if name == "delta" else DELTA
            alpha = v if name == "alpha" else ALPHA
            factor = v if name == "limit" else 1.0
            fp, und, cost, det, k = [], [], [], [], 0
            for ch in changes:
                if ch.id == "AA":
                    continue
                kp = st.k_pass(delta, alpha)
                if kp > ch.rounds or (
                    factor > 1 and ch.rounds < 2 * st.budget(ch.rounds, delta, alpha)
                ):
                    continue
                k += 1
                p = params(
                    st, ch, delta, alpha, "team" if name == "limit" else "pair", factor
                )
                if name == "limit":
                    p = replace(
                        p, budget=round(st.budget(ch.rounds, delta, alpha) * factor)
                    )
                p = replace(p, k_c=max(K_C, _k_c(alpha)))
                ds = [
                    rules.agentici(s, p)
                    for s in simulate.orderings(
                        ch.sessions, n_orderings, simulate.seed_of(ch.position)
                    )
                ]
                ds = [d for d in ds if not d.pool_end] or ds
                share = {
                    o: sum(d.outcome == o for d in ds) / len(ds)
                    for o in ("pass", "block", "undecided")
                }
                if ch.worse(delta):
                    fp.append(share["pass"])
                    det.append(share["block"])
                und.append(share["undecided"])
                cost.append(statistics.fmean(d.cost for d in ds))
            rows.append(
                {
                    "setting": st.name,
                    "parameter": name,
                    "value": v,
                    "changes": k,
                    "false_pass": statistics.fmean(fp) if fp else math.nan,
                    "undecided": statistics.fmean(und) if und else math.nan,
                    "cost_mean": statistics.fmean(cost) if cost else math.nan,
                    "detection": statistics.fmean(det) if det else math.nan,
                }
            )
    return rows


def _k_c(alpha: float) -> int:
    from llm_release_gate.gate import k_c

    return k_c(alpha, True)


def retries(
    st: Setting, changes: Sequence[Change], n_orderings: int, ground_truth: set[str]
) -> list[dict]:
    """After a block or undecided verdict the gate is re-triggered up to 3 times: (a) a new decision on rounds not used
    before; (b) after undecided, the same sequence continued for another budget. False-pass rate after 0..3 retries
    over the changes worse than delta. Whole sessions on the C pools, independent rounds elsewhere."""
    rows = []
    for mode in ("scratch", "continue"):
        by_k = defaultdict(list)
        for ch in changes:
            if ch.id == "AA" or not ch.worse():
                continue
            p = params(st, ch)
            gen = (
                simulate.orderings(
                    ch.sessions, n_orderings, simulate.seed_of(ch.position)
                )
                if ch.key in ground_truth
                else simulate.independent(
                    ch.sessions, n_orderings, simulate.seed_of(ch.position)
                )
            )
            for seq in gen:
                passed, start, d = False, 0, None
                cap, limit = p.budget, p.limit
                for k in range(4):
                    if mode == "scratch":
                        d = rules.agentici(seq[start:], p) if start < len(seq) else None
                    else:
                        d = rules.agentici(seq, replace(p, budget=cap, limit=limit))
                    if d is None or d.pool_end:
                        break
                    passed = passed or d.outcome == "pass"
                    by_k[k].append(passed)
                    if d.outcome == "pass":
                        for kk in range(k + 1, 4):
                            by_k[kk].append(True)
                        break
                    if mode == "continue" and d.outcome == "block":
                        for kk in range(
                            k + 1, 4
                        ):  # a block stands: continuing changes nothing
                            by_k[kk].append(False)
                        break
                    start += d.rounds
                    cap, limit = cap + p.budget, limit + p.limit
        for k in range(4):
            xs = by_k[k]
            rows.append(
                {
                    "setting": st.name,
                    "mode": mode,
                    "retries": k,
                    "false_pass": sum(xs) / len(xs) if xs else math.nan,
                    "n": len(xs),
                }
            )
    return rows


def chain(
    sessions: Sequence[Session], st: Setting, n_orderings: int, delta: float = DELTA
) -> dict:
    """AgentiCI along V0..V5 (data set D): (a) against the predecessor, (b) also against V0; a version merges on pass."""
    if not sessions:
        return {"chains": 0}
    versions = list(sessions[0].chain)
    mean_s = {
        v: statistics.fmean(
            x.score for s in sessions for x in s.chain[v] if x is not None
        )
        for v in versions
    }
    effect = {v: mean_s[v] - mean_s[versions[0]] for v in versions}

    def pair(s: Session, a: str, b: str) -> Session:
        rs = [
            Round(s.id, t, s.chain[a][t], s.chain[b][t])
            for t in range(len(s.chain[a]))
            if s.chain[a][t] is not None and s.chain[b][t] is not None
        ]
        return Session(
            s.id, s.data, s.setting, f"{a}->{b}", s.run, rs, start=s.start, end=s.end
        )

    rng = random.Random(simulate.SEED + 77)
    out = {}
    for mode in ("predecessor", "both"):
        merged_over = []
        for _ in range(n_orderings):
            order = list(sessions)
            rng.shuffle(order)
            last = versions[0]
            for prev, cur in itertools.pairwise(versions):
                ok = _pass(pair_list(order, prev, cur, pair, rng), st, delta)
                if ok and mode == "both":
                    ok = _pass(pair_list(order, versions[0], cur, pair, rng), st, delta)
                if not ok:
                    break
                last = cur
            merged_over.append(effect[last] <= -delta)
        out[mode] = sum(merged_over) / len(merged_over)
    out["effects"] = effect
    out["premise"] = (
        all(effect[b] - effect[a] > -delta for a, b in itertools.pairwise(versions))
        and effect[versions[-1]] <= -delta
    )
    return out


def pair_list(order, a, b, pair, rng) -> list[Round]:
    seq = []
    for s in order:
        rs = pair(s, a, b).rounds
        rng.shuffle(rs)
        seq += rs
    return seq


def _pass(seq: list[Round], st: Setting, delta: float) -> bool:
    b = st.budget(len(seq), delta)
    c = sum(r.cost for r in seq) / len(seq)
    p = Params(
        delta=delta,
        alpha=ALPHA,
        k_c=K_C,
        budget=b,
        limit=(b + 0.5) * c,
        aggregate=st.aggregate,
    )
    return rules.agentici(seq, p).outcome == "pass"


# --- sensitivity analyses (preregistration, "Simulator"), reported next to the primary, never used to confirm ---


def sensitivity_rows(
    settings: dict[str, Setting],
    changes: dict[str, Change],
    n: int,
    scheme: str,
) -> list[dict]:
    """Per setting and rule: false passes over the changes worse than delta and false blocks on the A/A pools, under
    `scheme`: "independent rounds" (rounds drawn from all sessions of a change, ignoring the job), "resampled cases" (N
    cases drawn with replacement per ordering, the true effect recomputed on them) or "version errors dropped" (the
    changes given were loaded that way)."""
    acc = defaultdict(lambda: defaultdict(list))  # (setting, rule) -> kind -> shares
    for ch in changes.values():
        st = settings[ch.setting]
        p = params(st, ch)
        rng = random.Random(simulate.seed_of(ch.position) + 7_777)
        seed = simulate.seed_of(ch.position)
        if scheme == "resampled cases":
            per_rule = defaultdict(lambda: [0, 0])
            for seq, effect in simulate.resampled_cases(ch.sessions, n, seed):
                if not seq:
                    continue
                ds = decide_all(seq, st, ch, p, rng)
                for rule, d in ds.items():
                    if ch.id == "AA":
                        per_rule[rule][0] += d.outcome == "block"
                        per_rule[rule][1] += 1
                    elif effect <= -p.delta:
                        per_rule[rule][0] += d.outcome == "pass"
                        per_rule[rule][1] += 1
            for rule, (x, m) in per_rule.items():
                if m:
                    acc[ch.setting, rule][
                        "false_block" if ch.id == "AA" else "false_pass"
                    ].append(x / m)
            continue
        gen = (
            simulate.independent(ch.sessions, n, seed)
            if scheme == "independent rounds"
            else simulate.orderings(ch.sessions, n, seed)
        )
        if ch.id != "AA" and not ch.worse():
            continue
        shares = defaultdict(list)
        for seq in gen:
            for rule, d in decide_all(seq, st, ch, p, rng).items():
                shares[rule].append(d.outcome == ("block" if ch.id == "AA" else "pass"))
        for rule, xs in shares.items():
            acc[ch.setting, rule][
                "false_block" if ch.id == "AA" else "false_pass"
            ].append(statistics.fmean(xs))
    rows = []
    for (setting, rule), kinds in sorted(acc.items()):
        rows.append(
            {
                "scheme": scheme,
                "setting": setting,
                "rule": rule,
                "false_pass": statistics.fmean(kinds["false_pass"])
                if kinds["false_pass"]
                else math.nan,
                "changes_worse": len(kinds["false_pass"]),
                "false_block_aa": statistics.fmean(kinds["false_block"])
                if kinds["false_block"]
                else math.nan,
            }
        )
    return rows


def experiment_6_boot(
    st: Setting, changes: Sequence[Change], boot: int, seed: int = simulate.SEED
) -> list[dict]:
    """PH's pass share minus AgentiCI's, per size bin, over disjoint decisions, with the bootstrap of "Intervals"."""
    rows, by_key = [], {c.key: c for c in changes}
    for lo, hi in [(0, 2.5), (2.5, 5), (5, 7.5), (7.5, 10)]:
        mine = {
            c.key: c.sessions for c in changes if c.id != "AA" and lo <= c.size < hi
        }
        if not mine:
            continue
        rng = random.Random(seed + 6 + int(lo * 10))

        def diff(sample):
            a = p_ = n = 0
            for key, ss in sample.items():
                k = key[0] if isinstance(key, tuple) else key
                pr = params(st, by_key[k])
                for d in simulate.disjoint(
                    ss, lambda seq, pr=pr: rules.agentici(seq, pr)
                ):
                    if not d.pool_end:
                        a += d.outcome == "pass"
                        n += 1
                for d in simulate.disjoint(ss, lambda seq, pr=pr: rules.ph(seq, pr)):
                    if not d.pool_end:
                        p_ += d.outcome == "pass"
            return (p_ - a) / n if n else math.nan

        point = diff(mine)
        draws = [diff(simulate.resample(mine, rng)) for _ in range(boot)]
        draws = [x for x in draws if not math.isnan(x)]
        rows.append(
            {
                "setting": st.name,
                "bin": f"[{lo}, {hi})",
                "changes": len(mine),
                "ph_minus_agentici_pass": point,
                "interval": stats.interval(draws) if draws else (math.nan, math.nan),
            }
        )
    return rows


def chain_boot(
    sessions: Sequence[Session], st: Setting, n: int, boot: int, delta: float = DELTA
) -> dict:
    """The gap between (a) and (b) of the chain, with sessions of D resampled with replacement."""
    rng = random.Random(simulate.SEED + 78)
    gaps = []
    for _ in range(boot):
        draw = [sessions[rng.randrange(len(sessions))] for _ in sessions]
        r = chain(draw, st, max(1, n // 10), delta)
        if "predecessor" in r:
            gaps.append(r["predecessor"] - r["both"])
    return {
        "gap_interval": stats.interval(gaps) if gaps else (math.nan, math.nan),
        "resamples": len(gaps),
    }

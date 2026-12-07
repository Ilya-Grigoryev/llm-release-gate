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
from analysis.pools import ORDER, Round, Session, matched, true_effect, worse_than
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


def bin_label(b: tuple[float, float]) -> str:
    """A half-open size bin as [lo, hi)."""
    return f"[{b[0]:g}, {b[1]:g})"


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
        """The size of the break in points, rounded so that a size of exactly 5 is 5: classes and bins read it alike."""
        return round(-100 * self.effect, 9)

    def worse(self, delta: float = DELTA) -> bool:
        return self.size >= round(100 * delta, 9)

    def clearly_harmless(self, delta: float = DELTA) -> bool:
        return self.size <= round(50 * delta, 9)

    def summary(self, boot: int) -> dict:
        """Size of the pool, its true effect with a 95 % interval resampling whole sessions (preregistration, C), and
        version errors per side."""
        rng = random.Random(simulate.seed_of(self.position) + 3)
        draws = [
            true_effect([rng.choice(self.sessions) for _ in self.sessions])
            for _ in range(boot)
        ]
        return {
            "sessions": len(self.sessions),
            "rounds": self.rounds,
            "c_pair": self.c_pair,
            "true_effect": self.effect,
            "true_effect_interval": stats.interval(draws) if draws else (math.nan, math.nan),
            "version_errors": {
                side: sum(getattr(r, side).version_errors for s in self.sessions for r in s.rounds)
                for side in ("base", "cand")
            },
        }  # fmt: skip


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
    else:  # team: no cap (the gate's own 60 rounds); for S12 and R09 the release is their old version (Sonnet 5.5)
        c_rel = (
            2 * sum(r.base.cost for s in ch.sessions for r in s.rounds) / ch.rounds
            if (ch.setting, ch.id) in SPECIAL
            else st.c_release
        )
        money, cap = (b + 0.5) * c_rel * factor, None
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
    ds = rules.all_rules(seq, p, stored_runs(st, ch, rng, used))
    walls = {s.id: s.wall for s in ch.sessions}
    return {k: replace(d, time=time_of(seq, d, walls)) for k, d in ds.items()}


def time_of(seq: Sequence[Round], d: Decision, walls: dict[str, float]) -> float:
    """The time model of "Definitions": per session the decision uses, its wall time x rounds used from it / 5."""
    used = defaultdict(int)
    for r in seq[: d.rounds]:
        used[r.session] += 1
    return sum(walls.get(s, 0.0) * n / 5 for s, n in used.items())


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


def pooled_mc_se(results: Sequence[Result], rule: str, outcome: str) -> float:
    """Monte Carlo SE of `pooled`'s share: the changes' orderings are independent, each change weighs 1/k."""
    v = [
        stats.mc_se(r.share(rule, outcome), sum(rule in o for o in r.orderings)) ** 2
        for r in results
        if not math.isnan(r.share(rule, outcome))
    ]
    return math.sqrt(sum(v)) / len(v) if v else math.nan


def pooled_se(shares: Sequence[float], n: int | Sequence[int]) -> float:
    """Monte Carlo SE of an equal-weight mean of shares, each over n (or its own n) independent orderings."""
    ns = [n] * len(shares) if isinstance(n, int) else list(n)
    return (
        math.sqrt(sum(stats.mc_se(p, k) ** 2 for p, k in zip(shares, ns, strict=True)))
        / len(shares)
        if shares
        else math.nan
    )


def confirm_bound(results: Sequence[Result], delta: float = DELTA) -> str:
    """Experiment 3's verdict on AgentiCI's bound in one setting: refuted, at its level or undetermined."""
    worse = [r for r in results if r.change.worse(delta) and r.change.id != "AA"]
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
                    "mc_se": pooled_mc_se(worse, rule, "pass"),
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
                        "bin": bin_label(size_bin(r.change.size)),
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
                        "time_mean_s": r.mean_of(rule, "time"),
                        "cost_mean": r.mean_of(rule, "cost"),
                        "cost_median": statistics.median(
                            [d.cost for d in ds if not d.pool_end] or [math.nan]
                        ),
                        **{
                            f"mc_se_{o}": stats.mc_se(
                                sum(d.outcome == o for d in ds) / n, n
                            )
                            for o in ("block", "pass", "undecided")
                        },
                        "disjoint_block": "{}/{}".format(*r.counts(rule, "block")),
                        "disjoint_pass": "{}/{}".format(*r.counts(rule, "pass")),
                        "disjoint_undecided": "{}/{}".format(
                            *r.counts(rule, "undecided")
                        ),
                    }
                )
    return rows


# --- Experiment 2 (pool part): false blocks on the A/A pools of B ---


def false_block_verdict(results: Sequence[Result]) -> str | None:
    """Experiment 2's rule on AgentiCI's false blocks over the disjoint decisions of a setting's A/A pools: at its level
    if the upper Wilson bound is at most 0.05, above if the lower bound exceeds 0.05; None without an A/A pool."""
    xm = [r.counts("AgentiCI", "block") for r in results if r.change.id == "AA"]
    x, m = sum(a for a, _ in xm), sum(b for _, b in xm)
    if not m:
        return None
    lo, hi = stats.wilson(x, m)
    return "at its level" if hi <= 0.05 else "above" if lo > 0.05 else "undetermined"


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
                        "mc_se": pooled_mc_se([r], rule, "block"),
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
        blocks, passes, costs, nb, np_ = [], [], [], [], []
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
                nb.append(len(ds))
            if ch.clearly_harmless():
                passes.append(share_p)
                np_.append(len(ds))
            costs.append(statistics.fmean(d.cost for d in ds))
        out[n] = {
            "block_worse": statistics.fmean(blocks) if blocks else math.nan,
            "block_worse_mc_se": pooled_se(blocks, nb),
            "pass_harmless": statistics.fmean(passes) if passes else math.nan,
            "pass_harmless_mc_se": pooled_se(passes, np_),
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
    ratios, gaps, skipped = [], [], 0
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
        fb = cur[b]
        if any(math.isnan(x) for x in (ab, ap, fb["block_worse"], fb["pass_harmless"])):
            skipped += 1  # the resample drew no change worse than delta, or none clearly harmless
            continue
        nn = n_star(cur, ab, ap)

        def mean_cost(ds_per_change):
            """Every change weighted equally, as the point estimate over the orderings."""
            xs = [
                statistics.fmean(c)
                for c in (
                    [d.cost for d in ds if not d.pool_end] for ds in ds_per_change
                )
                if c
            ]
            return statistics.fmean(xs) if xs else math.nan

        ac = mean_cost([a for _, a, _ in rows])
        if nn is not None:
            fc = mean_cost([f[nn] for _, _, f in rows])
            if not math.isnan(ac) and fc and not math.isnan(fc):
                ratios.append(ac / fc)
        gaps.append(max(ab - fb["block_worse"], ap - fb["pass_harmless"]))
    out["resamples"] = boot
    out["resamples_skipped"] = skipped
    out["resamples_with_n_star"] = len(ratios)
    out["gap"] = max(
        a_block - curves[b]["block_worse"], a_pass - curves[b]["pass_harmless"]
    )
    out["gap_interval"] = stats.interval(gaps) if gaps else (math.nan, math.nan)
    if ns is not None:
        out["ratio"] = (
            a_cost / curves[ns]["cost_mean"] if curves[ns]["cost_mean"] else math.nan
        )
        lo, hi = stats.interval(ratios) if ratios else (math.nan, math.nan)
        out["ratio_interval"] = (lo, hi)
        out["ratio_interval_note"] = (
            None
            if len(ratios) >= boot / 2
            else f"rests on {len(ratios)} of {boot} resamples (n* missing in the rest)"
        )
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
        lo, hi = out["gap_interval"]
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
            # every change weighted equally on both sides, as the point estimates over the orderings
            acs = [x for r in rs if not math.isnan(x := r.mean_of("AgentiCI", "cost"))]
            if not acs:
                continue
            ac = statistics.fmean(acs)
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
                xs = [d.cost for d in ds if not d.pool_end]
                if xs:
                    fc.append(statistics.fmean(xs))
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
                        "pool end" if more.pool_end else more.outcome,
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
                "bin": bin_label(size_bin(ch.size)),
                "L_team": p.limit,
                "undecided": sum(d.outcome == "undecided" for d in ds) / n,
                "mc_se_undecided": stats.mc_se(
                    sum(d.outcome == "undecided" for d in ds) / n, n
                ),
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
    und_h_se = pooled_se([r["undecided"] for r in harmless], n_orderings)
    decides = [o for _, o, _ in second if o != "pool end"]
    decided = [c for _, o, c in second if o in ("pass", "block")]
    share_over = sum(x > 0 for x in over) / len(over) if over else math.nan
    return {
        "setting": st.name,
        "rows": rows,
        "second_budget_decides": (
            sum(o in ("pass", "block") for _, o, _ in second)
            / max(1, sum(o != "pool end" for _, o, _ in second))
        ),
        "second_budget_correct": (
            sum(c for _, o, c in second if o in ("pass", "block"))
            / max(1, sum(o in ("pass", "block") for _, o, _ in second))
        ),
        "second_budget_decides_mc_se": stats.mc_se(
            sum(o in ("pass", "block") for o in decides) / max(1, len(decides)),
            len(decides),
        ),
        "second_budget_correct_mc_se": stats.mc_se(
            sum(decided) / max(1, len(decided)), len(decided)
        ),
        "second_budget_pool_end": sum(o == "pool end" for _, o, _ in second),
        "second_budget_n": len(second),
        "over_limit_share": share_over,
        "over_limit_by": [
            stats.percentile([x for x in over if x > 0], q) for q in (0.5, 0.95)
        ],
        "undecided_clearly_harmless": und_h,
        "undecided_clearly_harmless_mc_se": und_h_se,
        "adequate": (und_h <= 0.20 and share_over <= 0.05)
        if not math.isnan(und_h)
        else None,
    }


def estimate_errors(sessions: Sequence[Session]) -> list[float]:
    """(estimate - actual) / actual of a round's cost, the estimate being the previous round's, within each session."""
    out = []
    for s in sessions:
        series = [[r.cost for r in sorted(s.rounds, key=lambda r: r.index)]]
        if s.chain:  # D: every version's repetitions, in order
            series = [[x.cost for x in v if x is not None] for v in s.chain.values()]
        for costs in series:
            for prev, cur in itertools.pairwise(costs):
                if cur > 0:
                    out.append((prev - cur) / cur)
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
                        f"{rule}_{o}{se}": (
                            stats.mc_se(r.share(rule, o), len(r.orderings))
                            if se
                            else r.share(rule, o)
                        )
                        for rule in ("AgentiCI", "PH")
                        for o in ("pass", "block", "undecided")
                        for se in ("", "_mc_se")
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
                share = {
                    o: sum(d.outcome == o for d in ds) / len(ds)
                    for o in ("pass", "block", "undecided")
                }
                if ch.worse(delta):
                    fp.append(share["pass"])
                    det.append(share["block"])
                und.append(share["undecided"])
                cost.append(
                    statistics.fmean(
                        [d.cost for d in ds if not d.pool_end] or [math.nan]
                    )
                )
            rows.append(
                {
                    "setting": st.name,
                    "parameter": name,
                    "value": v,
                    "changes": k,
                    "false_pass": statistics.fmean(fp) if fp else math.nan,
                    "false_pass_mc_se": pooled_se(fp, n_orderings),
                    "undecided": statistics.fmean(und) if und else math.nan,
                    "undecided_mc_se": pooled_se(und, n_orderings),
                    "cost_mean": statistics.fmean(cost) if cost else math.nan,
                    "detection": statistics.fmean(det) if det else math.nan,
                    "detection_mc_se": pooled_se(det, n_orderings),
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
        by_k = defaultdict(
            lambda: defaultdict(list)
        )  # retries -> change -> passed, per ordering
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
            whole = ch.key in ground_truth
            for seq in gen:
                passed, done, start = False, False, 0
                cap, limit = p.budget, p.limit
                for k in range(4):
                    if not done:
                        if mode == "scratch":
                            d = (
                                rules.agentici(seq[start:], p)
                                if start < len(seq)
                                else None
                            )
                        else:
                            d = rules.agentici(seq, replace(p, budget=cap, limit=limit))
                        if d is None or d.pool_end:
                            done = (
                                True  # no rounds left for this retry: the state stays
                            )
                        else:
                            passed = d.outcome == "pass"
                            done = passed or (
                                mode == "continue" and d.outcome == "block"
                            )
                            if mode == "scratch":
                                used = seq[start : start + d.rounds]
                                if (
                                    whole and used
                                ):  # C pools: the next decision starts at an untouched session
                                    last = used[-1].session
                                    start += d.rounds
                                    while (
                                        start < len(seq) and seq[start].session == last
                                    ):
                                        start += 1
                                else:
                                    start += d.rounds
                            cap, limit = cap + p.budget, limit + p.limit
                    by_k[k][ch.key].append(passed)
        for k in range(4):
            per = [
                sum(xs) / len(xs) for xs in by_k[k].values()
            ]  # every change weighted equally
            rows.append(
                {
                    "setting": st.name,
                    "mode": mode,
                    "retries": k,
                    "false_pass": statistics.fmean(per) if per else math.nan,
                    "mc_se": pooled_se(per, [len(xs) for xs in by_k[k].values()]),
                    "changes": len(per),
                    "n": sum(len(xs) for xs in by_k[k].values()),
                }
            )
    return rows


def chain(
    sessions: Sequence[Session], st: Setting, n_orderings: int, delta: float = DELTA
) -> dict:
    """AgentiCI along V0..V5 (data set D): (a) against the predecessor, (b) also against V0; a version merges on pass."""
    if not sessions:
        return {"chains": 0}
    versions = max((list(s.chain) for s in sessions), key=len)  # the full chain
    sessions = [
        s for s in sessions if list(s.chain) == versions
    ]  # a session lacking a version is left out
    mean_s = {
        v: statistics.fmean(
            x.score for s in sessions for x in s.chain[v] if x is not None
        )
        for v in versions
    }
    effect = {v: mean_s[v] - mean_s[versions[0]] for v in versions}

    def pair(s: Session, a: str, b: str) -> Session:
        rs = [
            r
            for t in range(len(s.chain[a]))
            if s.chain[a][t] is not None
            and s.chain[b][t] is not None
            and (r := matched(f"{s.id}:{a}>{b}", t, s.chain[a][t], s.chain[b][t]))
            is not None
        ]

        return Session(
            s.id, s.data, s.setting, f"{a}->{b}", s.run, rs, start=s.start, end=s.end
        )

    rng = random.Random(simulate.SEED + 77)
    merged = {"predecessor": [], "both": []}
    for _ in range(n_orderings):
        # one draw per ordering, shared by both modes ("the same orderings for every rule"): the order of the sessions
        # (a copy of a session already drawn is skipped) and the order of the repetitions within each session
        order = list({s.id: s for s in sessions}.values())
        rng.shuffle(order)
        perm = {
            s.id: rng.sample(
                range(len(s.chain[versions[0]])), len(s.chain[versions[0]])
            )
            for s in order
        }
        seqs: dict[tuple[str, str], list[Round]] = {}

        def seq(a: str, b: str, seqs=seqs, order=order, perm=perm) -> list[Round]:
            if (a, b) not in seqs:
                rs = []
                for s in order:
                    by_t = {r.index: r for r in pair(s, a, b).rounds}
                    rs += [by_t[t] for t in perm[s.id] if t in by_t]
                seqs[a, b] = rs
            return seqs[a, b]

        for mode in ("predecessor", "both"):
            last = versions[0]  # the last version merged
            for prev, cur in itertools.pairwise(versions):
                ok = _pass(seq(prev, cur), st, delta)
                if ok and mode == "both":
                    ok = _pass(seq(versions[0], cur), st, delta)
                if not ok:
                    break
                last = cur
            merged[mode].append(versions.index(last))
    out = {
        mode: sum(worse_than(effect[versions[i]], delta) for i in xs) / len(xs)
        for mode, xs in merged.items()
    }  # the share of chains that merge more than delta of degradation against V0
    out[
        "last_merged_effect_points"
    ] = {  # the registered measure: true effect of the last merged version against V0
        mode: statistics.fmean(100 * effect[versions[i]] for i in xs)
        for mode, xs in merged.items()
    }
    out["last_merged_version"] = {
        mode: {versions[i]: xs.count(i) / len(xs) for i in sorted(set(xs))}
        for mode, xs in merged.items()
    }
    out["both_never_more"] = all(  # (b) never merges a later version than (a)
        b <= a for a, b in zip(merged["predecessor"], merged["both"], strict=True)
    )
    out["effects"] = effect
    out["premise"] = all(
        not worse_than(effect[b] - effect[a], delta)
        for a, b in itertools.pairwise(versions)
    ) and worse_than(effect[versions[-1]], delta)
    return out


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
                    elif worse_than(effect, p.delta):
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
            """PH's pass share minus AgentiCI's, each change weighted equally ("Intervals")."""
            per_change = []
            for key, ss in sample.items():
                k = key[0] if isinstance(key, tuple) else key
                pr = params(st, by_key[k])
                ag = [
                    d
                    for d in simulate.disjoint(
                        ss, lambda seq, pr=pr: rules.agentici(seq, pr)
                    )
                    if not d.pool_end
                ]
                ph_ = [
                    d
                    for d in simulate.disjoint(ss, lambda seq, pr=pr: rules.ph(seq, pr))
                    if not d.pool_end
                ]
                if ag and ph_:
                    per_change.append(
                        sum(d.outcome == "pass" for d in ph_) / len(ph_)
                        - sum(d.outcome == "pass" for d in ag) / len(ag)
                    )
            return statistics.fmean(per_change) if per_change else math.nan

        point = diff(mine)

        def draw(mine=mine, rng=rng):
            if (
                st.name == "tel"
            ):  # B = R: a decision can need every session; only the changes are resampled
                keys = list(mine)
                return {
                    (k, i): mine[k]
                    for i, k in enumerate(rng.choice(keys) for _ in keys)
                }
            return simulate.resample(mine, rng)

        draws = [diff(draw()) for _ in range(boot)]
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


def bin_rows(
    rows: list[dict], keys: Sequence[str], values: Sequence[str]
) -> list[dict]:
    """Per (keys..., size bin): the mean of each value over the changes in the bin, every change weighted equally, with
    the number of changes the cell rests on (Fig. 3's and Experiment 5's size bins). A Monte Carlo SE column combines
    as the SE of that equal-weight mean: sqrt(sum of squares) / k."""
    groups = defaultdict(list)
    for r in rows:
        groups[(*(r[k] for k in keys), r["bin"])].append(r)
    out = []
    for key, rs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        row = dict(zip((*keys, "bin"), key, strict=True))
        row["changes"] = len(rs)
        for v in values:
            xs = [
                r[v] for r in rs if not (isinstance(r[v], float) and math.isnan(r[v]))
            ]
            if "mc_se" in v:
                row[v] = math.sqrt(sum(x * x for x in xs)) / len(xs) if xs else math.nan
            else:
                row[v] = statistics.fmean(xs) if xs else math.nan
        out.append(row)
    return out


def table_9b_aa_b5(
    settings: dict[str, Setting], changes: dict[str, Change]
) -> list[dict]:
    """Experiment 2: the simulated user and receipts with two calls are not in the drift job; their Table 9b cells come
    from the 4 A/A sessions of B, one decision per session at B = 5 (descriptive)."""
    rows = []
    for name in ("chat", "rc2"):
        ch = changes.get(f"{name}/AA")
        if ch is None:
            continue
        st = settings[name]
        p = replace(params(st, ch), budget=5, limit=None)  # stopped at 5 rounds, as Q4
        rng = random.Random(simulate.SEED + 2)
        per_rule = defaultdict(list)
        for s in ch.sessions:
            seq = sorted(s.rounds, key=lambda r: r.index)
            for rule, d in decide_all(seq, st, ch, p, rng).items():
                per_rule[rule].append(d.outcome == "block")
        for rule, xs in sorted(per_rule.items()):
            lo, hi = stats.wilson(sum(xs), len(xs))
            rows.append(
                {
                    "setting": name,
                    "rule": rule,
                    "false_block": sum(xs) / len(xs),
                    "x": sum(xs),
                    "n": len(xs),
                    "wilson_low": lo,
                    "wilson_high": hi,
                    "note": "descriptive: one decision per A/A session of B at B = 5",
                }
            )
    return rows


def cost_rounds_rows(results_by_setting: dict[str, list[Result]]) -> list[dict]:
    """Fig. 4's numbers per setting and rule: median and mean cost and rounds per decision, and detection over the
    changes worse than delta."""
    rows = []
    for setting, rs in sorted(results_by_setting.items()):
        changes_ = [r for r in rs if r.change.id != "AA"]
        names = sorted({n for r in changes_ for o in r.orderings for n in o})
        for n in names:
            ds = [
                o[n]
                for r in changes_
                for o in r.orderings
                if n in o and not o[n].pool_end
            ]
            worse = [r.share(n, "block") for r in changes_ if r.change.worse()]
            if not ds:
                continue
            rows.append(
                {
                    "setting": setting,
                    "rule": n,
                    "cost_median": statistics.median(d.cost for d in ds),
                    "cost_mean": statistics.fmean(d.cost for d in ds),
                    "rounds_median": statistics.median(d.rounds for d in ds),
                    "rounds_mean": statistics.fmean(d.rounds for d in ds),
                    "time_mean_s": statistics.fmean(d.time for d in ds),
                    "detection_worse": statistics.fmean(worse) if worse else math.nan,
                    "changes": len(changes_),
                }
            )
    return rows


def replication(
    main: dict[str, str],
    held_out: dict[str, str],
    decisive: Sequence[str] = ("refuted", "at its level"),
) -> dict[str, str]:
    """Experiment 10's outcome per setting: replicated, contradicted, not replicated (underpowered); with a main verdict
    that is not decisive (undetermined, descriptive) both are reported and no replication is claimed."""
    out = {}
    for s, v in main.items():
        e = held_out.get(s)
        if e is None or e not in (*decisive, "undetermined"):
            out[s] = "no held-out data" if e is None else f"no held-out verdict ({e})"
        elif v not in decisive:
            out[s] = f"main {v}, held-out {e}: no replication claimed"
        elif e == v:
            out[s] = "replicated"
        elif e in decisive:
            out[s] = "contradicted"
        else:
            out[s] = "not replicated (underpowered)"
    return out

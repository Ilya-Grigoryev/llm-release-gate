"""Data set A, the drift job (study/drift-job.md): Experiment 1 (Q1 independence of rounds, variance split and design
effect; Q2 shifts that hit two versions differently; Q3 jumps), Experiment 2's drift part (Q4 false blocks in one job and
apart, the validity window) and Experiment 9 (stress: the worst jobs)."""

import json
import math
import random
import statistics
import warnings
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from scipy.stats import f as f_dist
from scipy.stats import ttest_rel

from analysis import rules, stats
from analysis.pools import (
    Round,
    Side,
    cases_of,
    matched,
    read,
    set_cases,
    side,
    worse_than,
)
from llm_release_gate.prices import load_prices

SETTINGS = {
    "workbench-support": "solo",
    "receipt-intake": "rc1",
    "telecom-support": "tel",
}  # pipeline of each repository's drift job: support, sroie-image, telecom
GAP_BINS = [
    (0, 0.5),
    (0.5, 18),
    (18, 30),
    (30, 54),
    (54, 168),
    (168, 336),
    (336, math.inf),
]
BOOT_SEED = 20261124


@dataclass
class Pair:
    """One pair of one drift job: its kept repetitions (side b, side c), hashes and models."""

    job: str  # repository/run id
    kind: str  # same, change
    start: float  # POSIX seconds of the job's start
    rounds: list[Round]
    reps_b: int
    reps_c: int
    hashes: dict[str, set] = field(
        default_factory=dict
    )  # side -> {(config, set, requested_model)}
    models: list[str] = field(default_factory=list)
    raw: list[tuple[Side, Side]] = field(
        default_factory=list
    )  # each side over its own usable cases, kept repetitions
    dropped: str | None = None
    job_start: float | None = (
        None  # earliest record over the job's pairs (drift-job.md, "Day")
    )

    @property
    def complete(self) -> bool:
        return self.reps_b == 5 and self.reps_c == 5


def _drift_side(recs: dict[str, dict | None], prices) -> Side | None:
    """drift-job.md, "Exclusions": a repetition with more than 10 % of cases without an error-free record is dropped;
    otherwise S is taken over the cases that have one."""
    ok = {
        c
        for c, r in recs.items()
        if r is not None and r.get("error") is None and r.get("score") is not None
    }
    if len(recs) - len(ok) > 0.1 * len(recs):
        return None
    return side(recs, ok, prices)


def load_drift(root: Path, apps: Path) -> tuple[dict[str, list[Pair]], list[Pair]]:
    """repository -> kept pairs of the scheduled drift jobs (manual runs are smoke tests and are left out), and the
    pairs dropped because a side shows another config_hash, set_hash or requested_model than its side type."""
    out: dict[str, list[Pair]] = defaultdict(list)
    prices = {}
    by_set = set_cases(sorted(root.glob("*/*/*/*/*/*.jsonl")))
    for run_json in sorted(
        root.glob("*/*/run.json")
    ):  # a scheduled job that wrote no meta.json (killed by its timeout)
        repo, run = run_json.parts[-3], run_json.parts[-2]
        info = _object(run_json)
        metas = sorted(run_json.parent.glob("*/meta.json"))
        if info is None:  # its time from the pairs' starts, if a meta.json has them
            starts = [
                datetime.fromisoformat(x["start"]).timestamp()
                for m in metas
                for x in (_object(m) or {}).get("pairs", [])
                if x.get("start")
            ]
            out[repo].append(
                Pair(f"{repo}/{run}", "job", min(starts, default=math.nan), [], 0, 0, dropped="run.json unreadable")
            )  # fmt: skip
            continue
        if info.get("event") == "schedule" and not metas:
            begun = _started(info)
            out[repo].append(
                Pair(
                    f"{repo}/{run}",
                    "job",
                    begun,
                    [],
                    0,
                    0,
                    dropped="no meta.json: the job did not finish or its artifact was not copied",
                )
            )
    for meta_path in sorted(root.glob("*/*/*/meta.json")):
        repo, run = meta_path.parts[-4], meta_path.parts[-3]
        info_path = meta_path.parents[1] / "run.json"
        info = _object(info_path) if info_path.is_file() else {}
        if info is None or info.get("event") != "schedule":
            continue  # unreadable: reported above
        prices.setdefault(repo, load_prices(apps / repo / "prices.yaml"))
        meta = _object(meta_path)
        if meta is None:
            out[repo].append(
                Pair(f"{repo}/{run}", "job", _started(info), [], 0, 0, dropped="meta.json unreadable")
            )  # fmt: skip
            continue
        for p in meta.get("pairs", []):
            pdir = next((meta_path.parent / p["pair"]).glob("*"), None)
            begun = datetime.fromisoformat(p["start"]).timestamp()
            base, cand = (
                (read(pdir / "base.jsonl"), read(pdir / "candidate.jsonl"))
                if pdir
                else ([], [])
            )
            if not any(
                r.get("error") is None and r.get("score") is not None
                for r in base + cand
            ):  # a job that produced no usable records is dropped, and reported with its time
                why = "no usable record" if pdir else "no records"
                out[repo].append(
                    Pair(f"{repo}/{run}", p["pair"], begun, [], 0, 0, dropped=why)
                )
                continue
            cases = cases_of(base + cand, by_set)
            last_b = {(r.get("case"), r.get("rep")): r for r in base}
            last_c = {(r.get("case"), r.get("rep")): r for r in cand}
            rounds, raw, rb, rc_ = [], [], 0, 0
            for t in range(5):
                sb = _drift_side({c: last_b.get((c, t)) for c in cases}, prices[repo])
                sc = _drift_side({c: last_c.get((c, t)) for c in cases}, prices[repo])
                rb, rc_ = rb + (sb is not None), rc_ + (sc is not None)
                r = (
                    matched(f"{repo}/{run}/{p['pair']}", t, sb, sc)
                    if sb and sc
                    else None
                )
                if r:
                    rounds.append(r)
                    raw.append((sb, sc))
            sides = [x for pair in raw for x in pair]
            start = (
                min(x.start for x in sides)
                if sides
                else datetime.fromisoformat(p["start"]).timestamp()
            )  # the earliest record of the pair
            hashes = {
                s: {
                    (r.get("config_hash"), r.get("set_hash"), r.get("requested_model"))
                    for r in rs
                    if r.get("error") is None
                }
                for s, rs in (("b", base), ("c", cand))
            }
            models = sorted({r.get("model") for r in base + cand if r.get("model")})
            out[repo].append(
                Pair(
                    f"{repo}/{run}",
                    p["pair"],
                    start,
                    rounds,
                    rb,
                    rc_,
                    hashes,
                    models,
                    raw,
                )
            )
    for ps in out.values():  # the job's start: its earliest record over all its pairs
        first = defaultdict(lambda: math.inf)
        for p in ps:
            if p.rounds:
                first[p.job] = min(first[p.job], p.start)
        for p in ps:
            p.job_start = first.get(p.job, p.start)
    for ps in (
        out.values()
    ):  # one config_hash, set_hash and requested_model per side type, else dropped
        canon = {}
        for kind in ("same", "change"):
            for sd in ("b", "c"):
                seen = defaultdict(int)
                for p in ps:
                    if p.kind == kind:
                        for h in p.hashes.get(sd, ()):
                            seen[h] += 1
                if seen:
                    canon[kind, sd] = max(seen, key=seen.get)
        for p in ps:
            if any(
                p.hashes.get(sd, set()) - {canon.get((p.kind, sd))} for sd in ("b", "c")
            ):
                p.dropped = "config, set or requested model differs"
    return {repo: [p for p in ps if not p.dropped] for repo, ps in out.items()}, [
        p for ps in out.values() for p in ps if p.dropped
    ]


# drift-job.md, "Duration": 25.11.2026 to 05.01.2027; support and receipts at 02:23 and 14:23 UTC, telecom Mon and Thu
FIRST, LAST = date(2026, 11, 25), date(2027, 1, 5)
SLOTS = {
    "workbench-support": (2, range(7)),
    "receipt-intake": (2, range(7)),
    "telecom-support": (1, (0, 3)),
}


def jobs_report(root: Path) -> dict:
    """Per repository: scheduled jobs registered, jobs started (a run.json with event "schedule") and the dates GitHub
    created the first and the last. A slot GitHub never started leaves no run.json: after the series, registered minus
    started counts them; before its end, jobs are created hours to more than a day after their slot."""
    out = {}
    for repo, (per_day, days) in SLOTS.items():
        infos = [
            x
            for f in sorted((root / repo).glob("*/run.json"))
            if (x := _object(f)) and x.get("event") == "schedule"
        ]
        created = sorted(
            datetime.fromisoformat(x["created_at"]).date().isoformat()
            for x in infos
            if x.get("created_at")
        )
        out[repo] = {
            "registered": sum(
                (FIRST + timedelta(i)).weekday() in days
                for i in range((LAST - FIRST).days + 1)
            )
            * per_day,
            "started": len(infos),
            "first_created": created[0] if created else None,
            "last_created": created[-1] if created else None,
        }
    return out


def _object(path: Path) -> dict | None:
    """A JSON object from a file; None if it is unreadable or not an object."""
    try:
        x = json.loads(path.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    return x if isinstance(x, dict) else None


def _started(info: dict) -> float:
    t = info.get("run_started_at") or info.get("created_at")
    return datetime.fromisoformat(t).timestamp() if t else math.nan


def hash_report(pairs: list[Pair]) -> dict[str, int]:
    """drift-job.md: each setting must show one config_hash, set_hash and requested_model per side type."""
    seen = defaultdict(set)
    for p in pairs:
        for s, hs in p.hashes.items():
            seen[p.kind, s] |= hs
    return {f"{k}/{s}": len(v) for (k, s), v in seen.items()}


def bin_of(gap: float) -> tuple[float, float]:
    return next(b for b in GAP_BINS if b[0] <= gap < b[1])


def day_of(p: Pair) -> str:
    """The UTC date of the job's start (drift-job.md, "Day")."""
    t = p.start if p.job_start is None else p.job_start
    return datetime.fromtimestamp(t, UTC).date().isoformat()


def hour_of(p: Pair) -> int:
    t = p.start if p.job_start is None else p.job_start
    return datetime.fromtimestamp(t, UTC).hour


# --- Q1: independence of rounds ---


def anova(groups: list[list[float]]) -> tuple[float, float, float, int]:
    """One-way ANOVA with equal group sizes: MSB, MSW, F, J."""
    j, n = len(groups), len(groups[0])
    grand = statistics.fmean(x for g in groups for x in g)
    means = [statistics.fmean(g) for g in groups]
    msb = n * sum((m - grand) ** 2 for m in means) / (j - 1)
    msw = sum((x - m) ** 2 for g, m in zip(groups, means, strict=True) for x in g) / (
        j * (n - 1)
    )
    f = (
        msb / msw if msw > 0 else math.inf if msb > 0 else math.nan
    )  # no variance at all: F undefined
    return msb, msw, f, j


def icc(groups: list[list[float]], level: float = 0.95) -> dict:
    """rho_D = (F - 1) / (F + 4), truncated at 0, with its exact interval from the F distribution (Searle); the F test
    of no group effect."""
    msb, msw, f, j = anova(groups)
    d1, d2 = j - 1, 4 * j
    a = (1 - level) / 2
    fl = f / f_dist.ppf(1 - a, d1, d2)
    fu = f / f_dist.ppf(a, d1, d2)

    def r(x):  # a perfect group effect (MSW = 0) is rho = 1
        return (
            1.0
            if math.isinf(x)
            else math.nan
            if math.isnan(x)
            else max(0.0, (x - 1) / (x + 4))
        )

    return {
        "rho": r(f),
        "low": r(fl),
        "high": r(fu),
        "F": f,
        "p": float(f_dist.sf(f, d1, d2)),
        "jobs": j,
        "tau2": max(0.0, (msb - msw) / 5),
    }


def diffs(p: Pair) -> list[float]:
    """D_t, each side's S over its own usable cases (drift-job.md, "Measures")."""
    return [c.score - b.score for b, c in p.raw]


def q1(pairs: list[Pair]) -> dict:
    out = {}
    for kind in ("same", "change"):
        groups = [diffs(p) for p in pairs if p.kind == kind and p.complete]
        if len(groups) >= 3:
            out[kind] = icc(groups)
    decided = [v for v in out.values()]
    if decided and all(v["high"] < 0.10 for v in decided):
        verdict = "independent"
    elif any(v["p"] < 0.05 and v["rho"] >= 0.10 for v in decided):
        verdict = "large"
    else:
        verdict = "undetermined"
    out["verdict"] = verdict
    return out


def design_effect(pairs: list[Pair]) -> dict:
    """Var(D_t) over the unchanged pairs against sum_i Var(d_i) / N^2."""
    same = [p for p in pairs if p.kind == "same" and p.complete]
    ds = [x for p in same for x in diffs(p)]
    per_case = defaultdict(list)
    for p in same:
        for r in p.rounds:
            for c in r.base.scores.keys() & r.cand.scores.keys():
                per_case[c].append(r.cand.scores[c] - r.base.scores[c])
    n = len(per_case)
    if len(ds) < 2 or not n:
        return {}
    indep = sum(statistics.variance(v) for v in per_case.values() if len(v) > 1) / n**2
    var_d = statistics.variance(ds)
    return {
        "var_D": var_d,
        "independent_cases": indep,
        "ratio": var_d / indep if indep else math.nan,
    }


def _reml(df, y: str, with_day: bool) -> dict:
    """REML fit of y = mu + time of day + day + job within day + side within job + run (telecom: no day level)."""
    import numpy as np
    import statsmodels.formula.api as smf

    vc = (
        {"job": "0 + C(job)", "side": "0 + C(side)"}
        if with_day
        else {"side": "0 + C(side)"}
    )
    fixed = f"{y} ~ C(tod)" if df["tod"].nunique() > 1 else f"{y} ~ 1"
    # statsmodels' warnings carry numbers fitted on the data: they are caught here and only counted, never printed
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            m = smf.mixedlm(
                fixed,
                df,
                groups=df["day" if with_day else "job"],
                vc_formula=vc,
                re_formula="1",
            ).fit(reml=True)
        except (
            ValueError,
            np.linalg.LinAlgError,
        ):  # a singular fit is reported, its message is not
            return {"error": "the fit failed", "warnings": len(caught)}
    parts = {("day" if with_day else "job"): float(m.cov_re.iloc[0, 0])}
    for name, v in zip(m.model.exog_vc.names, m.vcomp, strict=True):
        parts[name] = float(v)
    parts["run"] = float(m.scale)
    total = sum(parts.values())
    shares = {k: v / total for k, v in parts.items()} if total else {}
    rho_s = sum(v for k, v in shares.items() if k != "run")
    return {
        "variance": parts,
        "shares": shares,
        "rho_S": rho_s,
        "ess": 5 / (1 + 4 * rho_s),
        "converged": bool(m.converged),
        "warnings": len(caught),
    }


def variance_split(pairs: list[Pair], with_day: bool = True, boot: int = 0) -> dict:
    """Q1's variance split (Table 10): the run scores S of the unchanged pair, by REML, with bootstrap intervals over
    days for each share, rho_S and its effective sample size; the same split for the pass rate of each check that
    varies, the checks without variance counted and those whose between-job share (day and job) is above one half
    named."""
    import pandas as pd

    names = sorted(
        {
            check
            for p in pairs
            for b, c in p.raw
            for side in (b, c)
            for _c, check in side.hits
        }
    )
    column = {check: f"chk_{i}" for i, check in enumerate(names)}
    rows = []
    for p in pairs:
        if p.kind != "same" or not p.complete:
            continue
        for b, c in p.raw:
            for s, x in (("b", b), ("c", c)):
                rates = defaultdict(list)
                for (_case, check), v in x.hits.items():
                    if v is not None:
                        rates[check].append(float(v))
                rows.append(
                    {
                        "S": x.score,
                        "day": day_of(p),
                        "job": p.job,
                        "side": f"{p.job}/{s}",
                        "tod": "night" if hour_of(p) < 6 or hour_of(p) >= 18 else "day",
                        **{column[k]: statistics.fmean(v) for k, v in rates.items()},
                    }
                )
    if len(rows) < 20:
        return {}
    df = pd.DataFrame(rows)
    out = _reml(df, "S", with_day)
    if boot and "error" not in out:
        rng = random.Random(BOOT_SEED + 1)
        days = sorted(df["day"].unique())
        draws = defaultdict(list)
        for _ in range(boot):
            parts = []
            for k, d in enumerate(rng.choice(days) for _ in days):
                x = df[df["day"] == d].copy()
                for col in ("day", "job", "side"):
                    x[col] = x[col] + f"#{k}"
                parts.append(x)
            fit = _reml(pd.concat(parts), "S", with_day)
            if "error" in fit:
                continue
            for name, v in fit["shares"].items():
                draws[name].append(v)
            draws["rho_S"].append(fit["rho_S"])
        out["intervals"] = {k: stats.interval(v) for k, v in draws.items()}
        out["intervals"]["ess"] = tuple(
            5 / (1 + 4 * r) for r in reversed(out["intervals"].get("rho_S", (0, 0)))
        )
        out["resamples"] = len(draws["rho_S"])
    flat, between = 0, []
    for check in names:
        col = column[check]
        if col not in df or df[col].nunique() <= 1:
            flat += 1
            continue
        fit = _reml(df.dropna(subset=[col]), col, with_day)
        if "error" in fit:
            continue
        share = sum(v for k, v in fit["shares"].items() if k in ("day", "job"))
        if share > 0.5:
            between.append(check)
    out["checks"] = {
        "without_variance": flat,
        "between_job_over_half": between,
        "checks": len(names),
    }
    return out


# --- Q2 and Q3 ---


def q2(pairs: list[Pair], boot: int) -> dict:
    jobs = defaultdict(dict)
    for p in pairs:
        if p.complete:
            jobs[p.job][p.kind] = p
    both = [j for j, v in jobs.items() if "same" in v and "change" in v]
    if len(both) < 3:
        return {}
    ch = icc([diffs(jobs[j]["change"]) for j in both])
    co = icc([diffs(jobs[j]["same"]) for j in both])
    days = defaultdict(list)
    for j in both:
        days[day_of(jobs[j]["same"])].append(j)
    rng = random.Random(BOOT_SEED + 2)
    diff = []
    keys = sorted(days)
    for _ in range(boot):
        draw = [j for d in (rng.choice(keys) for _ in keys) for j in days[d]]
        if len(draw) < 3:
            continue
        diff.append(
            icc([diffs(jobs[j]["change"]) for j in draw])["tau2"]
            - icc([diffs(jobs[j]["same"]) for j in draw])["tau2"]
        )
    lo, hi = stats.interval(diff) if diff else (math.nan, math.nan)
    verdict = (
        "moves with the session"
        if ch["p"] < 0.05 and lo > 0
        else "does not move"
        if ch["high"] < 0.10
        else "undetermined"
    )
    return {
        "change": ch,
        "control": co,
        "tau2_diff_interval": (lo, hi),
        "verdict": verdict,
    }


def q3(pairs: list[Pair], window_days: int) -> dict:
    """Job means of the unchanged pair over the series and the jumps (median +- 3 x 1.4826 x MAD of the other jobs
    within the window); night against afternoon, paired by date."""
    same = sorted(
        (p for p in pairs if p.kind == "same" and min(p.reps_b, p.reps_c) >= 3),
        key=lambda p: p.start,
    )
    means = [
        (p, statistics.fmean(x.score for r in p.rounds for x in (r.base, r.cand)))
        for p in same
    ]
    jumps = []
    for i, (p, m) in enumerate(means):
        others = [
            mm
            for j, (q, mm) in enumerate(means)
            if j != i and abs(q.start - p.start) <= window_days * 86400
        ]
        if not others:
            continue
        med = statistics.median(others)
        mad = statistics.median(abs(x - med) for x in others)
        # with MAD = 0 the mean absolute deviation takes its place in 3 x 1.4826 x MAD (drift-job.md, Q3)
        dev = mad if mad > 0 else statistics.fmean(abs(x - med) for x in others)
        spread = 1.4826 * dev
        if (spread > 0 and abs(m - med) > 3 * spread) or (spread == 0 and m != med):
            prev = means[i - 1][0].models if i else []
            jumps.append(
                {
                    "job": p.job,
                    "hour": hour_of(p),
                    "models": p.models,
                    "models_before": prev,
                }
            )
    # night against afternoon by the job's start; night is 18:00-06:00 UTC; a date is paired only with exactly one
    # job of each class, and the dates that are not are reported, never overwritten
    by_day = defaultdict(lambda: defaultdict(list))
    for p, m in means:
        by_day[day_of(p)][
            "night" if hour_of(p) < 6 or hour_of(p) >= 18 else "day"
        ].append(m)
    paired = [
        (v["night"][0], v["day"][0])
        for v in by_day.values()
        if len(v["night"]) == 1 and len(v["day"]) == 1
    ]
    unpaired = {d: {k: len(v[k]) for k in ("night", "day")} for d, v in sorted(by_day.items())
                if not (len(v["night"]) == 1 and len(v["day"]) == 1)}  # fmt: skip
    t = ttest_rel(*zip(*paired, strict=True)) if len(paired) >= 3 else None
    return {
        "series": [(p.job, p.start, m) for p, m in means],
        "jumps": jumps,
        "unpaired_dates": unpaired,
        "excluded_pairs": sum(
            p.kind == "same" and min(p.reps_b, p.reps_c) < 3 for p in pairs
        ),
        "night_vs_day": None
        if t is None
        else {"t": float(t.statistic), "p": float(t.pvalue), "days": len(paired)},
    }


# --- Q4 and Experiment 9 ---


def decide(
    rounds_: list[Round], p: rules.Params, stored: list[float]
) -> dict[str, rules.Decision]:
    return rules.all_rules(rounds_[:5], p, stored)


def q4(pairs: list[Pair], p: rules.Params, setting: str, boot: int) -> dict:
    """False blocks of every rule on the unchanged pairs: in one job, and apart by the gap between the two sides."""
    same = sorted(
        (x for x in pairs if x.kind == "same" and min(x.reps_b, x.reps_c) >= 3),
        key=lambda x: x.start,
    )
    stored_for = {}
    for i, x in enumerate(
        same
    ):  # stored baseline: side b of the previous unchanged pair
        stored_for[x.job] = [r.base.score for r in same[i - 1].rounds] if i else []
    same_job = {x.job: decide(x.rounds, p, stored_for[x.job]) for x in same}
    names = sorted({n for d in same_job.values() for n in d})
    out = {"same_job": {}, "apart": {}}
    for n in names:
        ds = [d[n] for d in same_job.values() if n in d]
        x = sum(d.outcome == "block" for d in ds)
        lo, hi = stats.wilson(x, len(ds))
        verdict = (
            "descriptive"  # telecom, 12 jobs: too few for a decision (drift-job.md, "Analysis")
            if setting == "tel"
            else "at its level"
            if hi <= 0.05
            else "above"
            if lo > 0.05
            else "undetermined"
        )
        out["same_job"][n] = {
            "x": x,
            "n": len(ds),
            "rate": x / len(ds) if ds else math.nan,
            "wilson": (lo, hi),
            "undecided": sum(d.outcome == "undecided" for d in ds) / len(ds)
            if ds
            else math.nan,
            "verdict": verdict if n == "AgentiCI" else None,
        }
    # apart: side b of one pair against side c of another pair of the same version; [0, 0.5): the unchanged pair against
    # the change pair's old side, the same version run minutes later in the same job
    by_job = defaultdict(dict)
    for x in pairs:
        by_job[x.job][x.kind] = x
    # (gap in hours, pair giving side b, pair giving side c, the two jobs' days (None: one job), bin); across jobs only
    # unchanged pairs, within a job the change pair's old side, whose bin is [0, 0.5) whatever its measured gap
    combos = []
    for a in same:
        for b in same:
            if a.job != b.job:
                gap = abs(b.start - a.start) / 3600
                combos.append((gap, a, b, (day_of(a), day_of(b)), bin_of(gap)))
        ch = by_job[a.job].get("change")
        if ch and min(ch.reps_b, ch.reps_c) >= 3:
            combos.append(
                (abs(a.start - ch.start) / 3600, ch, a, (day_of(a), None), GAP_BINS[0])
            )
    per_bin = defaultdict(lambda: defaultdict(list))
    undecided_bin = defaultdict(lambda: defaultdict(list))
    var_bin = defaultdict(list)
    for _gap, a, b, days_ab, g in combos:
        ra = sorted(a.rounds, key=lambda r: r.index)
        rb = sorted(b.rounds, key=lambda r: r.index)
        mixed = [
            r
            for t, (x, y) in enumerate(zip(ra, rb))
            if (r := matched(f"{a.job}|{b.job}", t, x.base, y.cand)) is not None
        ]
        if len(mixed) < 3:
            continue
        ds = decide(mixed, p, stored_for.get(b.job, []))
        for n, d in ds.items():
            per_bin[g][n].append((days_ab, d.outcome == "block"))
            undecided_bin[g][n].append(d.outcome == "undecided")
        var_bin[g].append(statistics.fmean(r.cand.score - r.base.score for r in mixed))
    rng = random.Random(BOOT_SEED + 4)
    same_blocks = {
        n: [
            ((day_of(x), None), same_job[x.job][n].outcome == "block")
            for x in same
            if n in same_job[x.job]
        ]
        for n in names
    }
    for g in GAP_BINS:
        if g not in per_bin:
            continue
        row = {}
        for n, xs in per_bin[g].items():
            rate = statistics.fmean(b for _, b in xs)
            base = same_blocks.get(n, [])
            days = sorted({d for ds, _ in xs + base for d in ds if d is not None})
            deltas = []
            for _ in range(boot):
                # whole days with replacement; a pair of two jobs counts once per pair of their drawn copies, so its
                # weight is the product of its days' draws (a job is never paired with its own copy)
                w = defaultdict(int)
                for d in (rng.choice(days) for _ in days):
                    w[d] += 1

                def weight(ds, w=w):
                    return pair_weight(ds, w)

                num = sum(weight(ds) * b for ds, b in xs)
                den = sum(weight(ds) for ds, _ in xs)
                num0 = sum(weight(ds) * b for ds, b in base)
                den0 = sum(weight(ds) for ds, _ in base)
                if den and den0:
                    deltas.append(num / den - num0 / den0)
            lo, hi = stats.interval(deltas) if deltas else (math.nan, math.nan)
            base_rate = statistics.fmean(b for _, b in base) if base else math.nan
            row[n] = {
                "rate": rate,
                "undecided": statistics.fmean(undecided_bin[g][n]),
                "n": len(xs),
                "delta": rate - base_rate,
                "delta_interval": (lo, hi),
            }
        out["apart"][str(g)] = {
            "rules": row,
            "var_mean_D": statistics.pvariance(var_bin[g])
            if len(var_bin[g]) > 1
            else math.nan,
        }
    if setting == "solo":
        out["validity_window"] = validity_window(out["apart"], combos)
    return out


def pair_weight(days: tuple[str, str | None], draws: dict[str, int]) -> int:
    """A combination's weight in a resample of whole days: the product of its two jobs' days' draws (each copy of one
    job meets each copy of the other, never its own), or its one job's day's draws."""
    return draws.get(days[0], 0) * (draws.get(days[1], 0) if days[1] is not None else 1)


def validity_window(apart: dict, combos: list) -> str:
    """The gate's recommended validity window: safe bins (upper bound of Delta_g at most 0.025, all shorter bins safe)
    up to the first bin whose lower bound is above 0."""
    last_safe = None
    for g in GAP_BINS:
        row = apart.get(str(g), {}).get("rules", {}).get("AgentiCI")
        if row is None:
            continue
        lo, hi = row["delta_interval"]
        if lo > 0:
            break
        if hi <= 0.025:
            last_safe = g
        else:
            break
    if not apart:
        return "no data"
    if last_safe is None:
        return "no reuse recommended"
    gaps = [c[0] for c in combos if c[4] == last_safe]
    return f"{max(gaps):.1f} hours" if gaps else "no reuse recommended"


def experiment_9(
    pairs: list[Pair],
    p: rules.Params,
    s05_effect: float | None,
    boot: int,
    describe_change: bool = False,
) -> dict:
    """The worst jobs (lowest mean S of the unchanged pair): every rule's false-block rate there against all jobs, and
    false passes on S05's pair in the support agent's 14:23 jobs if S05 is worse than delta over all its drift-job runs."""
    same = [x for x in pairs if x.kind == "same" and min(x.reps_b, x.reps_c) >= 3]
    if not same:
        return {}
    k = max(3, len(same) // 10)
    score = {
        x.job: statistics.fmean(r.base.score + r.cand.score for r in x.rounds) / 2
        for x in same
    }
    worst = sorted(same, key=lambda x: score[x.job])[:k]
    out = {"worst_jobs": [x.job for x in worst]}
    ordered = sorted(same, key=lambda x: x.start)
    stored = {  # stored baseline: side b of the previous unchanged pair
        x.job: [r.base.score for r in ordered[i - 1].rounds] if i else []
        for i, x in enumerate(ordered)
    }
    all_d = {x.job: decide(x.rounds, p, stored[x.job]) for x in same}
    rng = random.Random(BOOT_SEED + 9)
    out.update(worst_against_all(worst, same, all_d, "block", boot, rng))
    # the change pair: worst jobs by the unchanged pair's mean, among the jobs that carry the change (42 of 84: 4)
    ch = [x for x in pairs if x.kind == "change" and min(x.reps_b, x.reps_c) >= 3]
    worst_ch = sorted(ch, key=lambda x: score.get(x.job, math.inf))[
        : max(3, len(ch) // 10)
    ]
    ch_d = {x.job: decide(x.rounds, p, stored.get(x.job, [])) for x in ch}
    if (
        s05_effect is not None and worse_than(s05_effect, p.delta) and ch
    ):  # S05, the support agent's 14:23 jobs
        out["s05_false_pass"] = worst_against_all(worst_ch, ch, ch_d, "pass", boot, rng)
    elif describe_change and ch:  # R03 (receipts, harmless): described
        out["change_pair"] = {
            o: worst_against_all(worst_ch, ch, ch_d, o, boot, rng) for o in ("pass", "block", "undecided")
        }  # fmt: skip
    return out


def worst_against_all(
    worst: list[Pair],
    every: list[Pair],
    ds: dict,
    outcome: str,
    boot: int,
    rng: random.Random,
) -> dict:
    """Per rule: the share of `outcome` in the worst jobs and in all jobs, and their difference with a bootstrap
    interval over days (a day drawn twice counts twice)."""
    out = {}
    days = sorted({day_of(x) for x in every})
    for n in sorted({n for d in ds.values() for n in d}):

        def share(xs, draw=None, n=n):
            got = [ds[x.job][n].outcome == outcome for d in (draw or [None]) for x in xs
                   if (d is None or day_of(x) == d) and n in ds[x.job]]  # fmt: skip
            return statistics.fmean(got) if got else None

        diffs = []
        for _ in range(boot):
            draw = [rng.choice(days) for _ in days]
            w, a = share(worst, draw), share(every, draw)
            if w is not None and a is not None:
                diffs.append(w - a)
        w, a = share(worst), share(every)
        out[n] = {
            "worst": math.nan if w is None else w,
            "all": math.nan if a is None else a,
            "difference_interval": stats.interval(diffs)
            if diffs
            else (math.nan, math.nan),
        }
    return out


def change_effect(pairs: list[Pair]) -> float | None:
    rs = [r for x in pairs if x.kind == "change" for r in x.rounds]
    if not rs:
        return None
    return statistics.fmean(r.cand.score for r in rs) - statistics.fmean(
        r.base.score for r in rs
    )


def release_round_cost(pairs: list[Pair], until: float) -> float | None:
    """c_release: the mean cost of a round of the release (the unchanged pair, both versions) up to 30.11.2026."""
    rs = [
        r.cost for x in pairs if x.kind == "same" and x.start <= until for r in x.rounds
    ]
    return statistics.fmean(rs) if rs else None


def job_cost(pairs: list[Pair], k_pass: int = 5) -> dict:
    """Q1 "large": what a stricter unit would cost, from the recorded cost and duration of one pair (both versions, its
    rounds): a decision's job runs one pair, while a drift job runs two one after the other."""
    kept = [p for p in pairs if p.rounds]
    costs = [sum(r.cost for r in p.rounds) for p in kept]
    mins = [
        (max(x.end for r in p.rounds for x in (r.base, r.cand))
         - min(x.start for r in p.rounds for x in (r.base, r.cand))) / 60
        for p in kept
    ]  # fmt: skip
    cost, minutes = (
        statistics.fmean(costs) if costs else math.nan,
        statistics.fmean(mins) if mins else math.nan,
    )
    return {
        "pairs": len(kept),
        "cost_mean": cost,
        "minutes_mean": minutes,
        # per decision under a stricter unit: runs from at least two jobs, or K_pass jobs with the job as the unit
        "two_jobs": {"cost": 2 * cost, "minutes": 2 * minutes},
        "job_as_unit": {
            "cost": k_pass * cost,
            "minutes": k_pass * minutes,
            "jobs": k_pass,
        },
    }

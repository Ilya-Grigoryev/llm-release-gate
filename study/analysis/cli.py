"""One command from recorded runs to every registered table and figure (study/analysis/README.md).

  uv run python study/analyze.py --out data/analysis/RUN [--blind] [--only validate,2,3,4,5,6,7,8,drift | 10]
      [--orderings 1000] [--boot 2000] [--synthetic 1.0] [--workers 2] [--main RESULTS.json]

--main: results.json of the committed main analysis, for Experiment 10 run on its own (--only 10).

--blind prints counts and sha256 of the files written, never a score, rate or verdict: the check of the code on the real
pools before the analysis code is frozen (tag study/analysis-1). The files themselves hold the results.
"""

import argparse
import csv
import hashlib
import json
import math
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from pathlib import Path

from analysis import drift, experiments, pools, rules, simulate, synthetic, validate
from analysis.experiments import ALPHA, DELTA

HERE = Path(__file__).resolve().parents[2]
UNTIL_C_RELEASE = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC).timestamp()
F_L_TEAM = {
    "solo": 1.6632,
    "rc1": 0.2162,
}  # the max_spend_usd F's commits set (journal 01.12.2026)
GROUND_TRUTH = {"solo/S03", "solo/S06", "solo/S09", "solo/S11"}  # data set C


def log(blind: bool, msg: str) -> None:
    print(f"{datetime.now(UTC):%H:%M:%S} {msg}", flush=True)


def jsonable(x):
    if is_dataclass(x):
        return {k: jsonable(v) for k, v in asdict(x).items()}
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [jsonable(v) for v in x]
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    if hasattr(x, "item"):
        return x.item()
    return x


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: jsonable(v) for k, v in r.items()})


def _quiet():
    import warnings

    warnings.simplefilter("ignore")


def _run_change(job):
    st, ch, n = job
    return ch.key, experiments.run_change(st, ch, experiments.params(st, ch), n)


def _run_cell(job):
    return job[0], synthetic.run_cell(*job[1])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--runs", type=Path, default=HERE / "data/runs/study")
    ap.add_argument("--drift", type=Path, default=HERE / "data/runs/drift")
    ap.add_argument("--schedule", type=Path, default=HERE / "study/schedule.csv")
    ap.add_argument("--apps", type=Path, default=HERE.parent / "apps")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--blind", action="store_true")
    ap.add_argument(
        "--only", default="validate,2,3,4,5,6,7,8,drift"
    )  # Experiment 10 only on request, once: --only 10 --main RESULTS.json
    ap.add_argument("--orderings", type=int, default=simulate.ORDERINGS)
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument(
        "--synthetic",
        type=float,
        default=1.0,
        help="share of Experiment 8's decisions (1 = registered)",
    )
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument(
        "--main",
        type=Path,
        help="results.json of the committed main analysis, for Experiment 10 run on its own (--only 10)",
    )
    a = ap.parse_args(argv)
    if (
        a.blind
    ):  # statsmodels' warnings print numbers fitted on the data: blind mode shows none
        import warnings

        warnings.simplefilter("ignore")
    only = set(a.only.split(","))
    out = a.out
    (out / "tables").mkdir(parents=True, exist_ok=True)
    (out / "figures").mkdir(parents=True, exist_ok=True)
    results: dict = {
        "started": datetime.now(UTC).isoformat(),
        "args": {k: str(v) for k, v in vars(a).items()},
    }
    t0 = time.time()

    sessions = pools.load(a.runs, a.schedule, a.apps)
    kept = pools.kept(sessions)
    results["sessions"] = {
        "recorded": len(sessions),
        "kept": len(kept),
        "dropped": {s.id: s.dropped for s in sessions if s.dropped},
    }
    results["unpriced_records"] = pools.UNPRICED[
        0
    ]  # of this load; the sensitivity reload below does not touch it
    results["study_skipped"] = list(pools.SKIPPED)
    log(a.blind, f"sessions: {len(sessions)} recorded, {len(kept)} kept")

    pairs, dropped_pairs = (
        drift.load_drift(a.drift, a.apps) if a.drift.is_dir() else ({}, [])
    )
    results["drift_dropped"] = [
        f"{p.job}/{p.kind} ({'time unknown' if math.isnan(p.start) else f'{datetime.fromtimestamp(p.start, UTC):%Y-%m-%d %H:%M} UTC'}): "
        f"{p.dropped}"
        for p in dropped_pairs
    ]  # fmt: skip
    results["drift_unpriced_records"] = pools.UNPRICED[0] - results["unpriced_records"]
    results["drift_jobs"] = drift.jobs_report(a.drift) if a.drift.is_dir() else {}
    c_release = {}
    for repo, ps in pairs.items():
        c = drift.release_round_cost(ps, UNTIL_C_RELEASE)
        if c is not None:
            c_release[drift.SETTINGS[repo]] = c
    log(
        a.blind,
        f"drift: {sum(len(v) for v in pairs.values())} pairs in {len(pairs)} repositories",
    )

    if "validate" in only:
        v = validate.run(a.runs.parent, a.apps)
        results["validation"] = v
        log(
            a.blind,
            f"validation: {v['clean_all_equal']} of {v['clean']} clean pairs equal ({v['pairs']} pairs)",
        )
    main_pools = pools.pools(sessions, "BC")
    settings, changes = experiments.build(main_pools, c_release)
    results["settings"] = {
        k: {
            "cases": v.cases,
            "aggregate": v.aggregate,
            "k_pass": v.k_pass(),
            "c_release": v.c_release,
            "L_team": v.l_team(),
            "aa_sessions": len(v.aa),
        }
        for k, v in settings.items()
    }
    results["checks"] = {
        "L_team_vs_F": {
            k: (settings[k].l_team(), F_L_TEAM[k]) for k in F_L_TEAM if k in settings
        }
    }
    results["changes"] = {k: c.summary(a.boot) for k, c in changes.items()}
    log(
        a.blind,
        f"main analysis: {len(settings)} settings, {len(changes)} pools (A/A included)",
    )

    by_setting: dict[str, list[experiments.Result]] = {}
    if only & {"2", "3", "4", "6"}:
        jobs = [(settings[c.setting], c, a.orderings) for c in changes.values()]
        with ProcessPoolExecutor(
            a.workers, initializer=_quiet if a.blind else None
        ) as ex:
            done = dict(ex.map(_run_change, jobs))
        for key, res in done.items():
            by_setting.setdefault(changes[key].setting, []).append(res)
        log(a.blind, f"simulated {len(done)} pools x {a.orderings} orderings")
        names = sorted(
            {
                n
                for rs in by_setting.values()
                for r in rs
                for o in r.orderings
                for n in o
            }
        )
        results["rules"] = names
    if "3" in only:
        t9a = experiments.table_9a(by_setting, results["rules"])
        write_csv(out / "tables/table9a_false_pass.csv", t9a)
        det = experiments.detection_rows(by_setting, results["rules"])
        write_csv(out / "tables/exp3_detection.csv", det)
        write_csv(
            out / "tables/exp3_bins.csv",
            experiments.bin_rows(
                det,
                ("setting", "rule"),
                (
                    "block",
                    "pass",
                    "undecided",
                    "mc_se_block",
                    "mc_se_pass",
                    "mc_se_undecided",
                    "cost_mean",
                    "rounds_mean",
                ),
            ),
        )
        results["exp3"] = {
            s: experiments.confirm_bound(rs) for s, rs in by_setting.items()
        }
        figure_3(out / "figures", det)
        sens = experiments.sensitivity_rows(
            settings, changes, a.orderings, "independent rounds"
        )
        sens += experiments.sensitivity_rows(
            settings, changes, a.orderings, "resampled cases"
        )
        ved = pools.load(a.runs, a.schedule, a.apps, drop_version_errors=True)
        st_v, ch_v = experiments.build(pools.pools(ved, "BC"), c_release)
        sens += experiments.sensitivity_rows(
            st_v, ch_v, a.orderings, "version errors dropped"
        )
        write_csv(out / "tables/table9a_sensitivity.csv", sens)
        log(a.blind, f"exp 3: {len(t9a)} + {len(det)} rows")
    if "2" in only:
        t9b = experiments.table_9b_pools(by_setting, results["rules"])
        write_csv(out / "tables/table9b_pools.csv", t9b)
        write_csv(
            out / "tables/table9b_aa_b5.csv",
            experiments.table_9b_aa_b5(settings, changes),
        )
        log(a.blind, f"exp 2 (pools): {len(t9b)} rows")
    if "4" in only:
        results["exp4"] = {
            s: experiments.experiment_4(settings[s], rs, a.orderings, a.boot)
            for s, rs in by_setting.items()
        }
        figure_4(out / "figures", by_setting)
        write_csv(
            out / "tables/exp4_cost_rounds.csv",
            experiments.cost_rounds_rows(by_setting),
        )
        log(a.blind, f"exp 4: {len(results['exp4'])} settings")
    if "5" in only:
        e5 = {s: experiments.experiment_5(settings[s], [c for c in changes.values() if c.setting == s], a.orderings)
              for s in settings}  # fmt: skip
        errs = experiments.estimate_errors(sessions) + [
            e
            for ps in pairs.values()
            for e in experiments.estimate_errors(_as_sessions(ps))
        ]
        results["exp5"] = {
            s: {k: v for k, v in e.items() if k != "rows"} for s, e in e5.items()
        } | {
            "estimate_error": {
                "n": len(errs),
                "median": statistics.median(errs) if errs else None,
                "p5": experiments.stats.percentile(errs, 0.05),
                "p95": experiments.stats.percentile(errs, 0.95),
            }
        }
        e5_rows = [r for e in e5.values() for r in e["rows"]]
        write_csv(out / "tables/exp5_undecided.csv", e5_rows)
        write_csv(
            out / "tables/exp5_bins.csv",
            experiments.bin_rows(
                e5_rows,
                ("setting",),
                ("undecided", "mc_se_undecided", "rounds_mean", "cost_mean"),
            ),
        )
        log(
            a.blind,
            f"exp 5: {len(e5)} settings, {len(errs)} rounds for the estimate error",
        )
    if "6" in only:
        rows = [r for rs in by_setting.values() for r in experiments.experiment_6(rs)]
        write_csv(out / "tables/exp6_burden.csv", rows)
        write_csv(
            out / "tables/exp6_bins.csv",
            experiments.bin_rows(
                [{**r, "setting": r["change"].split("/")[0]} for r in rows],
                ("setting",),
                [k for k in rows[0] if k.startswith(("AgentiCI_", "PH_"))]
                if rows
                else [],
            ),
        )
        boot6 = [
            r
            for s, st in settings.items()
            for r in experiments.experiment_6_boot(
                st, [c for c in changes.values() if c.setting == s], a.boot
            )
        ]
        write_csv(out / "tables/exp6_boot.csv", boot6)
        # not len(rows): the rows are the changes whose true size lies in [0, 10), a result
        log(a.blind, f"exp 6: {sum(c.id != 'AA' for c in changes.values())} changes")
    if "7" in only:
        sw, rt = [], []
        for s, st in settings.items():
            mine = [c for c in changes.values() if c.setting == s]
            sw += experiments.sweep(st, mine, a.orderings)
            rt += experiments.retries(st, mine, a.orderings, GROUND_TRUTH)
        write_csv(out / "tables/exp7_sweep.csv", sw)
        write_csv(out / "tables/exp7_retries.csv", rt)
        chain_sessions = [s for s in kept if s.setting == "chain"]
        if "solo" in settings:
            results["exp7_chain"] = experiments.chain(
                chain_sessions, settings["solo"], a.orderings
            )
            results["exp7_chain"]["boot"] = experiments.chain_boot(
                chain_sessions, settings["solo"], a.orderings, a.boot
            )
        log(
            a.blind,
            f"exp 7: sweep {len(sw)} rows, retries {len(rt)} rows, chain {len(chain_sessions)} sessions",
        )
    if "drift" in only and pairs:
        results["drift"] = {}
        for repo, ps in pairs.items():
            s = drift.SETTINGS[repo]
            st = settings.get(s)
            p = rules.Params(
                budget=5,
                limit=None,
                aggregate=experiments.aggregate_of(s),
                tau=None
                if st is None or st.s_release is None
                else st.s_release - DELTA,
                fields=st.fields if st else {},
            )
            res = {
                "pairs": len(ps),
                "complete": sum(x.complete for x in ps),
                "hashes": drift.hash_report(ps),
                "q1": drift.q1(ps),
                "job_cost_and_minutes": drift.job_cost(ps, st.k_pass() if st else 5),
                "descriptive": s == "tel",
                "design_effect": drift.design_effect(ps),
                "variance_split": drift.variance_split(
                    ps, with_day=s != "tel", boot=a.boot
                ),
                "q2": drift.q2(ps, a.boot),
                "q3": drift.q3(ps, 10 if s == "tel" else 3),
                "q4": drift.q4(ps, p, s, a.boot),
                "exp9": drift.experiment_9(
                    ps,
                    p,
                    drift.change_effect(ps) if s == "solo" else None,
                    a.boot,
                    describe_change=s == "rc1",
                ),
            }
            if (
                s == "solo"
            ):  # S05 over its drift-job runs beside its true effect from B (preregistration, C)
                b_pool = changes.get("solo/S05")
                res["s05_effect"] = {
                    "drift_job": drift.change_effect(ps),
                    "pool_b": b_pool.effect if b_pool else None,
                }
            if (
                s == "tel"
            ):  # 12 jobs: reported descriptively throughout (drift-job.md, "Analysis")
                res["q1"]["verdict"] = f"descriptive ({res['q1'].get('verdict')})"
            results["drift"][repo] = res
            figure_5(out / "figures", repo, res["q3"])
        figure_6(out / "figures", results["drift"])
        log(a.blind, f"drift: {len(results['drift'])} repositories analysed")
    if "8" in only:
        results["exp8"] = experiment_8(kept, settings, a)
        log(
            a.blind,
            f"exp 8: {sum(len(v.get('cells', {})) for v in results['exp8'].values())} cells",
        )
    if "10" in only:
        e_pools = pools.pools(sessions, "E")
        if e_pools:
            _st_e, ch_e = experiments.build(e_pools, c_release)
            # the same rules, parameters and criteria: tau, c_release and the stored release come from B
            jobs = [
                (settings[c.setting], c, a.orderings)
                for c in ch_e.values()
                if c.setting in settings
            ]
            with ProcessPoolExecutor(
                a.workers, initializer=_quiet if a.blind else None
            ) as ex:
                done = dict(ex.map(_run_change, jobs))
            by_e: dict[str, list] = {}
            for key, res in done.items():
                by_e.setdefault(ch_e[key].setting, []).append(res)
            names_e = sorted(
                {n for rs in by_e.values() for r in rs for o in r.orderings for n in o}
            )
            write_csv(
                out / "tables/exp10_table9a.csv", experiments.table_9a(by_e, names_e)
            )
            write_csv(
                out / "tables/exp10_table9b.csv",
                experiments.table_9b_pools(by_e, names_e),
            )
            held = {s: experiments.confirm_bound(rs) for s, rs in by_e.items()}
            main_json = json.loads(a.main.read_text()) if a.main else {}
            # Experiment 2's claims: AgentiCI's false blocks on E's A/A pools at full budget against the main Q4 verdict
            held2 = {
                s: v
                for s, rs in by_e.items()
                if (v := experiments.false_block_verdict(rs)) is not None
            }
            main2 = {
                drift.SETTINGS[repo]: v
                for repo, d in (results.get("drift") or main_json.get("drift", {})).items()
                if (v := d.get("q4", {}).get("same_job", {}).get("AgentiCI", {}).get("verdict")) and repo in drift.SETTINGS
            }  # fmt: skip
            if not results.get("exp3") and not a.main:
                log(
                    a.blind,
                    "exp 10: no main verdicts (run 3 in the same call or pass --main): no replication",
                )
            results["exp10"] = {
                "verdicts": held,
                "replication": experiments.replication(
                    results.get("exp3") or main_json.get("exp3", {}), held
                ),
                "exp2_verdicts": held2,
                "exp2_replication": experiments.replication(
                    main2, held2, decisive=("at its level", "above")
                ),
            }
            log(a.blind, f"exp 10: {len(done)} pools of E")
        else:
            log(a.blind, "exp 10: no sessions of E yet")
    results["seconds"] = round(time.time() - t0)
    (out / "results.json").write_text(
        json.dumps(jsonable(results), indent=1, sort_keys=True)
    )
    manifest = []
    for f in sorted(
        p for p in out.rglob("*") if p.is_file() and p.name != "MANIFEST.txt"
    ):
        manifest.append(
            f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(out)}"
        )
    (out / "MANIFEST.txt").write_text("\n".join(manifest) + "\n")
    if a.blind:
        print("\n".join(manifest))
    log(a.blind, f"done in {results['seconds']} s: {len(manifest)} files in {out}")
    return 0


def _as_sessions(ps: list[drift.Pair]) -> list[pools.Session]:
    return [
        pools.Session(p.job + "/" + p.kind, "A", "", p.kind, p.job, p.rounds)
        for p in ps
    ]


def experiment_8(kept: list[pools.Session], settings: dict, a) -> dict:
    """Experiment 8 on support alone and receipts (decisions) and telecom (descriptive); q from the release's runs in B."""
    out = {}
    for s in ("solo", "rc1", "tel"):
        if s not in settings:
            continue
        release_sides = []
        for sess in kept:
            if sess.data != "B" or sess.setting != s or sess.change in ("S12", "R09"):
                continue
            for r in sess.rounds:
                release_sides.append(r.base)
                if sess.change == "AA":
                    release_sides.append(r.cand)
        rel = synthetic.release_from(release_sides, s)
        budget = 20 if s == "tel" else 10
        jobs = []
        for i, (sr, sj, r) in enumerate(synthetic.cells()):
            cell = synthetic.Cell(sr, sj, r)
            for mu_k in (0, -0.5, -1, -1.5, -2):
                mu = mu_k * DELTA
                for shape in synthetic.SHAPES if mu else ("diffuse",):
                    n = 10_000 if mu_k in (0, -1) else 2_000
                    n = max(10, round(n * a.synthetic))
                    a_c = synthetic.candidate(rel, mu, shape, cell.c, cell.tau2)
                    for every, scheme in (
                        (budget, "one job"),
                        (5, "new job every 5 rounds"),
                    ):
                        seed = (
                            simulate.SEED
                            + 8_000
                            + 1000 * i
                            + 10 * int(-2 * mu_k)
                            + synthetic.SHAPES.index(shape)
                        )
                        jobs.append(
                            (
                                (cell, mu, shape, scheme),
                                (
                                    rel,
                                    cell,
                                    mu,
                                    shape,
                                    n,
                                    budget,
                                    DELTA,
                                    ALPHA,
                                    seed,
                                    every,
                                    a_c,
                                ),
                            )
                        )
        with ProcessPoolExecutor(
            a.workers, initializer=_quiet if a.blind else None
        ) as ex:
            res = dict(ex.map(_run_cell, jobs))
        primary = {(k[0], k[1], k[2]): v for k, v in res.items() if k[3] == "one job"}
        n_big = max(10, round(10_000 * a.synthetic))
        out[s] = {
            "cells": {f"{k[0].sigma_r}/{k[0].sigma_j}/{k[0].r}/{k[1]}/{k[2]}/{k[3]}": v for k, v in res.items()},
            "verdicts": synthetic.verdicts({((c.sigma_r, c.sigma_j, c.r), m, sh): v for (c, m, sh), v in primary.items()},
                                           DELTA, ALPHA, n_big),
            "checks": len(rel.q),
            "descriptive": s == "tel",
        }  # fmt: skip
    return out


# --- figures ---


def _plt():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return plt


def figure_3(d: Path, det: list[dict]) -> None:
    """Detection by size of break, per rule, a panel per setting; pass and undecided apart in the table."""
    plt = _plt()
    settings = sorted({r["setting"] for r in det})
    if not settings:
        return
    fig, axes = plt.subplots(
        1, len(settings), figsize=(4 * len(settings), 3.4), squeeze=False
    )
    for ax, s in zip(axes[0], settings, strict=True):
        for rule in sorted({r["rule"] for r in det if r["setting"] == s}):
            pts = sorted(
                (r["size"], r["block"])
                for r in det
                if r["setting"] == s and r["rule"] == rule
            )
            ax.plot(
                [p[0] for p in pts],
                [p[1] for p in pts],
                marker="o",
                ms=3,
                lw=1,
                label=rule,
            )
        ax.axvline(100 * DELTA, color="grey", lw=0.8, ls="--")
        ax.set_title(s)
        ax.set_xlabel("size of break (points)")
        ax.set_ylim(-0.02, 1.02)
    axes[0][0].set_ylabel("share blocked")
    axes[0][-1].legend(fontsize=6, loc="lower right")
    fig.tight_layout()
    fig.savefig(d / "fig3_detection.png", dpi=150)
    plt.close(fig)


def figure_4(d: Path, by_setting: dict) -> None:
    """Mean cost per decision against detection over the changes worse than delta: a point per rule."""
    plt = _plt()
    settings = sorted(by_setting)
    if not settings:
        return
    fig, axes = plt.subplots(
        1, len(settings), figsize=(4 * len(settings), 3.4), squeeze=False
    )
    for ax, s in zip(axes[0], settings, strict=True):
        rs = [r for r in by_setting[s] if r.change.id != "AA"]
        worse = [r for r in rs if r.change.worse()]
        names = sorted({n for r in rs for o in r.orderings for n in o})
        for n in names:
            cost = [r.mean_of(n, "cost") for r in rs]
            cost = [c for c in cost if not math.isnan(c)]
            det = [r.share(n, "block") for r in worse]
            if cost and det:
                ax.scatter(statistics.fmean(cost), statistics.fmean(det), s=14)
                ax.annotate(
                    n, (statistics.fmean(cost), statistics.fmean(det)), fontsize=6
                )
        ax.set_title(s)
        ax.set_xlabel("mean cost per decision (USD)")
    axes[0][0].set_ylabel("detection (changes worse than delta)")
    fig.tight_layout()
    fig.savefig(d / "fig4_cost_detection.png", dpi=150)
    plt.close(fig)


def figure_5(d: Path, repo: str, q3: dict) -> None:
    plt = _plt()
    series = q3.get("series", [])
    if not series:
        return
    fig, ax = plt.subplots(figsize=(7, 2.8))
    ax.plot(
        [datetime.fromtimestamp(t, UTC) for _, t, _ in series],
        [m for *_, m in series],
        marker=".",
        lw=0.8,
    )
    ax.set_title(f"{repo}: mean score of the unchanged pair per job")
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(d / f"fig5_series_{repo}.png", dpi=150)
    plt.close(fig)


def figure_6(d: Path, res: dict) -> None:
    plt = _plt()
    fig, ax = plt.subplots(figsize=(6, 3.2))
    names = [str(g) for g in drift.GAP_BINS]
    labels = [f"[{g[0]:g}, {g[1]:g})" for g in drift.GAP_BINS]
    for (
        repo,
        r,
    ) in res.items():  # every repository on the same x: the index of its gap bin
        apart = r.get("q4", {}).get("apart", {})
        xs = [
            (names.index(k), v["rules"].get("AgentiCI", {}).get("rate"))
            for k, v in apart.items()
            if k in names
        ]
        xs = sorted((x, y) for x, y in xs if y is not None)
        if xs:
            ax.plot([x for x, _ in xs], [y for _, y in xs], marker="o", label=repo)
    ax.set_xticks(range(len(names)), labels, rotation=30, fontsize=6)
    ax.set_ylabel("AgentiCI false blocks")
    ax.set_xlabel("gap between the two sides (hours)")
    ax.legend(fontsize=6)
    fig.tight_layout()
    fig.savefig(d / "fig6_gap.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())

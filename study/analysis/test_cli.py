"""The whole analysis on a small recorded set: synthetic sessions in the layout the dispatcher and fetch-drift.sh copy
(meta.json, base.jsonl, candidate.jsonl, run.json), every experiment, tables, figures and the manifest."""

import json
import random
from datetime import UTC, datetime, timedelta

from analysis import cli

CASES = [f"c{i:02}" for i in range(8)]
CHECKS = ("a", "b")
MODEL = "claude-haiku-5-5"


def records(rng, p_fail, rounds, t0, config):
    out = []
    for rep in range(rounds):
        for case in CASES:
            hits = {h: rng.random() > p_fail for h in CHECKS}
            ts = t0 + timedelta(seconds=10 * rep + CASES.index(case))
            out.append(
                {
                    "case": case,
                    "rep": rep,
                    "score": float(all(hits.values())),
                    "hits": hits,
                    "error": None,
                    "config_hash": config,
                    "set_hash": "set",
                    "requested_model": MODEL,
                    "model": MODEL,
                    "timestamp": ts.isoformat(),
                    "wall_s": 2.0,
                    "input_tokens": 1000,
                    "output_tokens": 100,
                    "trace": None,
                }
            )
    return out


def write_session(
    root, repo, run, sid, old, new, pfail_b, pfail_c, t0, rng, pipeline="support"
):
    art = root / repo / str(run) / f"study-{sid}-{run}-1"
    pdir = art / "pair" / pipeline
    pdir.mkdir(parents=True)
    for name, pf, tag in (("base", pfail_b, old), ("candidate", pfail_c, new)):
        rs = records(rng, pf, 5, t0, f"h-{tag}")
        (pdir / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in rs) + "\n")
    (art / "meta.json").write_text(
        json.dumps(
            {
                "session": sid,
                "old": old,
                "new": new,
                "rounds": 5,
                "pairs": [],
                "attempt": 1,
            }
        )
    )


def csv_rows(path):
    import csv

    with path.open() as f:
        return list(csv.DictReader(f))


def test_the_whole_analysis_runs_on_a_small_set(tmp_path, capsys, recwarn):
    rng = random.Random(0)
    runs, drift_root, apps = tmp_path / "study", tmp_path / "drift", tmp_path / "apps"
    (apps / "workbench-support").mkdir(parents=True)
    (apps / "workbench-support" / "prices.yaml").write_text(f"{MODEL}: [1, 5]\n")
    rows = ["session,data,setting,repo,change,n,old,new,chain,rounds,date,slot,order"]
    t0 = datetime(2026, 12, 2, 7, tzinfo=UTC)
    run = 1000
    for change, pf in (("AA", 0.05), ("S01", 0.05), ("S07", 0.6)):
        for n in range(1, 5):
            sid = f"B-{change}-solo-{n}"
            new = "drift/base" if change == "AA" else f"study/{change}"
            rows.append(
                f"{sid},B,solo,workbench-support,{change},{n},drift/base,{new},,5,2026-12-02,07:00,1"
            )
            write_session(
                runs,
                "workbench-support",
                run,
                sid,
                "drift/base",
                new,
                0.05,
                pf,
                t0,
                rng,
            )
            run, t0 = run + 1, t0 + timedelta(hours=6)
    for change in ("AA", "S01"):  # data set E: the held-out pool
        for n in range(1, 3):
            sid = f"E-{change}-solo-{n}"
            new = "drift/base" if change == "AA" else f"study/{change}"
            rows.append(
                f"{sid},E,solo,workbench-support,{change},{n},drift/base,{new},,5,2026-12-15,07:00,1"
            )
            write_session(
                runs,
                "workbench-support",
                run,
                sid,
                "drift/base",
                new,
                0.05,
                0.05,
                t0,
                rng,
            )
            run, t0 = run + 1, t0 + timedelta(hours=6)
    for n in range(1, 3):  # data set D: a chain of three versions, all in one job
        sid = f"D-chain-{n}"
        rows.append(
            f'{sid},D,chain,workbench-support,chain,{n},,,"drift/base,study/V1,study/V2",5,2026-12-03,07:00,1'
        )
        art = runs / "workbench-support" / str(run) / f"study-{sid}-{run}-1"
        for k, v in enumerate(("drift_base", "study_V1", "study_V2")):
            (art / "chain" / v).mkdir(parents=True)
            rs = records(rng, 0.05 + 0.2 * k, 5, t0, f"h-{v}")
            (art / "chain" / v / "runs.jsonl").write_text(
                "\n".join(json.dumps(r) for r in rs) + "\n"
            )
        (art / "meta.json").write_text(
            json.dumps({"session": sid, "rounds": 5, "pairs": [], "attempt": 1})
        )
        run, t0 = run + 1, t0 + timedelta(hours=6)
    sched = tmp_path / "schedule.csv"
    sched.write_text("\n".join(rows) + "\n")
    (
        runs / "workbench-support" / "9999"
    ).mkdir()  # a study job whose artifact never arrived
    (runs / "workbench-support" / "9999" / "run.json").write_text(
        json.dumps({"event": "workflow_dispatch"})
    )
    (runs / "workbench-support" / "9998" / "study-x-9998-1").mkdir(parents=True)
    (runs / "workbench-support" / "9998" / "study-x-9998-1" / "meta.json").write_text(
        "{"
    )
    # two scheduled drift jobs
    for j in range(4):
        art = drift_root / "workbench-support" / str(5000 + j) / f"drift-{5000 + j}-1"
        for pair in ("same", "change"):
            pdir = art / pair / "support"
            pdir.mkdir(parents=True)
            for name in ("base", "candidate"):
                rs = records(rng, 0.05, 5, t0 + timedelta(days=j), f"h-{pair}-{name}")
                (pdir / f"{name}.jsonl").write_text(
                    "\n".join(json.dumps(r) for r in rs) + "\n"
                )
        start = (t0 + timedelta(days=j)).isoformat()
        (art / "meta.json").write_text(
            json.dumps(
                {
                    "pairs": [
                        {"pair": p, "start": start, "exit": 0}
                        for p in ("same", "change")
                    ]
                }
            )
        )
        (art.parent / "run.json").write_text(
            json.dumps({"event": "schedule", "created_at": start})
        )
    killed = (
        drift_root / "workbench-support" / "5100"
    )  # killed by its timeout: run.json, no artifact
    killed.mkdir()
    (killed / "run.json").write_text(
        json.dumps({"event": "schedule", "created_at": "2026-12-09T10:00:00Z"})
    )
    broken = drift_root / "workbench-support" / "5101"
    broken.mkdir()
    (broken / "run.json").write_text("{")
    out = tmp_path / "out"
    code = cli.main(
        [
            "--runs", str(runs), "--drift", str(drift_root), "--schedule", str(sched), "--apps", str(apps),
            "--out", str(out), "--orderings", "6", "--boot", "4", "--synthetic", "0.001", "--workers", "1", "--blind",
            "--only", "validate,2,3,4,5,6,7,8,drift,10",
        ]
    )  # fmt: skip
    assert code == 0
    res = json.loads((out / "results.json").read_text())
    assert res["sessions"] == {"recorded": 18, "kept": 18, "dropped": {}}
    assert (
        res["exp7_chain"]["both_never_more"] is True
    )  # (b) merges no more than (a), ordering by ordering
    assert set(res["exp10"]["replication"]) == {"solo"}
    assert set(res["exp3"]) == {"solo"} and "AgentiCI" in res["rules"]
    for f in ("tables/table9a_false_pass.csv", "tables/exp3_detection.csv", "tables/table9b_pools.csv",
              "tables/exp5_undecided.csv", "tables/exp6_burden.csv", "tables/exp7_sweep.csv",
              "tables/exp7_retries.csv", "figures/fig3_detection.png", "figures/fig4_cost_detection.png",
              "figures/fig6_gap.png", "figures/fig5_series_workbench-support.png",
              "MANIFEST.txt"):  # fmt: skip
        assert (out / f).is_file(), f
    assert res["exp8"]["solo"]["checks"] == len(CASES) * len(CHECKS)
    s07 = res["changes"]["solo/S07"]
    lo, hi = s07["true_effect_interval"]
    assert lo <= s07["true_effect"] <= hi and set(s07["version_errors"]) == {
        "base",
        "cand",
    }
    assert (
        res["drift_jobs"]["workbench-support"]["started"] == 5
    )  # 4 jobs and one killed; the unreadable one not
    assert "drift_job" in res["drift"]["workbench-support"]["s05_effect"]
    assert sorted(res["study_skipped"]) == [
        "workbench-support/9998/study-x-9998-1: meta.json unreadable",
        "workbench-support/9999: no artifact",
    ]
    assert (
        set(res["exp10"]["exp2_verdicts"]) == {"solo"}
        and "solo" in res["exp10"]["exp2_replication"]
    )
    for f, col in (
        ("exp5_undecided", "mc_se_undecided"),
        ("exp7_sweep", "false_pass_mc_se"),
    ):
        assert col in csv_rows(out / f"tables/{f}.csv")[0], f
    row = next(
        r
        for r in csv_rows(out / "tables/table9a_false_pass.csv")
        if r["rule"] == "AgentiCI"
    )
    assert "mc_se" in row
    assert {"mc_se_block", "mc_se_pass", "mc_se_undecided"} <= set(
        csv_rows(out / "tables/exp3_detection.csv")[0]
    )
    assert sorted(res["drift_dropped"]) == [
        (
            "workbench-support/5100/job (2026-12-09 10:00 UTC): no meta.json: the job did not finish or its "
            "artifact was not copied"
        ),
        "workbench-support/5101/job (time unknown): run.json unreadable",
    ]
    out2 = (
        tmp_path / "out10"
    )  # Experiment 10 on its own, with the committed main analysis
    assert cli.main(
        [
            "--runs", str(runs), "--drift", str(drift_root), "--schedule", str(sched), "--apps", str(apps),
            "--out", str(out2), "--orderings", "6", "--only", "10", "--main", str(out / "results.json"),
            "--workers", "1", "--blind",
        ]
    ) == 0  # fmt: skip
    res2 = json.loads((out2 / "results.json").read_text())
    assert set(res2["exp10"]["replication"]) == {"solo"}
    assert (
        res2["exp10"]["exp2_replication"] == res["exp10"]["exp2_replication"]
    )  # main Q4 read from --main
    assert "AgentiCI" in (out2 / "tables/exp10_table9a.csv").read_text()
    captured = capsys.readouterr()
    printed = captured.out
    assert "grad" not in captured.err and "Warning" not in captured.err
    assert not [
        w
        for w in recwarn
        if "statsmodels" in str(w.filename) or "drift.py" in str(w.filename)
    ]
    assert (
        "share" not in printed and "rate" not in printed
    )  # blind: counts and hashes only
    assert (
        "exp 6: 2 changes" in printed
    )  # the changes handed in, not the rows (a count by true size)

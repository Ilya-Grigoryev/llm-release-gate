"""The registered exclusions (preregistration, "Exclusions") on hand-made records."""

from analysis import pools

CASES = [f"c{i}" for i in range(10)]


def rec(case, rep, score=1.0, error=None, hits=True):
    return {
        "case": case,
        "rep": rep,
        "score": score,
        "error": error,
        "hits": {"x": hits, "y": True},
        "config_hash": "h",
        "timestamp": "2026-12-02T07:00:00+00:00",
        "wall_s": 1.0,
        "model": "m",
        "input_tokens": 1,
        "output_tokens": 1,
    }


def side_records(rounds=5, drop=(), errors=None):
    """Every case in every repetition, except (case, rep) in `drop` (no record) and `errors` {(case, rep): error}."""
    errors = errors or {}
    out = []
    for t in range(rounds):
        for c in CASES:
            if (c, t) in drop:
                continue
            e = errors.get((c, t))
            out.append(rec(c, t, score=None if e else 1.0, error=e))
    return out


def test_a_provider_error_drops_the_case_from_that_round_on_both_sides():
    base = side_records(errors={("c0", 2): "exit 75: overloaded"})
    rounds, why = pools.pair_rounds("s", base, side_records(), 5, {})
    assert why is None and len(rounds) == 5
    r2 = next(r for r in rounds if r.index == 2)
    assert "c0" not in r2.base.scores and "c0" not in r2.cand.scores
    assert "c0" in next(r for r in rounds if r.index == 1).base.scores


def test_a_missing_record_counts_as_a_provider_error():
    rounds, _ = pools.pair_rounds(
        "s", side_records(drop={("c3", 0)}), side_records(), 5, {}
    )
    assert "c3" not in rounds[0].cand.scores


def test_a_round_with_more_than_ten_percent_provider_errors_is_dropped_with_its_partner():
    errors = {
        (c, 1): "stopped during backoff" for c in CASES[:2]
    }  # 2 of 10 cases: 20 %
    rounds, why = pools.pair_rounds(
        "s", side_records(errors=errors), side_records(), 5, {}
    )
    assert [r.index for r in rounds] == [
        0,
        2,
        3,
        4,
    ] and why is None  # 4 of 5 rounds kept: the session stays


def test_a_session_keeping_fewer_than_four_rounds_is_dropped():
    errors = {(c, t): "Fatal: credit" for c in CASES[:2] for t in (1, 3)}
    _, why = pools.pair_rounds("s", side_records(errors=errors), side_records(), 5, {})
    assert why == "3 of 5 rounds kept"


def test_a_version_error_scores_zero_and_gives_the_checks_no_result():
    cand = side_records(errors={("c4", 0): "exit 1: invalid JSON"})
    rounds, _ = pools.pair_rounds("s", side_records(), cand, 5, {})
    assert rounds[0].cand.scores["c4"] == 0.0
    assert {k: v for k, v in rounds[0].cand.hits.items() if k[0] == "c4"} == {
        ("c4", "x"): None,
        ("c4", "y"): None,
    }  # as the gate's check_runs: a version error gives the checks no result
    # sensitivity: version errors dropped, the case leaves the round on both sides
    rounds, _ = pools.pair_rounds(
        "s", side_records(), cand, 5, {}, drop_version_errors=True
    )
    assert "c4" not in rounds[0].cand.scores and "c4" not in rounds[0].base.scores


def test_one_requested_name_answered_by_two_models_is_caught():
    a, b = side_records(), side_records()
    for r in a + b:
        r["requested_model"] = "claude-haiku-5-5"
    b[0]["model"] = "other"
    assert pools.models_differ(a, b)
    assert not pools.models_differ(side_records(), side_records())


def test_a_chain_session_without_usable_records_or_with_an_empty_version_is_dropped(
    tmp_path,
):
    import json

    sched = tmp_path / "schedule.csv"
    sched.write_text(
        "session,data,setting,repo,change,n,old,new,chain,rounds,date,slot,order\n"
        'D-chain-1,D,chain,workbench-support,chain,1,,,"a,b",5,2026-12-03,07:00,1\n'
        'D-chain-2,D,chain,workbench-support,chain,2,,,"a,b",5,2026-12-03,07:00,1\n'
    )
    (tmp_path / "apps/workbench-support").mkdir(parents=True)
    (tmp_path / "apps/workbench-support/prices.yaml").write_text("m: [1, 1]\n")
    for n, empty in ((1, False), (2, True)):
        art = tmp_path / "runs/workbench-support" / str(n) / f"study-D-chain-{n}-{n}-1"
        for v in ("a", "b"):
            (art / "chain" / v).mkdir(parents=True)
            rs = [] if (empty and v == "b") else side_records()
            (art / "chain" / v / "runs.jsonl").write_text(
                "\n".join(json.dumps(r) for r in rs)
            )
        (art / "meta.json").write_text(
            json.dumps({"session": f"D-chain-{n}", "rounds": 5})
        )
    ss = {s.id: s for s in pools.load(tmp_path / "runs", sched, tmp_path / "apps")}
    assert ss["D-chain-1"].dropped is None
    assert ss["D-chain-2"].dropped == "0 of 5 rounds kept"


def test_a_d_session_missing_a_version_is_dropped(tmp_path):
    import json

    sched = tmp_path / "schedule.csv"
    sched.write_text(
        "session,data,setting,repo,change,n,old,new,chain,rounds,date,slot,order\n"
        'D-chain-1,D,chain,workbench-support,chain,1,,,"a,b,c",5,2026-12-03,07:00,1\n'
    )
    (tmp_path / "apps/workbench-support").mkdir(parents=True)
    (tmp_path / "apps/workbench-support/prices.yaml").write_text("m: [1, 1]\n")
    art = tmp_path / "runs/workbench-support/1/study-D-chain-1-1-1"
    for v in ("a", "b"):  # c never written
        (art / "chain" / v).mkdir(parents=True)
        (art / "chain" / v / "runs.jsonl").write_text(
            "\n".join(json.dumps(r) for r in side_records())
        )
    (art / "meta.json").write_text(json.dumps({"session": "D-chain-1", "rounds": 5}))
    (s,) = pools.load(tmp_path / "runs", sched, tmp_path / "apps")
    assert s.dropped == "2 of 3 versions recorded"


def test_drift_jobs_without_records_or_meta_are_dropped_and_reported(tmp_path):
    import json

    from analysis import drift

    (tmp_path / "apps/workbench-support").mkdir(parents=True)
    (tmp_path / "apps/workbench-support/prices.yaml").write_text("m: [1, 1]\n")
    root = tmp_path / "drift/workbench-support"
    a = root / "1" / "drift-1-1"
    (a / "same" / "support").mkdir(
        parents=True
    )  # the pair's program failed: no base.jsonl, no candidate.jsonl
    (a / "meta.json").write_text(
        json.dumps(
            {"pairs": [{"pair": "same", "start": "2026-12-01T10:00:00Z", "exit": 20}]}
        )
    )
    (a.parent / "run.json").write_text(json.dumps({"event": "schedule"}))
    (root / "2").mkdir()  # killed by its timeout: run.json, no artifact
    (root / "2" / "run.json").write_text(
        json.dumps({"event": "schedule", "created_at": "2026-12-02T10:00:00Z"})
    )
    kept, dropped = drift.load_drift(tmp_path / "drift", tmp_path / "apps")
    assert kept == {"workbench-support": []}
    assert sorted(p.dropped for p in dropped) == [
        "no meta.json: the job did not finish or its artifact was not copied",
        "no usable record",  # the pair's directory exists, its record files do not
    ]
    assert all(p.start > 0 for p in dropped)


def test_q4_on_telecom_is_descriptive_and_validity_window_without_data_says_so():
    from analysis import drift, rules

    def pair(i):
        rounds, _ = pools.pair_rounds(f"j{i}", side_records(), side_records(), 5, {})
        return drift.Pair(f"tel/{i}", "same", 1.7e9 + i * 86400, rounds, 5, 5)

    ps = [pair(i) for i in range(4)]
    out = drift.q4(ps, rules.Params(budget=5), "tel", boot=2)
    assert out["same_job"]["AgentiCI"]["verdict"] == "descriptive"
    assert "validity_window" not in out  # solo only
    assert drift.validity_window({}, []) == "no data"


def test_q3_pairs_night_and_day_by_the_jobs_start_and_reports_the_other_dates():
    from datetime import UTC, datetime

    from analysis import drift

    def pair(job, start, job_start):
        rounds, _ = pools.pair_rounds(job, side_records(), side_records(), 5, {})
        t = datetime.fromisoformat(start).replace(tzinfo=UTC).timestamp()
        t0 = datetime.fromisoformat(job_start).replace(tzinfo=UTC).timestamp()
        return drift.Pair(job, "same", t, rounds, 5, 5, job_start=t0)

    ps = []
    for d in ("01", "02", "03"):
        ps.append(
            pair(f"n{d}", f"2026-12-{d}T06:10", f"2026-12-{d}T05:50")
        )  # job began at night
        ps.append(pair(f"d{d}", f"2026-12-{d}T11:00", f"2026-12-{d}T11:00"))
    ps += [
        pair("n4a", "2026-12-04T22:00", "2026-12-04T22:00"),
        pair("n4b", "2026-12-04T23:00", "2026-12-04T23:00"),
    ]
    out = drift.q3(ps, 3)
    assert out["night_vs_day"]["days"] == 3
    assert out["unpaired_dates"] == {"2026-12-04": {"night": 2, "day": 0}}


def test_cases_both_sides_lost_in_every_round_count_as_provider_errors():
    def recs(drop):
        out = side_records(drop={(c, t) for c in drop for t in range(5)})
        for r in out:
            r["set_hash"] = "S"
        return out

    lost = ("c8", "c9")  # 20 % of the set, on both sides, in every round
    by_set = pools.set_cases([])
    by_set["S"] = set(CASES)
    rounds, why = pools.pair_rounds("s", recs(lost), recs(lost), 5, {}, by_set=by_set)
    assert why == "0 of 5 rounds kept"
    rounds, why = pools.pair_rounds(
        "s", recs(lost), recs(lost), 5, {}
    )  # without the set: unseen
    assert why is None and len(rounds) == 5


def test_an_unreadable_meta_json_is_reported(tmp_path):
    import json

    from analysis import drift

    (tmp_path / "apps/workbench-support").mkdir(parents=True)
    (tmp_path / "apps/workbench-support/prices.yaml").write_text("m: [1, 1]\n")
    job = tmp_path / "drift/workbench-support/7"
    (job / "drift-7-1").mkdir(parents=True)
    (job / "run.json").write_text(
        json.dumps({"event": "schedule", "run_started_at": "2026-12-03T11:00:00Z"})
    )
    (job / "drift-7-1" / "meta.json").write_text("[1, 2]")  # JSON, but not an object
    _, dropped = drift.load_drift(tmp_path / "drift", tmp_path / "apps")
    assert [p.dropped for p in dropped] == ["meta.json unreadable"]
    assert dropped[0].start > 0


def test_worst_jobs_against_all_jobs_with_a_bootstrap_over_days():
    import random

    from analysis import drift
    from analysis.rules import Decision

    def pair(i, day):
        return drift.Pair(f"j{i}", "change", 1.7e9 + day * 86400 + i, [], 5, 5)

    every = [pair(i, i // 2) for i in range(8)]  # 4 days, 2 jobs each
    ds = {
        p.job: {"AgentiCI": Decision("AgentiCI", "pass" if i < 3 else "block", "", 5, 1.0, ())}
        for i, p in enumerate(every)
    }  # fmt: skip
    out = drift.worst_against_all(every[:3], every, ds, "pass", 50, random.Random(1))
    row = out["AgentiCI"]
    assert row["worst"] == 1.0 and row["all"] == 3 / 8
    lo, hi = row["difference_interval"]
    assert lo <= 5 / 8 <= hi


def test_job_cost_reads_one_pair_not_the_whole_job():
    from analysis import drift

    def pair(kind):
        rounds, _ = pools.pair_rounds(
            kind, side_records(), side_records(), 5, {"m": (1, 1)}
        )
        return drift.Pair("job1", kind, 1.7e9, rounds, 5, 5)

    one = drift.job_cost([pair("same")])
    two = drift.job_cost([pair("same"), pair("change")])
    assert one["cost_mean"] == two["cost_mean"] and two["pairs"] == 2
    assert two["two_jobs"]["cost"] == 2 * one["cost_mean"]
